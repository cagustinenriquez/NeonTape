"""Claude decision maker (DESIGN.md 5.3, 9.3): one Messages API call per review.

- The official `anthropic` SDK (AsyncAnthropic); credentials come from
  `ant auth login` or ANTHROPIC_API_KEY, never from the plan (AGENTS.md rule 8).
- Structured output (`output_config.format`) for the decision JSON. The
  stop_reason is checked before the content is read; a refusal, a cut-off or
  an API error counts as hold (DESIGN.md 5.7).
- The instructions and the plan's rules are a stable system prompt, cached;
  only the snapshot changes between reviews.
"""
import json
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal, cast

import anthropic

from neontape.domain.decision import (
    ActionType, AIUsage, DecisionResult, InvalidDecision, ModelPrice, Snapshot, parse_decision,
)
from neontape.domain.plan import ExitMethod, GoalSettings, RiskSettings, StrategySettings

MAX_TOKENS = 16000
TIMEOUT_SECONDS = 180

_NUM = {"anyOf": [{"type": "number"}, {"type": "null"}]}
_STR = {"anyOf": [{"type": "string"}, {"type": "null"}]}
_ACTION_FIELDS: dict[str, Any] = {
    "type": {"type": "string", "enum": [t.value for t in ActionType]},
    "symbol": _STR,
    "order_type": {"anyOf": [{"type": "string", "enum": ["market", "limit"]}, {"type": "null"}]},
    "quote_amount_usd": _NUM,
    "sell_pct": _NUM,
    "limit_price": _NUM,
    "stop_loss": _NUM,
    "take_profit": _NUM,
    "expected_move_pct": _NUM,
    "confidence": _NUM,
    "order_id": _STR,
    "reason": {"type": "string"},
}
SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "actions": {"type": "array", "items": {
            "type": "object", "properties": _ACTION_FIELDS,
            "required": list(_ACTION_FIELDS), "additionalProperties": False}},
        "journal": {"type": "string"},
    },
    "required": ["actions", "journal"],
    "additionalProperties": False,
}

INSTRUCTIONS = """\
You manage a simulated crypto trading account. The money is virtual, but prices, spreads and fees are real: \
they come live from Binance spot, and every fill pays the exchange fee. Your result is judged after trading fees \
and after the cost of these reviews, against the goal below.

How it works
- You are asked for a review when something happens (a candle closes, a price moves sharply, a position was sold \
by its stop-loss or take-profit, a position reaches its maximum holding time) or after a quiet period. The \
triggers are listed at the top of each snapshot.
- You answer once per review with a list of actions. Each action goes through a risk check written in code; \
actions that break a rule are rejected and you will see the rejection in the next review's history. You cannot \
change the rules.
- Spot only, long only: you can buy coins with cash and sell coins you hold. No shorting, no leverage.
- Stop-loss and take-profit levels are executed by the engine on every price update, without waiting for you.

Deciding
- Doing nothing is a valid and often the best answer. Every round trip (buy, then sell) costs about the \
round_trip_pct shown for the coin (fees on both sides plus spread). Buy only when you expect a move clearly \
larger than that, within the holding period of the trading style.
- Use the indicators and candles in the snapshot; they are computed in code. Prefer liquid coins with tight \
spreads. Size positions with the limits in mind; you don't have to use them fully.
- Your past decisions and their outcomes are included; learn from rejected or losing trades.

Actions (fields that don't apply to an action are null)
- buy: symbol, quote_amount_usd (cash to spend), order_type "market" or "limit" (with limit_price), stop_loss \
and take_profit as absolute prices, expected_move_pct, confidence (0 to 1), reason. stop_loss must be below the \
entry price, take_profit above it, and the take-profit distance must clear the profit hurdle.
- sell: symbol, sell_pct (share of the position, 1 to 100), order_type, limit_price if limit, reason.
- set_levels: symbol, new stop_loss and/or take_profit for a position you hold, reason.
- cancel: order_id of one of your own open orders, reason.
- keep: symbol of a position listed under "max_hold reached", with the reason to keep it. Every such position must \
get either a sell or a keep; otherwise it is sold.
- hold: reason only. Use it when you do nothing.

Journal: a short note to yourself for the next review (what you are watching, your plan). At most 1000 characters.

Data notes: times are UTC; prices and amounts are in the quote asset (USDT, treated as USD). Candle rows are \
time,open,high,low,close,volume. Percentages are in percent (2 means 2 %).
"""


