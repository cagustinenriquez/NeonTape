"""Composition root and command line.

  neontape run --plan plan.toml [--duration 1h] [--ui terminal,web|none] [--mock]

This is the only module that chooses adapters. Wired so far: market data,
the coin universe, the paper account and broker, SQLite storage and terminal
commands (M1-M2). Next: risk (M3), AI (M4), report and UIs (M5/M6).
"""
import argparse
import asyncio
import dataclasses
import logging
import os
import signal
import sys
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from neontape.application.app import PaperTradingApp
from neontape.application.council import CouncilDecisionMaker
from neontape.application.decisions import DecisionCycle
from neontape.application.market_data import MarketDataService
from neontape.application.market_state import MarketState
from neontape.application.report import format_report
from neontape.application.risk import RiskManager
from neontape.application.snapshot import SnapshotBuilder
from neontape.application.trading import TradingService
from neontape.application.universe import UniverseService, keep_universe_fresh
from neontape.config import (
    DEFAULT_MODELS, KNOWN_PRICES, AIModelSettings, AIProvider, AppConfig, PlanError, format_duration, format_span, load_config, model_fits, parse_duration, parse_ui,
)
from neontape.domain.account import Account
from neontape.domain.controls import AIChoice
from neontape.domain.decision import ModelPrice
from neontape.domain.market import MarketError
from neontape.domain.plan import ApprovalMode, UniverseSource
from neontape.domain.trading import FeeModel
from neontape.domain.universe import Universe
from neontape.domain.trading import Order
from neontape.ports.outbound import CoinListProvider, DecisionMaker, Repository

log = logging.getLogger("neontape")
STATUS_EVERY_SECONDS = 60
QUOTE_WAIT_SECONDS = 20
DEFAULT_DB = Path("data/account.db")
API_KEY_ENV = {UniverseSource.COINMARKETCAP: "CMC_API_KEY", UniverseSource.COINGECKO: "COINGECKO_API_KEY"}
OPENROUTER_KEY_ENV = "OPENROUTER_API_KEY"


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
    run.add_argument("--ai", choices=[p.value for p in AIProvider], default=None,
                     help="decision maker: anthropic (Claude, paid), rule_based (free, for testing) or none "
                          "(overrides [ai] provider)")
    run.add_argument("--model", default=None,
                     help="AI model (overrides [ai] model), e.g. claude-opus-5-5 or, with --ai openrouter, "
                          "openai/gpt-5")
    run.add_argument("--mock", action="store_true", help="use fake prices instead of Binance (no internet needed)")
    run.add_argument("--db", type=Path, default=DEFAULT_DB,
                     help=f"account database (default: {DEFAULT_DB}); delete it or use another path to start over")
    return p


def apply_overrides(cfg: AppConfig, args: argparse.Namespace) -> AppConfig:
    plan, ui = cfg.plan, cfg.ui
    if args.duration is not _NOT_GIVEN:
        plan = dataclasses.replace(plan, run=dataclasses.replace(plan.run, duration=args.duration))
    if args.ai is not None or args.model is not None:
        ai = cfg.ai
        provider = AIProvider(args.ai) if args.ai is not None else ai.provider
        model = args.model or ai.model
        if provider == AIProvider.COUNCIL:
            if args.model is not None:
                raise SetupError("--model doesn't apply to the council; set its members with [ai] council "
                                 "in plan.toml (see plan.example.toml)")
            model = AIProvider.COUNCIL.value
        if args.model is None and not model_fits(provider, model):     # e.g. --ai anthropic with an OpenRouter plan
            model = DEFAULT_MODELS.get(provider, model)
        price = ai.price
        if model != ai.model:
            known = KNOWN_PRICES.get(model)
            price = ModelPrice(*(Decimal(x) for x in known)) if known else None
        cfg = dataclasses.replace(cfg, ai=dataclasses.replace(ai, provider=provider, model=model, price=price))
        if provider == AIProvider.ANTHROPIC and price is None:
            raise SetupError(f"no known prices for model {model}; add them to [ai] (see plan.example.toml)")
        if provider == AIProvider.OPENROUTER and "/" not in model:
            raise SetupError(f"{model!r} is not an OpenRouter model ID; pass one like --model openai/gpt-5 "
                             "(see https://openrouter.ai/models)")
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
        f"AI          {_describe_ai(cfg)}",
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


