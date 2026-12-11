"""What the decision maker sees and answers (DESIGN.md 5.2, 5.3, 8). Pure, no I/O.

The answer is untrusted (AGENTS.md rule 6): `parse_decision` checks its shape
and types; whether an action is allowed is decided later by the decision cycle
and the risk check.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from neontape.domain.market import Candle
from neontape.domain.plan import AIPreferences, GoalSettings, RiskSettings, StrategySettings

MAX_ACTIONS = 10


class ActionType(StrEnum):
    BUY = "buy"
    SELL = "sell"
    CANCEL = "cancel"
    SET_LEVELS = "set_levels"     # move a position's stop-loss / take-profit
    KEEP = "keep"                 # keep a position past max_hold (DESIGN.md 7.2)
    HOLD = "hold"


@dataclass(frozen=True, slots=True)
class Action:
    type: ActionType
    reason: str
    symbol: str | None = None
    order_type: str | None = None             # "market" | "limit"
    quote_amount: Decimal | None = None       # buy: USD to spend
    sell_pct: Decimal | None = None           # sell: share of the position, 0-100
    limit_price: Decimal | None = None
    stop_loss: Decimal | None = None          # absolute prices
    take_profit: Decimal | None = None
    expected_move_pct: Decimal | None = None
    confidence: Decimal | None = None         # 0-1
    order_id: str | None = None               # cancel


@dataclass(frozen=True, slots=True)
class Decision:
    actions: tuple[Action, ...]
    journal: str
    dropped: int = 0              # actions left out because they were malformed or beyond MAX_ACTIONS


@dataclass(frozen=True, slots=True)
class AIUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """USD per million tokens."""
    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal

    def cost(self, u: AIUsage) -> Decimal:
        return (u.input_tokens * self.input + u.output_tokens * self.output
                + u.cache_read_tokens * self.cache_read + u.cache_write_tokens * self.cache_write) / 1_000_000


@dataclass(frozen=True, slots=True)
class DecisionResult:
    """One call to the decision maker. `decision` is None when it failed or
    refused; the cycle then counts as hold (DESIGN.md 5.7)."""
    decision: Decision | None
    model: str
    raw: str = ""                 # the response text as received
    error: str = ""
    usage: AIUsage = AIUsage()
    cost_usd: Decimal = Decimal(0)
    latency_ms: int = 0


# --- the snapshot ---------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class CoinView:
    symbol: str
    price: Decimal
    bid: Decimal
    ask: Decimal
    spread_bps: Decimal
    round_trip_pct: Decimal
    min_notional: Decimal
    change_1h_pct: Decimal | None
    change_4h_pct: Decimal | None
    change_24h_pct: Decimal | None
    volatility_1h_pct: Decimal | None      # std of hourly returns over 24h
    sma20: Decimal | None                  # on the review candle
    sma50: Decimal | None
    rsi14: Decimal | None
    volume_ratio: Decimal | None
    candles: tuple[Candle, ...]            # recent review candles, oldest first
    tradable: bool                         # in the universe: may be bought


@dataclass(frozen=True, slots=True)
class PositionView:
    symbol: str
    quantity: Decimal
    avg_entry: Decimal
    bid: Decimal | None
    value: Decimal
    unrealized_pct: Decimal
    opened_ms: int
    stop_loss: Decimal | None
    take_profit: Decimal | None
    trailing: bool
    hold_until_ms: int | None
    min_hold_until_ms: int                 # selling earlier is rejected


@dataclass(frozen=True, slots=True)
class OrderView:
    id: str
    symbol: str
    side: str
    quantity: Decimal
    limit_price: Decimal | None
    created_ms: int
    by_ai: bool                            # the AI may only cancel its own orders


@dataclass(frozen=True, slots=True)
class PastDecision:
    time_ms: int
    trigger: str
    summary: str                           # actions and what happened to them


@dataclass(frozen=True, slots=True)
class Snapshot:
    time_ms: int
    triggers: tuple[str, ...]
    review_interval: str
    strategy: StrategySettings
    goal: GoalSettings
    risk: RiskSettings
    fee_rate: Decimal
    equity: Decimal
    cash: Decimal
    cash_available: Decimal
    start_equity: Decimal                  # of this session
    peak_equity: Decimal
    kill_switch: bool
    daily_limit_hit: bool
    orders_left_this_hour: int
    positions: tuple[PositionView, ...]
    orders: tuple[OrderView, ...]
    coins: tuple[CoinView, ...]
    overdue: tuple[str, ...]               # positions past max_hold: sell or keep each
    past: tuple[PastDecision, ...]
    journal: str
    quote_asset: str = "USDT"
    preferences: AIPreferences = AIPreferences()     # the user's wishes from the Controls panel (D31)
    peer_answers: tuple[Decision, ...] = ()          # council round 2: the other members' answers (D34)


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    """One review as stored in the decision log (DESIGN.md 8, AGENTS.md rule 9)."""
    time_ms: int
    trigger: str
    maker: str                    # e.g. "claude", "rule_based"
    model: str
    snapshot_summary: str
    response: str                 # raw answer text, or "" when the call failed
    outcome: str                  # what happened to each action (risk check, fills)
    error: str
    usage: AIUsage
    cost_usd: Decimal
    latency_ms: int


@dataclass(frozen=True, slots=True)
class AIStatus:
    maker: str                    # "claude", "rule_based" or "none"
    reviews: int                  # this session
    reviewing: bool
    cost_session: Decimal
    cost_today: Decimal
    budget_per_day: Decimal
    last: DecisionRecord | None


# --- parsing the answer ---------------------------------------------------------

class InvalidDecision(ValueError):
    pass


def _dec(v: Any, what: str) -> Decimal | None:
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float, str, Decimal)):
        raise InvalidDecision(f"{what} must be a number")
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        raise InvalidDecision(f"{what} must be a number, not {v!r}") from None
    if not d.is_finite():
        raise InvalidDecision(f"{what} must be finite")
    return d


def _str(v: Any, what: str) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str):
        raise InvalidDecision(f"{what} must be text")
    return v.strip()


def parse_action(raw: Any) -> Action:
    if not isinstance(raw, dict):
        raise InvalidDecision("an action must be an object")
    try:
        kind = ActionType(str(raw.get("type")))
    except ValueError:
        raise InvalidDecision(f"unknown action type {raw.get('type')!r}") from None
    symbol = _str(raw.get("symbol"), "symbol")
    return Action(
        type=kind, reason=(_str(raw.get("reason"), "reason") or "")[:1000],
        symbol=symbol.upper() if symbol else None,
        order_type=_str(raw.get("order_type"), "order_type"),
        quote_amount=_dec(raw.get("quote_amount_usd"), "quote_amount_usd"),
        sell_pct=_dec(raw.get("sell_pct"), "sell_pct"),
        limit_price=_dec(raw.get("limit_price"), "limit_price"),
        stop_loss=_dec(raw.get("stop_loss"), "stop_loss"),
        take_profit=_dec(raw.get("take_profit"), "take_profit"),
        expected_move_pct=_dec(raw.get("expected_move_pct"), "expected_move_pct"),
        confidence=_dec(raw.get("confidence"), "confidence"),
        order_id=_str(raw.get("order_id"), "order_id"),
    )


def parse_decision(data: Any) -> tuple[Decision, list[str]]:
    """The decision plus a list of problems with individual actions, which are
    dropped. Raises InvalidDecision if the whole answer is unusable."""
    if not isinstance(data, dict) or not isinstance(data.get("actions"), list):
        raise InvalidDecision("the answer must be an object with an 'actions' list")
    actions, problems = [], []
    for i, raw in enumerate(data["actions"][:MAX_ACTIONS]):
        try:
            actions.append(parse_action(raw))
        except InvalidDecision as e:
            problems.append(f"action {i + 1}: {e}")
    if len(data["actions"]) > MAX_ACTIONS:
        problems.append(f"only the first {MAX_ACTIONS} actions are used")
    journal = data.get("journal")
    dropped = len(data["actions"]) - len(actions)
    return Decision(tuple(actions), journal if isinstance(journal, str) else "", dropped), problems
