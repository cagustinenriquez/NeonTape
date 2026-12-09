"""Composition root and command line.

  neontape run --plan plan.toml [--duration 1h] [--ui terminal,web|none] [--mock]

M0: loads and validates the plan, prints a summary and exits. Later milestones
wire the adapters here (market data M1, broker and storage M2, AI M4, UIs M5/M6).
"""
import argparse
import dataclasses
import sys
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

from neontape.config import AppConfig, PlanError, format_duration, load_config, parse_duration, parse_ui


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
                     help="15m, 30m, 1h, 6h, 8h, any Nm/Nh, or until-stopped (overrides [run] duration)")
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
    r = p.risk
    uis = [name for name, on in (("terminal", ui.terminal), (f"web :{ui.web_port}", ui.web)) if on] or ["none"]
    lines = [
        f"Account     {p.account.starting_usd} USD (as {p.account.quote_asset})",
        f"Coins       {', '.join(p.market.symbols)}",
        f"Prices      {'mock (fake prices)' if mock else p.market.endpoint.value}",
        f"Fees        {(p.fees.rate * 100).normalize():f} % per side, slippage {p.fees.slippage_bps} bps",
        f"AI          {cfg.ai.provider.value} {cfg.ai.model} (effort {cfg.ai.effort.value}), "
        f"budget {p.ai_budget.max_cost_per_day_usd} USD/day",
        f"Reviews     on {p.triggers.candle_close} candle close, {p.triggers.price_move_pct} % moves, "
        f"heartbeat {p.triggers.heartbeat_minutes} min",
        f"Approval    {p.approval.mode.value}",
        f"Risk        max {r.max_trade_pct} % per trade, {r.max_position_pct} % per coin, "
        f"kill switch at -{r.max_drawdown_pct} % ({r.on_kill_switch.value})",
        f"Run         {format_duration(p.run.duration)}, at the end: {p.run.on_end.value} positions",
        f"UI          {', '.join(uis)}",
    ]
    return "\n".join(lines)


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
    print(describe(cfg, mock=args.mock))
    print("\nPlan is valid. Trading is not implemented yet (milestones M1-M4), so nothing else happens.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
