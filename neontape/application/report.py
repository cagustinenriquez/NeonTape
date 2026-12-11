"""Session report: did this run earn money? (DESIGN.md 7.3, 8, 12.1)

The result is the change in equity after trading fees and AI cost. It is
compared with holding cash, with buying the session's coins at the start in
equal parts and holding them, and with buying and holding BTC. Hold baselines
pay the same fees and slippage as real trades.
"""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from neontape.domain.plan import GoalSettings
from neontape.domain.report import ClosedTrade, CoinLine, EquityCurve, SessionReport, TradeStats
from neontape.domain.trading import FeeModel, Fill, Side


EXIT_KINDS = ("trailing stop", "stop-loss", "take-profit", "max_hold", "kill switch", "target", "end of run")
SAMPLE_MS = 60_000      # one equity sample per minute for the equity line


def exit_kind(reason: str) -> str:
    """Group engine exits by what caused them, from the reason the engine gave."""
    return next((k for k in EXIT_KINDS if k in reason), "other")


@dataclass(slots=True)
class _CoinTally:
    buys: int = 0
    sells: int = 0
    realized: Decimal = Decimal(0)
    fees: Decimal = Decimal(0)


class SessionTracker:
    """Collects what the session report needs while the run goes on."""

    def __init__(self, goal: GoalSettings, fees: FeeModel, quote_asset: str):
        self.goal = goal
        self.fees = fees
        self.quote_asset = quote_asset
        self.started_ms = 0
        self.start_equity = Decimal(0)
        self.start_asks: dict[str, Decimal] = {}
        self._samples: list[Decimal] = []
        self._last_sample_ms = 0
        self._low: tuple[Decimal, int] | None = None
        self._peak: tuple[Decimal, int] | None = None
        self._max_dd: tuple[Decimal, int, int] = (Decimal(0), 0, 0)    # (pct, from_ms, to_ms)
        self._closed: list[ClosedTrade] = []
        self._coins: dict[str, _CoinTally] = {}
        self._volume = Decimal(0)
        self.exits: dict[str, int] = {}
        self.events: list[str] = []

    def start(self, now_ms: int, equity: Decimal, asks: Mapping[str, Decimal]) -> None:
        self.started_ms, self.start_equity, self.start_asks = now_ms, equity, dict(asks)
        self.observe(now_ms, equity)

    # --- recording ------------------------------------------------------------
    def observe(self, now_ms: int, equity: Decimal) -> None:
        """Feed the current equity (every few seconds): low, peak, max drawdown, equity line."""
        if self._low is None or equity < self._low[0]:
            self._low = (equity, now_ms)
        if self._peak is None or equity > self._peak[0]:
            self._peak = (equity, now_ms)
        peak, peak_ms = self._peak
        dd = (peak - equity) / peak * 100 if peak else Decimal(0)
        if dd > self._max_dd[0]:
            self._max_dd = (dd, peak_ms, now_ms)
        if not self._samples or now_ms - self._last_sample_ms >= SAMPLE_MS:
            self._samples.append(equity)
            self._last_sample_ms = now_ms

    def on_fill(self, f: Fill, pnl: Decimal) -> None:
        tally = self._coins.setdefault(f.symbol, _CoinTally())
        tally.fees += f.fee if f.fee_asset == self.quote_asset else f.fee * f.price
        self._volume += f.notional
        if f.side == Side.BUY:
            tally.buys += 1
        else:
            tally.sells += 1
            tally.realized += pnl
            self._closed.append(ClosedTrade(f.order_id, f.symbol, f.time_ms, pnl))

    def on_exit(self, symbol: str, reason: str) -> None:
        kind = exit_kind(reason)
        self.exits[kind] = self.exits.get(kind, 0) + 1

    def note(self, now_ms: int, text: str) -> None:
        self.events.append(f"{text} ({_ts(now_ms)})")

    # --- reading --------------------------------------------------------------
    def trades(self) -> TradeStats:
        return TradeStats(tuple(self._closed), sum(c.buys for c in self._coins.values()),
                          sum(c.sells for c in self._coins.values()), self._volume)

    def coin_lines(self) -> tuple[CoinLine, ...]:
        return tuple(CoinLine(s, c.buys, c.sells, c.realized, c.fees) for s, c in sorted(self._coins.items()))

    def curve(self, now_ms: int, equity: Decimal) -> EquityCurve:
        self.observe(now_ms, equity)
        assert self._low is not None and self._peak is not None
        samples = self._samples if self._samples[-1] == equity else [*self._samples, equity]
        dd, dd_from, dd_to = self._max_dd
        return EquityCurve(tuple(samples), self._low[0], self._low[1], self._peak[0], self._peak[1],
                           dd, dd_from, dd_to)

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


