"""Settings the user can change during a run from the Controls panel (DESIGN.md 12.3, D31). Pure, no I/O.

The bounds here must match the ones config.py applies to plan.toml: a value the plan file
would refuse is refused here too, and the other way round.
"""
import dataclasses
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from neontape.domain.market import BINANCE_INTERVALS
from neontape.domain.plan import AIPreferences, Plan

MAX_NOTE_CHARS = 500
MAX_PREFERRED_COINS = 50


class ControlsRejected(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True, slots=True)
class Controls:
    # risk limits
    max_trade_pct: Decimal
    max_position_pct: Decimal
    min_cash_reserve_pct: Decimal
    max_stop_loss_pct: Decimal
    max_orders_per_hour: int
    daily_loss_limit_pct: Decimal
    max_drawdown_pct: Decimal
    # timing
    candle_close: str
    price_move_pct: Decimal
    heartbeat_minutes: int
    min_seconds_between_reviews: int
    min_hold: timedelta
    max_hold: timedelta
    # AI budget
    max_cost_per_day_usd: Decimal
    # AI behaviour
    preferences: AIPreferences


@dataclass(frozen=True, slots=True)
class ControlChange:
    time_ms: int
    changes: tuple[str, ...]            # e.g. "max_trade_pct 10 -> 25"


@dataclass(frozen=True, slots=True)
class ControlsView:
    current: Controls
    plan: Controls                      # the values the run started with (Reset to plan)
    changes: tuple[ControlChange, ...]  # oldest first
    ai_choice: str = ""                 # who decides now: a choice's key (D35)
    ai_choices: tuple["AIChoice", ...] = ()


@dataclass(frozen=True, slots=True)
class AIChoice:
    """Who may decide (D35): the council, or one of its models alone. Built at
    startup from what the credentials allow; only the user picks, never the AI."""
    key: str                            # "council" or a model ID
    label: str


def controls_of(plan: Plan) -> Controls:
    r, t, s, b = plan.risk, plan.triggers, plan.strategy, plan.ai_budget
    return Controls(
        max_trade_pct=r.max_trade_pct, max_position_pct=r.max_position_pct,
        min_cash_reserve_pct=r.min_cash_reserve_pct, max_stop_loss_pct=r.max_stop_loss_pct,
        max_orders_per_hour=r.max_orders_per_hour, daily_loss_limit_pct=r.daily_loss_limit_pct,
        max_drawdown_pct=r.max_drawdown_pct,
        candle_close=t.candle_close, price_move_pct=t.price_move_pct, heartbeat_minutes=t.heartbeat_minutes,
        min_seconds_between_reviews=b.min_seconds_between_reviews, min_hold=s.min_hold, max_hold=s.max_hold,
        max_cost_per_day_usd=b.max_cost_per_day_usd, preferences=plan.preferences)


def apply_controls(plan: Plan, c: Controls) -> Plan:
    rep = dataclasses.replace
    return rep(
        plan,
        risk=rep(plan.risk, max_trade_pct=c.max_trade_pct, max_position_pct=c.max_position_pct,
                 min_cash_reserve_pct=c.min_cash_reserve_pct, max_stop_loss_pct=c.max_stop_loss_pct,
                 max_orders_per_hour=c.max_orders_per_hour, daily_loss_limit_pct=c.daily_loss_limit_pct,
                 max_drawdown_pct=c.max_drawdown_pct),
        triggers=rep(plan.triggers, candle_close=c.candle_close, price_move_pct=c.price_move_pct,
                     heartbeat_minutes=c.heartbeat_minutes),
        strategy=rep(plan.strategy, min_hold=c.min_hold, max_hold=c.max_hold),
        ai_budget=rep(plan.ai_budget, max_cost_per_day_usd=c.max_cost_per_day_usd,
                      min_seconds_between_reviews=c.min_seconds_between_reviews),
        preferences=c.preferences,
    )


