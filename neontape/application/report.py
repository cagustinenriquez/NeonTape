"""Session report: did this run earn money? (DESIGN.md 7.3, 8, 12.1)

The result is the change in equity after trading fees and AI cost. It is
compared with holding cash, with buying the session's coins at the start in
equal parts and holding them, and with buying and holding BTC. Hold baselines
pay the same fees and slippage as real trades.
"""
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal

from neontape.domain.plan import GoalSettings
from neontape.domain.report import SessionReport
from neontape.domain.trading import FeeModel


@dataclass(slots=True)
class SessionTracker:
    goal: GoalSettings
    fees: FeeModel
    started_ms: int = 0
    start_equity: Decimal = Decimal(0)
    start_asks: dict[str, Decimal] = field(default_factory=dict)

    def start(self, now_ms: int, equity: Decimal, asks: Mapping[str, Decimal]) -> None:
        self.started_ms, self.start_equity, self.start_asks = now_ms, equity, dict(asks)

    def result_pct(self, equity: Decimal, ai_cost: Decimal = Decimal(0)) -> Decimal:
        if not self.start_equity:
            return Decimal(0)
        return (equity - ai_cost - self.start_equity) / self.start_equity * 100

    def _hold_return(self, symbols: list[str], bids: Mapping[str, Decimal]) -> Decimal | None:
        symbols = [s for s in symbols if s in self.start_asks and s in bids]
        if not symbols or not self.start_equity:
            return None
        part = self.start_equity / len(symbols)
        slip = self.fees.slippage_bps / 10_000
        end = Decimal(0)
        for s in symbols:
            qty = part / (self.start_asks[s] * (1 + slip)) * (1 - self.fees.rate)
            end += qty * bids[s] * (1 - slip) * (1 - self.fees.rate)
        return (end / self.start_equity - 1) * 100

    def baselines(self, bids: Mapping[str, Decimal]) -> dict[str, Decimal]:
        out = {"hold cash": Decimal(0)}
        hold = self._hold_return(sorted(self.start_asks), bids)
        if hold is not None:
            out["hold the coins"] = hold
        btc = self._hold_return([s for s in self.start_asks if s.startswith("BTC")][:1], bids)
        if btc is not None:
            out["hold BTC"] = btc
        return out


def _ts(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def format_report(r: SessionReport) -> str:
    """Plain-text session report, printed at the end of a run and stored with it."""
    q = r.quote_asset
    minutes = (r.ended_ms - r.started_ms) // 60_000
    won, rule = r.verdict
    lines = [
        "=" * 64,
        f"SESSION REPORT   {_ts(r.started_ms)} -> {_ts(r.ended_ms)}  ({minutes // 60}h {minutes % 60}m)",
        f"Stopped because  {r.stop_reason}",
        "-" * 64,
        f"Start equity     {r.start_equity:>14,.2f} {q}",
        f"End equity       {r.end_equity:>14,.2f} {q}   (coins valued at bid minus selling fee)",
        f"Trading fees     {r.fees_paid:>14,.2f} {q}   (included in equity)",
        f"AI cost          {r.ai_cost:>14,.2f} {q}",
        f"RESULT           {r.result:>+14,.2f} {q}   ({r.result_pct:+.2f} %)",
        f"Fills            {r.fills:>14}       realized P&L {r.realized_pnl:+,.2f} {q}",
        "-" * 64,
        "Compared with (same period, same fees):",
    ]
    lines += [f"  {name:<15}{pct:>+10.2f} %" for name, pct in r.baselines.items()]
    lines += ["-" * 64, f"VERDICT          {'WIN' if won else 'NO WIN'}: goal was to {rule}"]
    if r.positions:
        lines += ["-" * 64, "Open positions (kept for the next run unless on_end = close_all):"]
        for p in r.positions:
            price = f"{p.price.normalize():,f}" if p.price is not None else "-"
            lines.append(f"  {p.symbol:<10} {p.quantity.normalize():>14,f}  entry {p.avg_entry:,.4f}  now {price}"
                         f"  value {p.value:,.2f}  unrealized {p.unrealized:+,.2f}")
    lines += ["-" * 64,
              f"Account since it started: {r.account_start:,.2f} -> {r.end_equity:,.2f} {q} ({r.account_pct:+.2f} %)",
              "=" * 64]
    return "\n".join(lines)