def _hm(ms: int, long_run: bool) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%m-%d %H:%M" if long_run else "%H:%M")


SPARK = "▁▂▃▄▅▆▇█"


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def sparkline(samples: Sequence[Decimal], width: int = 56) -> str:
    """Equity over time as one line of block characters (evenly spaced samples)."""
    if len(samples) < 2:
        return ""
    n = len(samples)
    picked = [samples[round(i * (n - 1) / (width - 1))] for i in range(width)] if n > width else list(samples)
    lo, hi = min(picked), max(picked)
    if hi == lo:
        return SPARK[3] * len(picked)
    return "".join(SPARK[int((v - lo) / (hi - lo) * (len(SPARK) - 1))] for v in picked)


def format_report(r: SessionReport) -> str:
    """Plain-text session report, printed at the end of a run and stored with it."""
    q = r.quote_asset
    minutes = (r.ended_ms - r.started_ms) // 60_000
    long_run = minutes >= 24 * 60
    won, rule = r.verdict
    rule_line, thin = "=" * 64, "-" * 64
    ai = r.ai
    plan = f"{r.style} style; AI: " + (f"{ai.maker} ({ai.model})" if ai is not None else "none (manual trading)")
    lines = [
        rule_line,
        f"SESSION REPORT   {_ts(r.started_ms)} -> {_ts(r.ended_ms)}  ({minutes // 60}h {minutes % 60}m)",
        f"Stopped because  {r.stop_reason}",
        f"Plan             {plan}",
        thin,
        f"Start equity     {r.start_equity:>14,.2f} {q}",
        f"End equity       {r.end_equity:>14,.2f} {q}   (coins valued at bid minus selling fee)",
        f"Trading fees     {r.fees_paid:>14,.2f} {q}   (included in equity)",
        f"AI cost          {r.ai_cost:>14,.{4 if 0 < r.ai_cost < Decimal('0.01') else 2}f} {q}",
        f"RESULT           {r.result:>+14,.2f} {q}   ({r.result_pct:+.2f} %)",
        "Pace             " + (f"{r.pct_per_hour:+.3f} %/hour = {r.pct_per_day:+.2f} %/day   "
                               "(the result spread evenly over the run; not a forecast)"
                               if r.pct_per_hour is not None and r.pct_per_day is not None
                               else "run shorter than 1 hour: no pace"),
        thin,
        "Compared with (same period, same fees):",
    ]
    lines += [f"  {name:<15}{pct:>+10.2f} %" for name, pct in r.baselines.items()]
    if won and r.result < 0:      # e.g. beat_hold met in a falling market: say plainly that money was lost
        verdict = f"WIN, but money was lost ({r.result_pct:+.2f} %): goal was to {rule}"
    else:
        verdict = f"{'WIN' if won else 'NO WIN'}: goal was to {rule}"
    lines += [f"VERDICT          {verdict}", thin]

    c = r.curve
    if c is not None:
        spark = sparkline(c.samples)
        if spark:
            lines.append(f"Equity           {spark}")
        lines.append(f"{'' if spark else 'Equity':<17}low {c.low:,.2f} ({_hm(c.low_ms, long_run)}), "
                     f"peak {c.peak:,.2f} ({_hm(c.peak_ms, long_run)}) UTC")
        lines.append("Max drawdown     " + (
            f"-{c.max_drawdown_pct:.2f} %  ({_hm(c.drawdown_from_ms, long_run)} -> "
            f"{_hm(c.drawdown_to_ms, long_run)} UTC)" if c.max_drawdown_pct > 0 else "none"))
        lines.append(thin)

    t = r.trades
    lines.append(f"Orders filled    {_count(t.buys, 'buy')}, {_count(t.sells, 'sell')}; volume {t.volume:,.2f} {q}")
    if t.closed:
        wr = t.win_rate_pct or Decimal(0)
        avg = [f"average win {t.avg_win:+,.2f}" if t.avg_win is not None else "",
               f"average loss {t.avg_loss:+,.2f}" if t.avg_loss is not None else ""]
        lines.append(f"Closed trades    {len(t.closed)}: {len(t.wins)} won ({wr:.0f} %), {len(t.losses)} lost; "
                     + ", ".join(a for a in avg if a))
        best, worst = t.best, t.worst
        if best is not None and worst is not None and len(t.closed) > 1:
            lines.append(f"Best / worst     {best.pnl:+,.2f} {best.symbol} / {worst.pnl:+,.2f} {worst.symbol}")
    else:
        lines.append("Closed trades    none")
    lines.append(f"P&L              realized {r.realized_pnl:+,.2f}, unrealized {r.unrealized:+,.2f} {q}")
    fees = r.fees_paid + r.fees_due
    if fees > 0:
        due = f" ({r.fees_due:,.2f} still due on coins held)" if r.fees_due > 0 else ""
        share = r.fee_share_pct
        lines.append(f"Fees             {fees:,.2f} {q}{due}" + (
            f" = {share:.0f} % of the gross result (+{r.gross:,.2f})" if share is not None
            else f"; the result before fees was {r.gross:+,.2f}"))
    else:
        lines.append("Fees             none")
    lines.append("Engine exits     " + (", ".join(f"{k} {n}" for k, n in r.exits.items()) or "none"))
    risk = [f"{r.risk_rejections} rejected"] + list(r.risk_events)
    lines.append("Risk check       " + "; ".join(risk))
    for i, change in enumerate(r.setting_changes):
        lines.append(f"{'Settings changed' if i == 0 else '':<17}{change}")
    for i, cl in enumerate(r.coins):
        lines.append(f"{'By coin' if i == 0 else '':<17}{cl.symbol:<10} {_count(cl.buys, 'buy')}, "
                     f"{_count(cl.sells, 'sell')}  "
                     f"realized {cl.realized:+,.2f}  fees {cl.fees:,.2f}")
    lines.append(thin)

    if ai is not None:
        lines.append(f"AI               {_count(ai.reviews, 'review')} ({ai.failed} failed); actions: "
                     f"{ai.executed} executed, {ai.rejected} rejected, {_count(ai.holds, 'hold')}")
        u = ai.usage
        if u.input_tokens or u.output_tokens or ai.cost:
            per = f", {ai.cost / ai.reviews:.4f} per review" if ai.reviews else ""
            lines.append(f"AI tokens        in {u.input_tokens:,}, out {u.output_tokens:,}, cache read "
                         f"{u.cache_read_tokens:,}, cache write {u.cache_write_tokens:,}; cost {ai.cost:,.4f} {q}{per}")
        lines.append(thin)

    if r.positions:
        lines.append("Open positions (kept for the next run unless on_end = close_all):")
        for p in r.positions:
            price = f"{p.price.normalize():,f}" if p.price is not None else "-"
            lines.append(f"  {p.symbol:<10} {p.quantity.normalize():>14,f}  entry {p.avg_entry:,.4f}  now {price}"
                         f"  value {p.value:,.2f}  unrealized {p.unrealized:+,.2f}")
        lines.append(thin)
    lines += [f"Account since it started: {r.account_start:,.2f} -> {r.end_equity:,.2f} {q} ({r.account_pct:+.2f} %)",
              rule_line]
    return "\n".join(lines)
