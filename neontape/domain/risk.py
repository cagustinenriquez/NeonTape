"""Risk rules (DESIGN.md 5.4, 5.6, 7, 7.2). Pure functions, no I/O.

Each check returns a list of violations (empty = allowed), so a rejection can
explain every reason at once. Exits placed by the engine itself (stop-loss,
take-profit, kill switch, end of run) are not subject to these checks.
"""
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from neontape.domain.account import Position
from neontape.domain.plan import ExitMethod, RiskSettings, StrategySettings


@dataclass(frozen=True, slots=True)
class Level:
    """A stop-loss or take-profit given as a price or as a percentage of the entry."""
    value: Decimal
    percent: bool

    def below(self, entry: Decimal) -> Decimal:
        return entry * (1 - self.value / 100) if self.percent else self.value

    def above(self, entry: Decimal) -> Decimal:
        return entry * (1 + self.value / 100) if self.percent else self.value


@dataclass(frozen=True, slots=True)
class BuyContext:
    equity: Decimal
    cash_available: Decimal
    position_value: Decimal          # current value of the coin already held
    notional: Decimal                # value of this order
    entry: Decimal                   # expected fill price
    stop_loss: Decimal | None
    take_profit: Decimal | None
    round_trip_pct: Decimal          # fees + spread + slippage to buy and sell, in %
    orders_last_hour: int
    kill_switch: bool
    daily_limit_hit: bool


def _pct(part: Decimal, whole: Decimal) -> Decimal:
    return part / whole * 100 if whole else Decimal(0)


def level_violations(risk: RiskSettings, entry: Decimal, stop: Decimal | None, take_profit: Decimal | None,
                     round_trip_pct: Decimal, need_take_profit: bool = True) -> list[str]:
    """`need_take_profit` is False only when moving the levels of a position
    whose exit method has no take-profit (ai_decides)."""
    out = []
    if stop is None:
        if risk.require_stop_loss:
            out.append("a stop-loss is required")
    elif stop >= entry:
        out.append(f"stop-loss {stop:.8g} must be below the entry price {entry:.8g}")
    elif _pct(entry - stop, entry) > risk.max_stop_loss_pct:
        out.append(f"stop-loss is {_pct(entry - stop, entry):.2f} % below entry; at most {risk.max_stop_loss_pct} %")
    if take_profit is None:
        if need_take_profit:
            out.append("a take-profit is required (the profit hurdle is checked against it)")
    elif take_profit <= entry:
        out.append(f"take-profit {take_profit:.8g} must be above the entry price {entry:.8g}")
    else:
        hurdle = risk.min_profit_to_cost_ratio * round_trip_pct
        gain = _pct(take_profit - entry, entry)
        if gain < hurdle:
            out.append(f"take-profit is +{gain:.2f} %, below the profit hurdle of +{hurdle:.2f} % "
                       f"({risk.min_profit_to_cost_ratio} x round-trip cost {round_trip_pct:.2f} %)")
    return out


def buy_violations(risk: RiskSettings, c: BuyContext) -> list[str]:
    out = []
    if c.kill_switch:
        out.append("the kill switch is active: buying is stopped until you type 'resume'")
    if c.daily_limit_hit:
        out.append(f"the daily loss limit (-{risk.daily_loss_limit_pct} %) was reached: buying resumes tomorrow (UTC)")
    if c.orders_last_hour >= risk.max_orders_per_hour:
        out.append(f"already {c.orders_last_hour} orders in the last hour (max {risk.max_orders_per_hour})")
    if _pct(c.notional, c.equity) > risk.max_trade_pct:
        out.append(f"order is {_pct(c.notional, c.equity):.1f} % of equity; max {risk.max_trade_pct} % "
                   f"({c.equity * risk.max_trade_pct / 100:,.2f})")
    if _pct(c.position_value + c.notional, c.equity) > risk.max_position_pct:
        out.append(f"this coin would be {_pct(c.position_value + c.notional, c.equity):.1f} % of equity; "
                   f"max {risk.max_position_pct} %")
    if _pct(c.cash_available - c.notional, c.equity) < risk.min_cash_reserve_pct:
        out.append(f"cash would drop below the {risk.min_cash_reserve_pct} % reserve "
                   f"({c.equity * risk.min_cash_reserve_pct / 100:,.2f})")
    return out + level_violations(risk, c.entry, c.stop_loss, c.take_profit, c.round_trip_pct)


def sell_violations(risk: RiskSettings, strategy: StrategySettings, age: timedelta | None,
                    orders_last_hour: int) -> list[str]:
    out = []
    if orders_last_hour >= risk.max_orders_per_hour:
        out.append(f"already {orders_last_hour} orders in the last hour (max {risk.max_orders_per_hour})")
    if age is not None and age < strategy.min_hold:
        out.append(f"position is {_fmt(age)} old; min_hold is {_fmt(strategy.min_hold)} "
                   "(only the stop-loss can sell earlier)")
    return out


def _fmt(t: timedelta) -> str:
    m = int(t.total_seconds() // 60)
    return f"{m // 1440}d {m % 1440 // 60}h" if m >= 1440 else f"{m // 60}h {m % 60}m"


@dataclass(frozen=True, slots=True)
class RiskStatus:
    equity: Decimal
    peak: Decimal
    drawdown_pct: Decimal
    day_start: Decimal
    day_pct: Decimal
    kill_switch: bool
    kill_reason: str
    daily_limit_hit: bool
    orders_last_hour: int
    max_orders_per_hour: int


# --- exits enforced by the engine (DESIGN.md 5.6, 7.2) -----------------------

def update_trailing(p: Position, bid: Decimal) -> bool:
    """Raise a trailing stop as the price rises; it never moves down. True if moved."""
    if p.trail_pct is None or p.stop_loss is None:
        return False
    if p.high_water is None or bid > p.high_water:
        p.high_water = bid
        new_stop = bid * (1 - p.trail_pct / 100)
        if new_stop > p.stop_loss:
            p.stop_loss = new_stop
            return True
    return False


def exit_reason(p: Position, bid: Decimal) -> str | None:
    if p.stop_loss is not None and bid <= p.stop_loss:
        kind = "trailing stop" if p.trail_pct is not None else "stop-loss"
        return f"{kind} hit (bid {bid:.8g} <= {p.stop_loss:.8g})"
    if p.take_profit is not None and bid >= p.take_profit:
        return f"take-profit hit (bid {bid:.8g} >= {p.take_profit:.8g})"
    return None


def apply_levels(p: Position, exit_method: ExitMethod, entry: Decimal, stop: Decimal | None,
                 take_profit: Decimal | None) -> None:
    """Set a position's exit levels after a buy (new levels replace old ones)."""
    p.stop_loss, p.take_profit = stop, (None if exit_method == ExitMethod.AI_DECIDES else take_profit)
    if exit_method == ExitMethod.TRAILING and stop is not None:
        p.trail_pct = _pct(entry - stop, entry)
        p.high_water = entry
    else:
        p.trail_pct = p.high_water = None