def _describe_ai(cfg: AppConfig) -> str:
    ai, budget = cfg.ai, cfg.plan.ai_budget
    if ai.provider == AIProvider.NONE:
        return "none (manual trading only)"
    if ai.provider == AIProvider.RULE_BASED:
        return "rule_based (simple built-in rules, free; for testing the pipeline)"
    if ai.provider == AIProvider.COUNCIL:
        names = " + ".join(m.model for m in ai.members)
        return (f"council of {names} (effort {ai.effort.value}; a trade needs all of them), budget "
                f"{budget.max_cost_per_day_usd} USD/day, at least {budget.min_seconds_between_reviews} s between reviews")
    if ai.provider == AIProvider.OPENROUTER:
        return (f"{ai.model} via OpenRouter (effort {ai.effort.value}), budget {budget.max_cost_per_day_usd} "
                f"USD/day, at least {budget.min_seconds_between_reviews} s between reviews")
    return (f"{ai.model} (effort {ai.effort.value}), budget {budget.max_cost_per_day_usd} USD/day, "
            f"at least {budget.min_seconds_between_reviews} s between reviews")


async def _check_decision_maker(maker: DecisionMaker | None) -> None:
    from neontape.adapters.ai.claude import ClaudeDecisionMaker
    from neontape.adapters.ai.openrouter import OpenRouterDecisionMaker
    if isinstance(maker, CouncilDecisionMaker):
        for m in maker.members:
            await _check_decision_maker(m)
    elif isinstance(maker, ClaudeDecisionMaker):
        try:
            log.info("AI: %s is ready", await maker.check())
        except Exception as e:
            raise SetupError(f"Claude is not available: {e}\nSign in with `ant auth login` or set "
                             "ANTHROPIC_API_KEY; or run with --ai rule_based (free) or --ai none") from None
    elif isinstance(maker, OpenRouterDecisionMaker):
        try:
            log.info("AI: %s is ready", await maker.check())
        except Exception as e:
            raise SetupError(f"OpenRouter is not available: {e}") from None


def _decision_maker(cfg: AppConfig) -> DecisionMaker | None:
    """Only the composition root knows the adapters (DESIGN.md 9.4)."""
    ai = cfg.ai
    if ai.provider == AIProvider.NONE:
        return None
    if cfg.plan.approval.mode == ApprovalMode.MANUAL:
        raise SetupError('manual approval of AI trades comes after the MVP (DESIGN.md 13.1): set [approval] '
                         'mode = "auto", or run with --ai none and trade by hand')
    if ai.provider == AIProvider.RULE_BASED:
        from neontape.adapters.ai.rule_based import RuleBasedDecisionMaker
        return RuleBasedDecisionMaker()
    if ai.provider == AIProvider.COUNCIL:
        return CouncilDecisionMaker([_member(m) for m in ai.members])
    return _member(ai)


def _choice_key(cfg: AppConfig) -> str:
    return AIProvider.COUNCIL.value if cfg.ai.provider == AIProvider.COUNCIL else cfg.ai.model


