"""A simple rule-based decision maker (DESIGN.md 9.3). It costs nothing, so it
exercises the whole decision pipeline (triggers, snapshot, validation, risk
check, execution, decision log) without API calls. It is not meant to earn money.

Rule: buy one tradable coin per review in an uptrend (price > SMA20 > SMA50,
positive last hour, RSI below 70), with the style's maximum stop-loss and the
low end of its take-profit guidance. Positions past max_hold are sold.
"""
import json
from decimal import Decimal

from neontape.domain.decision import Action, ActionType, Decision, DecisionResult, Snapshot

STOP_SHARE = Decimal("0.8")      # use 80 % of the maximum stop distance
SIZE_SHARE = Decimal("0.9")      # use 90 % of the maximum order size


class RuleBasedDecisionMaker:
    @property
    def name(self) -> str:
        return "rule_based"

    async def decide(self, snapshot: Snapshot) -> DecisionResult:
        decision = Decision(tuple(self._actions(snapshot)), "")
        raw = json.dumps([{"type": a.type.value, "symbol": a.symbol, "reason": a.reason} for a in decision.actions])
        return DecisionResult(decision, "rule_based", raw=raw)

    def _actions(self, s: Snapshot) -> list[Action]:
        actions = [Action(ActionType.SELL, "max_hold reached", symbol=sym, sell_pct=Decimal(100))
                   for sym in s.overdue]
        if s.kill_switch or s.daily_limit_hit or s.orders_left_this_hour <= len(actions):
            return actions or [Action(ActionType.HOLD, "buying is blocked or no orders left this hour")]
        held = {p.symbol for p in s.positions}
        r = s.risk
        budget = min(s.equity * r.max_trade_pct / 100 * SIZE_SHARE,
                     s.cash_available - s.equity * r.min_cash_reserve_pct / 100)
        for c in sorted(s.coins, key=lambda c: c.change_24h_pct or Decimal(0), reverse=True):
            if not c.tradable or c.symbol in held or None in (c.sma20, c.sma50, c.rsi14, c.change_1h_pct):
                continue
            assert c.sma20 is not None and c.sma50 is not None and c.rsi14 is not None
            uptrend = c.price > c.sma20 > c.sma50 and (c.change_1h_pct or 0) > 0 and c.rsi14 < 70
            if not uptrend or budget < c.min_notional * 2:
                continue
            stop = c.ask * (1 - r.max_stop_loss_pct * STOP_SHARE / 100)
            tp = c.ask * (1 + s.strategy.take_profit_guidance[0] / 100)
            actions.append(Action(ActionType.BUY, f"uptrend: price > SMA20 > SMA50, RSI {c.rsi14:.0f}",
                                  symbol=c.symbol, order_type="market", quote_amount=budget.quantize(Decimal("0.01")),
                                  stop_loss=stop, take_profit=tp))
            break
        return actions or [Action(ActionType.HOLD, "no coin in an uptrend")]