def _n(d: Decimal | None, places: int = 8) -> str:
    if d is None:
        return "n/a"
    q = round(d, places).normalize()
    return f"{q:f}"


def _t(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _span(td: Any) -> str:
    m = int(td.total_seconds() // 60)
    return f"{m // 1440}d" if m >= 1440 and m % 1440 == 0 else f"{m // 60}h" if m % 60 == 0 else f"{m}m"


def plan_rules(strategy: StrategySettings, goal: GoalSettings, risk: RiskSettings, fee_rate: Decimal,
               review_interval: str) -> str:
    """The plan part of the system prompt. Stable for a run, so it is cached."""
    lo, hi = strategy.take_profit_guidance
    exits = {
        ExitMethod.FIXED: "fixed: positions are sold at their stop-loss or take-profit.",
        ExitMethod.TRAILING: "trailing: the stop-loss follows the price upward at its entry distance and never "
                             "moves down; the take-profit still applies.",
        ExitMethod.AI_DECIDES: "ai_decides: there is no take-profit exit; you decide when to sell. The stop-loss "
                               "is still enforced.",
    }
    goals = {
        "beat_cash": "end with more money than at the start",
        "beat_hold": "do better than buying the coin list in equal parts at the start and holding it",
        "target": f"reach +{goal.target_pct} % (the run then sells everything and ends)",
    }
    return f"""\
The plan
- Goal: {goals[goal.benchmark.value]}.
- Trading style: {strategy.style.value}. You are reviewed on {review_interval} candles. Positions are meant to be \
held between {_span(strategy.min_hold)} and {_span(strategy.max_hold)}; take-profit guidance is \
+{lo} % to {f'+{hi} %' if hi is not None else 'open-ended'}.
- Exit method: {exits[strategy.exit]}

Risk rules (enforced in code)
- One order at most {risk.max_trade_pct} % of equity; one coin at most {risk.max_position_pct} % of equity.
- Keep at least {risk.min_cash_reserve_pct} % of equity in cash.
- Every buy needs a stop-loss at most {risk.max_stop_loss_pct} % below the entry price and a take-profit at least \
{risk.min_profit_to_cost_ratio} x the coin's round_trip_pct above it.
- Selling a position younger than {_span(strategy.min_hold)} is rejected (the stop-loss can still sell it).
- At most {risk.max_orders_per_hour} new orders per hour (yours and the user's).
- If equity falls {risk.daily_loss_limit_pct} % in a UTC day, buying stops until the next day. If it falls \
{risk.max_drawdown_pct} % from its peak, the kill switch stops buying until the user resumes.
- Fee: {fee_rate * 100} % per side, paid on every fill.
"""


def render_snapshot(s: Snapshot) -> str:
    q = s.quote_asset
    out = [f"Time: {_t(s.time_ms)} UTC", "Triggers: " + "; ".join(s.triggers), ""]
    result = (s.equity / s.start_equity - 1) * 100 if s.start_equity else Decimal(0)
    out += [
        "Account",
        f"- equity {_n(s.equity, 2)} {q} ({result:+.2f} % this session), cash {_n(s.cash, 2)}, "
        f"available to spend {_n(s.cash_available, 2)}, peak equity {_n(s.peak_equity, 2)}",
        f"- orders left this hour: {s.orders_left_this_hour}"
        + ("; DAILY LOSS LIMIT HIT: buys are rejected until tomorrow" if s.daily_limit_hit else "")
        + ("; KILL SWITCH ACTIVE: buys are rejected" if s.kill_switch else ""),
        "",
    ]
    if s.positions:
        out.append("Positions")
        for p in s.positions:
            levels = f"stop {_n(p.stop_loss)}{' (trailing)' if p.trailing else ''}, take-profit {_n(p.take_profit)}"
            can_sell = "yes" if s.time_ms >= p.min_hold_until_ms else f"after {_t(p.min_hold_until_ms)}"
            out.append(f"- {p.symbol}: {_n(p.quantity)} @ avg {_n(p.avg_entry)}, bid {_n(p.bid)}, value "
                       f"{_n(p.value, 2)} ({p.unrealized_pct:+.2f} %), opened {_t(p.opened_ms)}, {levels}, "
                       f"may sell: {can_sell}, max_hold {_t(p.hold_until_ms) if p.hold_until_ms else 'n/a'}")
    else:
        out.append("Positions: none")
    if s.overdue:
        out.append("max_hold reached (sell or keep each): " + ", ".join(s.overdue))
    if s.orders:
        out.append("Open orders")
        for o in s.orders:
            out.append(f"- {o.id}: {o.side} {_n(o.quantity)} {o.symbol} limit {_n(o.limit_price)}, placed "
                       f"{_t(o.created_ms)} by {'you' if o.by_ai else 'the user'}")
    out.append("")
    out.append(f"Coins (tradable = you may buy it; review candle {s.review_interval})")
    for c in s.coins:
        out.append(
            f"## {c.symbol}{'' if c.tradable else ' (not tradable: sell only)'}: price {_n(c.price)}, bid {_n(c.bid)}, "
            f"ask {_n(c.ask)}, spread {c.spread_bps:.2f} bps, round_trip_pct {c.round_trip_pct:.3f}, "
            f"min order {_n(c.min_notional)} {q}")
        out.append(f"change 1h {_n(c.change_1h_pct, 2)} %, 4h {_n(c.change_4h_pct, 2)} %, 24h "
                   f"{_n(c.change_24h_pct, 2)} %, hourly volatility {_n(c.volatility_1h_pct, 3)} %, "
                   f"SMA20 {_n(c.sma20)}, SMA50 {_n(c.sma50)}, RSI14 {_n(c.rsi14, 1)}, "
                   f"volume vs 20-candle average {_n(c.volume_ratio, 2)}x")
        out += [f"{_t(k.open_time_ms)},{_n(k.open)},{_n(k.high)},{_n(k.low)},{_n(k.close)},{_n(k.volume, 2)}"
                for k in c.candles]
    out.append("")
    if s.past:
        out.append("Your recent reviews (oldest first)")
        for d in s.past:
            out.append(f"- {_t(d.time_ms)} [{d.trigger}]")
            out += [f"    {line}" for line in d.summary.splitlines()]
    out.append(f"Your journal from last time: {s.journal or '(empty)'}")
    return "\n".join(out)


class ClaudeDecisionMaker:
    def __init__(self, model: str, effort: str, price: ModelPrice):
        self._model = model
        self._effort = cast(Literal["low", "medium", "high", "xhigh", "max"], effort)
        self._price = price
        self._client = anthropic.AsyncAnthropic(timeout=TIMEOUT_SECONDS, max_retries=2)

    @property
    def name(self) -> str:
        return "claude"

    async def check(self) -> str:
        """Before the run: confirm the credentials and the model name with a free
        Models API call (no tokens). Returns the model's display name."""
        m = await self._client.models.retrieve(self._model)
        return m.display_name

    async def decide(self, snapshot: Snapshot) -> DecisionResult:
        rules = plan_rules(snapshot.strategy, snapshot.goal, snapshot.risk, snapshot.fee_rate,
                           snapshot.review_interval)
        started = time.monotonic()
        try:
            resp = await self._client.messages.create(
                model=self._model,
                max_tokens=MAX_TOKENS,
                system=[{"type": "text", "text": INSTRUCTIONS},
                        {"type": "text", "text": rules, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": render_snapshot(snapshot)}],
                output_config={"effort": self._effort, "format": {"type": "json_schema", "schema": SCHEMA}},
            )
        except Exception as e:      # the port must not raise: a failed call is a hold (DESIGN.md 5.7)
            return DecisionResult(None, self._model, error=f"{type(e).__name__}: {e}",
                                  latency_ms=int((time.monotonic() - started) * 1000))
        latency = int((time.monotonic() - started) * 1000)
        u = resp.usage
        usage = AIUsage(u.input_tokens, u.output_tokens, u.cache_read_input_tokens or 0,
                        u.cache_creation_input_tokens or 0)
        cost = self._price.cost(usage)
        text = "".join(b.text for b in resp.content if b.type == "text")

        def failed(error: str) -> DecisionResult:
            return DecisionResult(None, resp.model, raw=text, error=error, usage=usage, cost_usd=cost,
                                  latency_ms=latency)

        if resp.stop_reason == "refusal":
            d = resp.stop_details
            return failed(f"refused ({d.category if d else 'no details'})")
        if resp.stop_reason != "end_turn":
            return failed(f"unexpected stop_reason {resp.stop_reason}")
        try:
            decision, problems = parse_decision(json.loads(text, parse_float=Decimal))
        except (json.JSONDecodeError, InvalidDecision) as e:
            return failed(f"invalid answer: {e}")
        return DecisionResult(decision, resp.model, raw=text, error="; ".join(problems), usage=usage,
                              cost_usd=cost, latency_ms=latency)