async def _ai_choices(cfg: AppConfig, maker: DecisionMaker | None) -> list[tuple[AIChoice, DecisionMaker]]:
    """Who the user may switch to during the run (D35): the council and each model
    alone. Models other than the starting one are offered only if their
    credentials work (free checks, no tokens); otherwise they're left out."""
    ai = cfg.ai
    if maker is None or ai.provider not in (AIProvider.ANTHROPIC, AIProvider.OPENROUTER, AIProvider.COUNCIL):
        return []
    singles: dict[str, DecisionMaker] = {}
    if isinstance(maker, CouncilDecisionMaker):
        singles = {m.model: d for m, d in zip(ai.members, maker.members)}
    else:
        singles[ai.model] = maker
    missing = []
    for m in ai.members:
        if m.model in singles:
            continue
        try:
            d = _member(dataclasses.replace(m, effort=ai.effort))
            await _check_decision_maker(d)
            singles[m.model] = d
        except SetupError as e:
            missing.append(f"{m.model}: {str(e).splitlines()[0]}")
    if missing:
        log.info("AI switch: the council is not offered (%s)", "; ".join(missing))
    choices: list[tuple[AIChoice, DecisionMaker]] = []
    if isinstance(maker, CouncilDecisionMaker):
        choices.append((AIChoice(AIProvider.COUNCIL.value, "Council: " + " + ".join(singles)), maker))
    elif not missing:
        council = CouncilDecisionMaker([singles[m.model] for m in ai.members])
        names = " + ".join(m.model for m in ai.members)
        choices.append((AIChoice(AIProvider.COUNCIL.value, "Council: " + names), council))
    choices += [(AIChoice(model, f"{model} alone"), d) for model, d in singles.items()]
    return choices


def _member(ai: AIModelSettings) -> DecisionMaker:
    if ai.provider == AIProvider.OPENROUTER:
        from neontape.adapters.ai.openrouter import OpenRouterDecisionMaker
        key = os.environ.get(OPENROUTER_KEY_ENV, "").strip()
        if not key:
            raise SetupError(f"OpenRouter needs an API key in the environment variable {OPENROUTER_KEY_ENV}; "
                             "or run with --ai rule_based (free) or --ai none")
        return OpenRouterDecisionMaker(ai.model, ai.effort.value, key)
    from neontape.adapters.ai.claude import ClaudeDecisionMaker
    assert ai.price is not None     # checked when the plan was loaded
    return ClaudeDecisionMaker(ai.model, ai.effort.value, ai.price)


def _fmt(value: Decimal, step: Decimal) -> str:
    """Show a price with the exchange's precision (tick size)."""
    return f"{value.quantize(step.normalize()):,f}" if step > 0 else f"{value:,f}"


async def _report_status(state: MarketState, market: MarketDataService, app: PaperTradingApp) -> None:
    """Temporary status output until the terminal dashboard exists (M5)."""
    while True:
        await asyncio.sleep(STATUS_EVERY_SECONDS)
        feed = "connected" if state.connected else f"DISCONNECTED: {state.status_detail}"
        cash, equity, positions = app.portfolio()
        result = app.report()
        log.info("equity %.2f %s (%+.2f %% this session), cash %.2f, %d position(s) | feed %s, %d coins",
                 equity, app.quote_asset, result.result_pct, cash, len(positions), feed, len(state.symbols))
        r = app.risk_status()
        log.info("risk: drawdown %.2f %% from peak %.2f, today %+.2f %%, %d/%d orders this hour%s%s",
                 r.drawdown_pct, r.peak, r.day_pct, r.orders_last_hour, r.max_orders_per_hour,
                 " | DAILY LIMIT HIT" if r.daily_limit_hit else "",
                 f" | KILL SWITCH ({r.kill_reason})" if r.kill_switch else "")
        for s in state.symbols:
            q, t, rules = state.quote(s), state.last_trade(s), market.symbol_rules.get(s)
            tick = rules.tick_size if rules else Decimal(0)
            price = _fmt(t.price, tick) if t else "-"
            book = f"bid {_fmt(q.bid, tick)} ask {_fmt(q.ask, tick)} ({q.spread_bps:.3f} bps)" if q else "no quote"
            log.info("  %-12s %16s  %s", s, price, book)


def _log_universe(u: Universe) -> None:
    log.info("universe: %d coins", len(u.symbols))
    for s in u.symbols:
        r = u.rules[s]
        log.info("  %-12s 24h volume %14s USD | tick %s, step %s, min order %s %s", s,
                 f"{u.volumes[s]:,.0f}", r.tick_size.normalize(), r.step_size.normalize(),
                 r.min_notional.normalize(), r.quote_asset)