def control_problems(c: Controls, quote_asset: str) -> list[str]:
    """What is wrong with these values; [] if they can be applied."""
    out: list[str] = []

    def check(ok: bool, name: str, value: object, rule: str) -> None:
        if not ok:
            out.append(f"{name} = {value}: must be {rule}")

    for name in ("max_trade_pct", "max_position_pct", "daily_loss_limit_pct", "max_drawdown_pct"):
        v = getattr(c, name)
        check(0 < v <= 100, name, v, "greater than 0 and at most 100")
    check(0 <= c.min_cash_reserve_pct < 100, "min_cash_reserve_pct", c.min_cash_reserve_pct,
          "at least 0 and less than 100")
    check(0 < c.max_stop_loss_pct < 100, "max_stop_loss_pct", c.max_stop_loss_pct, "greater than 0 and less than 100")
    check(c.max_orders_per_hour > 0, "max_orders_per_hour", c.max_orders_per_hour, "greater than 0")
    check(c.candle_close in BINANCE_INTERVALS, "candle_close", c.candle_close, "one of " + ", ".join(BINANCE_INTERVALS))
    check(0 < c.price_move_pct <= 100, "price_move_pct", c.price_move_pct, "greater than 0 and at most 100")
    check(c.heartbeat_minutes > 0, "heartbeat_minutes", c.heartbeat_minutes, "greater than 0")
    check(c.min_seconds_between_reviews >= 0, "min_seconds_between_reviews", c.min_seconds_between_reviews,
          "0 or more")
    check(c.min_hold >= timedelta(0), "min_hold", c.min_hold, "0 or more")
    check(c.max_hold > timedelta(0), "max_hold", c.max_hold, "greater than 0")
    check(c.max_cost_per_day_usd >= 0, "max_cost_per_day_usd", c.max_cost_per_day_usd, "0 or more")
    if c.max_trade_pct > c.max_position_pct:
        out.append("max_trade_pct must not be larger than max_position_pct")
    if c.min_hold >= c.max_hold:
        out.append("min_hold must be shorter than max_hold")

    p = c.preferences
    if len(p.note) > MAX_NOTE_CHARS:
        out.append(f"the note is {len(p.note)} characters; at most {MAX_NOTE_CHARS}")
    for name, coins in (("focus", p.focus), ("avoid", p.avoid)):
        if len(coins) > MAX_PREFERRED_COINS:
            out.append(f"{name}: at most {MAX_PREFERRED_COINS} coins")
        for s in coins:
            if not s.isalnum() or not s.endswith(quote_asset) or s == quote_asset:
                out.append(f"{name}: {s!r} must be a coin traded against {quote_asset}, e.g. BTC{quote_asset}")
    both = sorted(set(p.focus) & set(p.avoid))
    if both:
        out.append("in both focus and avoid: " + ", ".join(both))
    return out


def _show(v: object) -> str:
    if isinstance(v, timedelta):
        minutes = int(v.total_seconds() // 60)
        d, rest = divmod(minutes, 1440)
        h, m = divmod(rest, 60)
        return " ".join(f"{n}{u}" for n, u in ((d, "d"), (h, "h"), (m, "m")) if n) or "0m"
    if isinstance(v, tuple):
        return ", ".join(str(x) for x in v) or "none"
    if isinstance(v, str) and v == "":
        return "none"
    return str(v)


def describe_changes(old: Controls, new: Controls) -> tuple[str, ...]:
    """One line per changed setting, e.g. "max_trade_pct 10 -> 25"."""
    out = []
    for f in dataclasses.fields(Controls):
        if f.name == "preferences":
            continue
        a, b = getattr(old, f.name), getattr(new, f.name)
        if a != b:
            out.append(f"{f.name} {_show(a)} -> {_show(b)}")
    for f in dataclasses.fields(AIPreferences):
        a, b = getattr(old.preferences, f.name), getattr(new.preferences, f.name)
        if a != b:
            out.append(f"AI {f.name} {_show(a)} -> {_show(b)}")
    return tuple(out)
