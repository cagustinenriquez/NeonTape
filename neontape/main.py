"""Composition root and command line.

  neontape run --plan plan.toml [--duration 1h] [--ui terminal,web|none] [--mock]

This is the only module that chooses adapters. Wired so far: market data and
the coin universe (M1, M1b). Next: broker and storage (M2), AI (M4), UIs (M5/M6).
"""
import argparse
import asyncio
import dataclasses
import logging
import os
import sys
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from neontape.application.market_data import MarketDataService
from neontape.application.market_state import MarketState
from neontape.application.universe import UniverseService, keep_universe_fresh
from neontape.config import (
    AppConfig, PlanError, format_duration, format_span, load_config, parse_duration, parse_ui,
)
from neontape.domain.market import MarketError, SymbolRules
from neontape.domain.plan import UniverseSource
from neontape.domain.universe import Universe
from neontape.ports.outbound import CoinListProvider

log = logging.getLogger("neontape")
STATUS_EVERY_SECONDS = 30
API_KEY_ENV = {UniverseSource.COINMARKETCAP: "CMC_API_KEY", UniverseSource.COINGECKO: "COINGECKO_API_KEY"}


def _duration_arg(text: str) -> timedelta | None:
    try:
        return parse_duration(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def _ui_arg(text: str) -> tuple[bool, bool]:
    try:
        return parse_ui(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


_NOT_GIVEN = object()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="neontape", description="Paper-trading simulator. No real money.")
    sub = p.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="start a paper-trading run")
    run.add_argument("--plan", type=Path, default=Path("plan.toml"),
                     help="plan file (default: plan.toml; start from plan.example.toml)")
    run.add_argument("--duration", type=_duration_arg, default=_NOT_GIVEN, metavar="DURATION",
                     help="15m, 30m, 1h, 6h, 8h, 7d (any Nm/Nh/Nd) or until-stopped (overrides [run] duration)")
    run.add_argument("--ui", type=_ui_arg, default=None, metavar="UI",
                     help="terminal, web, terminal,web or none (overrides [ui])")
    run.add_argument("--mock", action="store_true", help="use fake prices instead of Binance (no internet needed)")
    return p


def apply_overrides(cfg: AppConfig, args: argparse.Namespace) -> AppConfig:
    plan, ui = cfg.plan, cfg.ui
    if args.duration is not _NOT_GIVEN:
        plan = dataclasses.replace(plan, run=dataclasses.replace(plan.run, duration=args.duration))
    if args.ui is not None:
        terminal, web = args.ui
        ui = dataclasses.replace(ui, terminal=terminal, web=web)
    return dataclasses.replace(cfg, plan=plan, ui=ui)


def describe(cfg: AppConfig, *, mock: bool) -> str:
    p, ui = cfg.plan, cfg.ui
    r, u, st, g = p.risk, p.universe, p.strategy, p.goal
    uis = [name for name, on in (("terminal", ui.terminal), (f"web :{ui.web_port}", ui.web)) if on] or ["none"]
    if u.source == UniverseSource.FIXED:
        coins = f"fixed: {', '.join(u.symbols + u.include)}"
    else:
        coins = (f"top {u.top_n} by {u.source.value} with at least {u.min_volume_usd:,f} USD/day, "
                 f"refreshed every {format_span(u.refresh)}")
        if u.include:
            coins += f", plus {', '.join(u.include)}"
    lo, hi = st.take_profit_guidance
    goal = g.benchmark.value + (f" (+{g.target_pct} %)" if g.target_pct is not None else "")
    lines = [
        f"Account     {p.account.starting_usd} USD (as {p.account.quote_asset})",
        f"Coins       {coins}",
        f"Prices      {'mock (fake prices)' if mock else p.market.endpoint.value}",
        f"Style       {st.style.value}: hold {format_span(st.min_hold)} to {format_span(st.max_hold)}, "
        f"exit {st.exit.value}, take-profit guidance +{lo}{f'-{hi}' if hi else '+'} %",
        f"Goal        {goal}",
        f"Fees        {(p.fees.rate * 100).normalize():f} % per side, slippage {p.fees.slippage_bps} bps",
        f"AI          {cfg.ai.provider.value} {cfg.ai.model} (effort {cfg.ai.effort.value}), "
        f"budget {p.ai_budget.max_cost_per_day_usd} USD/day",
        f"Reviews     on {p.triggers.candle_close} candle close, {p.triggers.price_move_pct} % moves, "
        f"heartbeat {p.triggers.heartbeat_minutes} min",
        f"Approval    {p.approval.mode.value}",
        f"Risk        max {r.max_trade_pct} % per trade, {r.max_position_pct} % per coin, "
        f"stop-loss at most {r.max_stop_loss_pct} %, kill switch at -{r.max_drawdown_pct} % "
        f"({r.on_kill_switch.value})",
        f"Run         {format_duration(p.run.duration)}, at the end: {p.run.on_end.value} positions",
        f"UI          {', '.join(uis)}",
    ]
    return "\n".join(lines)