FRONT_DIR = Path(__file__).resolve().parent.parent / "front"     # the web dashboard page (D29)


class SetupError(Exception):
    pass


def _open_account(repo: Repository, cfg: AppConfig, now_ms: int) -> tuple[Account, list[Order]]:
    plan = cfg.plan
    loaded = repo.load()
    if loaded is None:
        q = plan.account.quote_asset
        account = Account(q, plan.account.starting_usd, now_ms, balances={q: plan.account.starting_usd})
        repo.create(account)
        log.info("new paper account with %s %s", plan.account.starting_usd, q)
        return account, []
    account, orders = loaded
    if account.quote_asset != plan.account.quote_asset:
        raise SetupError(f"this account is in {account.quote_asset} but the plan says {plan.account.quote_asset}; "
                         "use another --db for a new account")
    if account.starting_usd != plan.account.starting_usd:
        log.info("continuing the existing account (started with %s %s); account.starting_usd = %s only applies "
                 "to a new account", account.starting_usd, account.quote_asset, plan.account.starting_usd)
    return account, orders


async def _wait_for_quotes(state: MarketState, symbols: tuple[str, ...], timeout: float) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline and any(state.quote(s) is None for s in symbols):
        await asyncio.sleep(0.2)
    missing = [s for s in symbols if state.quote(s) is None]
    if missing:
        log.warning("no prices yet for %s; their hold baseline is skipped", ", ".join(missing))


async def run_session(cfg: AppConfig, *, mock: bool, db: Path, summary: str) -> None:
    from neontape.adapters.broker.paper import PaperBroker
    from neontape.adapters.clock.system import SystemClock
    from neontape.adapters.market.binance import BinanceMarket, BinanceVolumeCoinList
    from neontape.adapters.market.coin_lists import CoinGeckoCoinList, CoinMarketCapCoinList
    from neontape.adapters.market.mock import MockMarket
    from neontape.adapters.storage.sqlite import SqliteRepository
    from neontape.adapters.ui.terminal import TerminalCommands
    if cfg.ui.web:
        try:
            from neontape.adapters.ui.web import WebDashboard, WebSetupError
        except ImportError:
            raise SetupError('the web dashboard needs FastAPI and uvicorn: pip install -e ".[web]"') from None

    plan = cfg.plan
    quote, source = plan.account.quote_asset, plan.universe.source
    maker = _decision_maker(cfg)
    await _check_decision_maker(maker)
    ai_choices = await _ai_choices(cfg, maker)
    clock = SystemClock()
    repo = SqliteRepository(db)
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

    loop = asyncio.get_running_loop()
    terminal: TerminalCommands | None = None
    web: WebDashboard | None = None
    tasks: list[asyncio.Task[None]] = []
    try:
        account, open_orders = _open_account(repo, cfg, clock.now_ms())
        universe_service = UniverseService(plan.universe, quote, coin_list, market.rules)
        state = MarketState([])
        service = MarketDataService(market.feed, state)
        universe = await universe_service.build()
        _log_universe(universe)
        held = set(account.positions) | {o.symbol for o in open_orders}
        extra = tuple(sorted(held - set(universe.symbols)))     # coins held from earlier runs
        extra_rules = await market.rules.rules(extra) if extra else {}
        await service.set_symbols(universe.symbols + extra, universe.rules | extra_rules)

        fees = FeeModel(plan.fees.rate, plan.fees.slippage_bps)
        broker = PaperBroker(fees, state.quote, lambda s: service.symbol_rules.get(s), clock)
        broker.restore(open_orders)
        risk = RiskManager(plan.risk, repo, clock)
        trading = TradingService(account, open_orders, broker, repo, state, lambda s: service.symbol_rules.get(s),
                                 fees, clock, risk, plan.strategy)
        service.listeners.append(trading.on_market_event)
        app = PaperTradingApp(plan, trading, repo, clock, state)
        app.set_names(await market.rules.asset_names())     # display only; {} if unavailable
        if maker is not None:
            app.ai = DecisionCycle(plan, trading, maker, SnapshotBuilder(plan, trading, market.feed, clock), repo,
                                   clock, universe.symbols, start_equity=lambda: app.start_equity)
            service.listeners.append(app.ai.on_market_event)
            app.set_ai_choices(ai_choices, _choice_key(cfg))

        feed = asyncio.create_task(service.run(), name="market-feed")
        tasks.append(feed)
        await _wait_for_quotes(state, universe.symbols + extra, QUOTE_WAIT_SECONDS)
        app.start(universe.symbols, summary)
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, app.stop, "stopped by user (Ctrl+C)")
        if cfg.ui.terminal:
            terminal = TerminalCommands(app)
            terminal.attach(loop)
        if cfg.ui.web:
            web = WebDashboard(app, plan, FRONT_DIR, cfg.ui.web_port)
            try:
                await web.start()
            except WebSetupError as e:
                web = None
                raise SetupError(str(e)) from None
        tasks += [
            asyncio.create_task(_report_status(state, service, app), name="status"),
            asyncio.create_task(keep_universe_fresh(universe_service, service, clock,
                                                    plan.universe.refresh.total_seconds(),
                                                    held=trading.held_symbols,
                                                    on_change=app.set_tradable),
                                name="universe-refresh"),
            asyncio.create_task(app.watch(), name="watch"),
        ]
        ai_task = asyncio.create_task(app.ai.run(), name="ai") if app.ai is not None else None
        if ai_task is not None:
            tasks.append(ai_task)
        duration = plan.run.duration
        stopped = asyncio.create_task(app.stopped.wait())
        done, _ = await asyncio.wait({feed, stopped}, timeout=duration.total_seconds() if duration else None,
                                     return_when=asyncio.FIRST_COMPLETED)
        stopped.cancel()
        if feed in done:
            try:
                feed.result()
            except Exception as e:
                log.error("market feed failed: %s", e)
            app.stop("the market feed stopped")
        elif not app.stopped.is_set():
            app.stop(f"run duration {format_duration(duration)} reached")
        log.info("ending the run: %s", app.stop_reason)
        if ai_task is not None:     # no AI orders while the run is being closed
            ai_task.cancel()
            await asyncio.gather(ai_task, return_exceptions=True)
        if terminal is not None:
            terminal.detach()
            terminal = None
        if web is not None:
            web.stop_commands()
        report = await app.finish()
        print("\n" + format_report(report), flush=True)
        if web is not None:
            await web.publish_final(report)
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)
        if terminal is not None:
            terminal.detach()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if web is not None:
            await web.close()
        await market.aclose()
        leaves: list[DecisionMaker | None] = [m for _, m in ai_choices if not isinstance(m, CouncilDecisionMaker)]
        for m in leaves or [maker]:
            closer = getattr(m, "aclose", None)
            if closer is not None:
                await closer()
        repo.close()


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
    try:
        cfg = apply_overrides(cfg, args)
    except SetupError as e:
        print(e, file=sys.stderr)
        return 2
    print(describe(cfg, mock=args.mock), flush=True)
    duration, style = cfg.plan.run.duration, cfg.plan.strategy
    if duration is not None and duration < style.min_run:
        print(f"\nWarning: a {format_duration(duration)} run is short for the {style.style.value} style, "
              f"which needs at least {format_span(style.min_run)}. Open positions carry over to the next run.",
              flush=True)
    who = "you and the AI" if cfg.ai.provider != AIProvider.NONE else "you (manual commands)"
    print(f"\nPaper trading: {who}. Account: {args.db}. Type 'help' for commands, Ctrl+C to stop.\n", flush=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)   # one line per HTTP request is noise
    try:
        asyncio.run(run_session(cfg, mock=args.mock, db=args.db, summary=describe(cfg, mock=args.mock)))
    except KeyboardInterrupt:
        log.info("stopped by user")
    except MarketError as e:
        log.error("market data unavailable: %s", e)
        return 2
    except SetupError as e:
        log.error("%s", e)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