def _fmt(value: Decimal, step: Decimal) -> str:
    """Show a price with the exchange's precision (tick size)."""
    return f"{value.quantize(step.normalize()):,f}" if step > 0 else f"{value:,f}"


async def _report_status(state: MarketState, market: MarketDataService) -> None:
    """Temporary status output until the terminal UI exists (M5)."""
    while True:
        await asyncio.sleep(STATUS_EVERY_SECONDS)
        feed = "connected" if state.connected else f"DISCONNECTED: {state.status_detail}"
        log.info("feed %s, %d coins", feed, len(state.symbols))
        for s in state.symbols:
            q, t, rules = state.quote(s), state.last_trade(s), market.symbol_rules.get(s)
            tick = rules.tick_size if rules else Decimal(0)
            price = _fmt(t.price, tick) if t else "-"
            book = f"bid {_fmt(q.bid, tick)} ask {_fmt(q.ask, tick)} ({q.spread_bps:.3f} bps)" if q else "no quote"
            log.info("  %-12s %16s  %s  %d candles", s, price, book, len(state.candles(s)))


def _log_universe(u: Universe) -> None:
    log.info("universe: %d coins", len(u.symbols))
    for s in u.symbols:
        r = u.rules[s]
        log.info("  %-12s 24h volume %14s USD | tick %s, step %s, min order %s %s", s,
                 f"{u.volumes[s]:,.0f}", r.tick_size.normalize(), r.step_size.normalize(),
                 r.min_notional.normalize(), r.quote_asset)


async def run_market(cfg: AppConfig, *, mock: bool) -> None:
    from neontape.adapters.clock.system import SystemClock
    from neontape.adapters.market.binance import BinanceMarket, BinanceVolumeCoinList
    from neontape.adapters.market.coin_lists import CoinGeckoCoinList, CoinMarketCapCoinList
    from neontape.adapters.market.mock import MockMarket

    plan = cfg.plan
    quote, source = plan.account.quote_asset, plan.universe.source
    market: BinanceMarket | MockMarket = MockMarket(quote) if mock else BinanceMarket(plan.market.endpoint)

    coin_list: CoinListProvider | None = None
    if source == UniverseSource.FIXED:
        pass
    elif isinstance(market, MockMarket):
        coin_list = market.coin_list
    elif source == UniverseSource.BINANCE_VOLUME:
        coin_list = BinanceVolumeCoinList(market.rules, quote)
    else:
        env = API_KEY_ENV[source]
        key = os.environ.get(env, "").strip() or None
        if source == UniverseSource.COINGECKO:
            coin_list = CoinGeckoCoinList(key)      # key optional: public tier is rate-limited
        elif key is None:
            raise MarketError(f"universe source {source.value} needs an API key in the environment variable {env}")
        else:
            coin_list = CoinMarketCapCoinList(key)

    clock = SystemClock()
    universe_service = UniverseService(plan.universe, quote, coin_list, market.rules)
    state = MarketState([])
    service = MarketDataService(market.feed, state)
    tasks: list[asyncio.Task[None]] = []
    try:
        universe = await universe_service.build()
        _log_universe(universe)
        await service.set_symbols(universe.symbols, universe.rules)
        feed = asyncio.create_task(service.run(), name="market-feed")
        tasks = [
            feed,
            asyncio.create_task(_report_status(state, service), name="status"),
            asyncio.create_task(keep_universe_fresh(universe_service, service, clock,
                                                    plan.universe.refresh.total_seconds(),
                                                    held=lambda: set()),   # no positions until M2
                                name="universe-refresh"),
        ]
        duration = plan.run.duration
        done, _ = await asyncio.wait({feed}, timeout=duration.total_seconds() if duration else None)
        if feed in done:
            feed.result()
        log.info("run duration %s reached; stopping", format_duration(duration))
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await market.aclose()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config(args.plan)
    except FileNotFoundError:
        print(f"Plan file not found: {args.plan}\n"
              f"Copy plan.example.toml to plan.toml and edit it, or pass --plan PATH.", file=sys.stderr)
        return 2
    except PlanError as e:
        print(e, file=sys.stderr)
        return 2
    cfg = apply_overrides(cfg, args)
    print(describe(cfg, mock=args.mock), flush=True)
    duration, style = cfg.plan.run.duration, cfg.plan.strategy
    if duration is not None and duration < style.min_run:
        print(f"\nWarning: a {format_duration(duration)} run is short for the {style.style.value} style, "
              f"which needs at least {format_span(style.min_run)}. Open positions carry over to the next run.",
              flush=True)
    print("\nStreaming market data only: trading arrives in M2-M4, the terminal UI in M5. Ctrl+C to stop.\n", flush=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)   # one line per HTTP request is noise
    try:
        asyncio.run(run_market(cfg, mock=args.mock))
    except KeyboardInterrupt:
        log.info("stopped by user")
    except MarketError as e:
        log.error("market data unavailable: %s", e)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
