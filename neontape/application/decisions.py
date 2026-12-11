"""DecisionCycle: the slow loop (DESIGN.md 4, 5).

Triggers decide *when* to ask (5.1); the decision maker decides *what* (5.3);
every action it proposes goes through validation and the risk check before it
reaches the paper broker (auto approval). Every review is logged with its
trigger, response, outcome, tokens and cost (AGENTS.md rule 9).
"""
import json
import logging
from collections import deque
from collections.abc import Callable, Collection, Sequence
from datetime import datetime, timezone
from decimal import Decimal

from neontape.application.snapshot import SnapshotBuilder
from neontape.application.trading import TradingService
from neontape.domain.decision import (
    Action, ActionType, AIUsage, DecisionRecord, DecisionResult, PastDecision, Snapshot,
)
from neontape.domain.indicators import pct_change
from neontape.domain.market import Candle, MarketEvent, Trade, interval_ms
from neontape.domain.plan import Plan
from neontape.domain.report import AIReport
from neontape.domain.risk import Level
from neontape.domain.trading import OrderRejected, Origin
from neontape.ports.outbound import Clock, DecisionMaker, Repository

log = logging.getLogger(__name__)

TICK_SECONDS = 1
MEMORY_DECISIONS = 5        # past decisions shown to the AI
HISTORY_REVIEWS = 20        # recent reviews kept in memory for dashboards (D29)
JOURNAL_MAX_CHARS = 2000


def _utc_day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


class DecisionCycle:
    def __init__(self, plan: Plan, trading: TradingService, maker: DecisionMaker, snapshots: SnapshotBuilder,
                 repo: Repository, clock: Clock, tradable: Sequence[str], start_equity: Callable[[], Decimal]):
        self._plan = plan
        self._trading = trading
        self._maker = maker
        self._snapshots = snapshots
        self._repo = repo
        self._clock = clock
        self._start_equity = start_equity
        self.tradable: tuple[str, ...] = tuple(tradable)
        self._pending: dict[str, str] = {}          # trigger key -> description (one per key)
        self._ref_price: dict[str, Decimal] = {}    # price at the last review (price-move trigger)
        self._tf_ms = interval_ms(plan.triggers.candle_close)
        self._last_boundary = 0
        self._last_review_ms = 0
        self.reviewing = False
        self.session_cost = Decimal(0)
        self.reviews = 0
        self._model = ""
        self._failed = self._executed = self._rejected = self._holds = 0
        self._usage = AIUsage()
        self.last: DecisionRecord | None = None
        self.history: deque[DecisionRecord] = deque(maxlen=HISTORY_REVIEWS)     # for dashboards (D29)
        self._budget_note_day = ""
        self._day = repo.get_state("ai_day") or ""
        self._cost_today = Decimal(repo.get_state("ai_cost_day") or "0")
        trading.on_exit.append(self._on_exit)
        self.request("start", "start of the run")

    # --- triggers (DESIGN.md 5.1) ----------------------------------------------
    def request(self, key: str, text: str) -> None:
        self._pending.setdefault(key, text)

    def set_tradable(self, symbols: Collection[str]) -> None:
        self.tradable = tuple(symbols)

    def set_plan(self, plan: Plan) -> None:
        """The user changed settings in the Controls panel (D31): used from the next trigger on."""
        self._plan = plan
        self._tf_ms = interval_ms(plan.triggers.candle_close)
        self._snapshots.set_plan(plan)

    def on_market_event(self, event: MarketEvent) -> None:
        if isinstance(event, Candle) and event.closed:
            boundary = event.close_time_ms + 1
            if boundary % self._tf_ms == 0 and boundary > self._last_boundary:
                self._last_boundary = boundary
                self.request("candle", f"a {self._plan.triggers.candle_close} candle closed")
        elif isinstance(event, Trade):
            # Only held coins: the rest are seen at every candle close, and a volatile coin
            # nobody holds would otherwise trigger review after review (D28).
            if event.symbol not in self._trading.account.positions:
                return
            ref = self._ref_price.get(event.symbol)
            if ref is None:
                self._ref_price[event.symbol] = event.price
                return
            move = pct_change(ref, event.price)
            if abs(move) >= self._plan.triggers.price_move_pct:
                self.request(f"move:{event.symbol}", f"{event.symbol} moved {move:+.2f} % since the last review")

    def _on_exit(self, symbol: str, reason: str) -> None:
        if not reason.startswith("max_hold"):
            self.request(f"exit:{symbol}", f"{symbol} was sold by the engine: {reason}")

    def set_maker(self, maker: DecisionMaker) -> None:
        """The user switched who decides (D35); a review under way finishes with the old one."""
        self._maker = maker

    @property
    def maker_name(self) -> str:
        return self._maker.name

    def cost_today(self) -> Decimal:
        return self._cost_today if self._day == _utc_day(self._clock.now_ms()) else Decimal(0)

    def budget_left(self) -> Decimal:
        return max(Decimal(0), self._plan.ai_budget.max_cost_per_day_usd - self.cost_today())

    # --- the loop -------------------------------------------------------------
    async def run(self) -> None:
        heartbeat_ms = self._plan.triggers.heartbeat_minutes * 60_000
        gap_ms = self._plan.ai_budget.min_seconds_between_reviews * 1000
        while True:
            await self._clock.sleep(TICK_SECONDS)
            now = self._clock.now_ms()
            overdue = self._trading.overdue()
            if overdue:
                self.request("max_hold", "max_hold reached: " + ", ".join(overdue))
            if self._last_review_ms and now - self._last_review_ms >= heartbeat_ms:
                self.request("heartbeat", f"no review for {self._plan.triggers.heartbeat_minutes} minutes")
            if self._pending and now - self._last_review_ms >= gap_ms:
                try:
                    await self.review()
                except Exception:
                    log.exception("AI review failed; trying again at the next trigger")

    async def review(self) -> DecisionRecord | None:
        triggers = list(self._pending.values())
        self._pending.clear()
        overdue = self._trading.overdue()
        now = self._clock.now_ms()
        self._last_review_ms = now
        if self.budget_left() <= 0:
            day = _utc_day(now)
            if self._budget_note_day != day:
                self._budget_note_day = day
                log.warning("AI budget for today (%s USD) is used up: no reviews until tomorrow (UTC); "
                            "stop-loss and take-profit still apply", self._plan.ai_budget.max_cost_per_day_usd)
            for s in overdue:
                await self._trading.exit_position(s, "max_hold reached (AI budget used up)")
            return None

        self.reviewing = True
        try:
            past = [PastDecision(r.time_ms, r.trigger, r.outcome) for r in self._repo.recent_decisions(MEMORY_DECISIONS)]
            journal = self._repo.get_state("ai_journal") or ""
            snap = await self._snapshots.build(triggers, self.tradable, overdue, past, journal, self._start_equity())
            self._ref_price = {c.symbol: c.price for c in snap.coins}
            maker = self._maker
            log.info("AI review (%s): asking %s", "; ".join(triggers), maker.name)
            result = await maker.decide(snap)
            self._add_cost(result.cost_usd)
            outcomes, handled = await self._act(result, snap)
            for s in overdue:
                if s not in handled and s in self._trading.account.positions:
                    why = "AI did not keep it" if result.decision is not None else "AI unavailable"
                    await self._trading.exit_position(s, f"max_hold reached ({why})")
                    outcomes.append(f"{s}: sold at max_hold ({why})")
            record = DecisionRecord(
                time_ms=now, trigger="; ".join(triggers), maker=maker.name, model=result.model,
                snapshot_summary=_summary(snap), response=result.raw, outcome="\n".join(outcomes) or "no actions",
                error=result.error, usage=result.usage, cost_usd=result.cost_usd, latency_ms=result.latency_ms)
            self._repo.save_decision(record)
            self.last, self.reviews, self._model = record, self.reviews + 1, result.model
            self.history.append(record)
            self._failed += result.decision is None
            u0 = self._usage
            self._usage = AIUsage(u0.input_tokens + result.usage.input_tokens,
                                  u0.output_tokens + result.usage.output_tokens,
                                  u0.cache_read_tokens + result.usage.cache_read_tokens,
                                  u0.cache_write_tokens + result.usage.cache_write_tokens)
            u = result.usage
            log.info("AI decision in %.1f s, cost %.4f USD (in %d, out %d, cache read %d, write %d tokens)%s",
                     result.latency_ms / 1000, result.cost_usd, u.input_tokens, u.output_tokens,
                     u.cache_read_tokens, u.cache_write_tokens, f" | ERROR {result.error}" if result.error else "")
            for line in record.outcome.splitlines():
                log.info("  AI %s", line)
            return record
        finally:
            self.reviewing = False

    def _add_cost(self, cost: Decimal) -> None:
        day = _utc_day(self._clock.now_ms())
        if day != self._day:
            self._day, self._cost_today = day, Decimal(0)
        self._cost_today += cost
        self.session_cost += cost
        self._repo.set_state({"ai_day": day, "ai_cost_day": str(self._cost_today)})

    # --- acting on the decision (validation, then the risk check) --------------
    async def _act(self, result: DecisionResult, snap: Snapshot) -> tuple[list[str], set[str]]:
        if result.decision is None:
            return [f"no decision, counted as hold: {result.error or 'no answer'}"], set()
        d = result.decision
        if d.journal:
            self._repo.set_state({"ai_journal": d.journal[:JOURNAL_MAX_CHARS]})
        outcomes: list[str] = []
        handled: set[str] = set()
        self._rejected += d.dropped
        if d.dropped:
            outcomes.append(f"{d.dropped} malformed action(s) ignored: {result.error}")
        for a in d.actions:
            try:
                outcomes.append(await self._execute(a, snap, handled))
                if a.type == ActionType.HOLD:
                    self._holds += 1
                else:
                    self._executed += 1
            except OrderRejected as e:
                self._rejected += 1
                outcomes.append(f"{_describe(a)}: REJECTED: {e}  (reason given: {a.reason})")
        return outcomes, handled

    def report(self) -> AIReport:
        """This session's reviews, actions, tokens and cost, for the session report."""
        return AIReport(self._maker.name, self._model or "-", self.reviews, self._failed, self._executed,
                        self._rejected, self._holds, self._usage, self.session_cost)

    def _symbol(self, raw: str | None) -> str:
        if not raw:
            raise OrderRejected("no symbol given")
        q = self._trading.account.quote_asset
        return raw if raw.endswith(q) and raw != q else raw + q

    async def _execute(self, a: Action, snap: Snapshot, handled: set[str]) -> str:
        t, what = self._trading, _describe(a)
        if a.type == ActionType.HOLD:
            return f"hold: {a.reason}"
        if a.type == ActionType.CANCEL:
            order = next((o for o in t.open_orders() if o.id == a.order_id), None)
            if order is None or order.origin != Origin.AI:
                raise OrderRejected(f"no open AI order {a.order_id} (the AI may only cancel its own orders)")
            await t.cancel(order.id)
            return f"{what}: cancelled  ({a.reason})"

        symbol = self._symbol(a.symbol)
        if a.type == ActionType.BUY:
            if symbol not in self.tradable:
                raise OrderRejected(f"{symbol} is not in the coin list the AI may buy")
            if symbol in self._plan.preferences.avoid:
                raise OrderRejected(f"the user asked the AI not to buy {symbol}")
            if a.quote_amount is None or a.quote_amount <= 0:
                raise OrderRejected("quote_amount_usd must be greater than 0")
            limit = self._limit(a)
            order = await t.buy(symbol, quote_amount=a.quote_amount, limit_price=limit,
                                stop_loss=_level(a.stop_loss), take_profit=_level(a.take_profit),
                                origin=Origin.AI, reason=a.reason)
            return f"{what}: order {order.id} {order.status.value}  ({a.reason})"
        if a.type == ActionType.SELL:
            if symbol not in t.account.positions:
                raise OrderRejected(f"no position in {symbol}")
            if a.sell_pct is None or not 0 < a.sell_pct <= 100:
                raise OrderRejected("sell_pct must be greater than 0 and at most 100")
            order = await t.sell(symbol, fraction=a.sell_pct / 100, limit_price=self._limit(a),
                                 origin=Origin.SYSTEM if symbol in snap.overdue else Origin.AI, reason=a.reason)
            handled.add(symbol)
            return f"{what}: order {order.id} {order.status.value}  ({a.reason})"
        if a.type == ActionType.SET_LEVELS:
            if a.stop_loss is None and a.take_profit is None:
                raise OrderRejected("give a stop_loss or a take_profit")
            t.set_levels(symbol, _level(a.stop_loss), _level(a.take_profit), origin=Origin.AI)
            return f"{what}: done  ({a.reason})"
        if a.type == ActionType.KEEP:
            if symbol not in snap.overdue:
                raise OrderRejected(f"{symbol} has not reached max_hold; keep is only for those positions")
            until = t.extend_hold(symbol, self._plan.strategy.max_hold / 2)
            handled.add(symbol)
            return f"{what}: kept until {_utc(until)}  ({a.reason})"
        raise OrderRejected(f"unsupported action {a.type.value}")

    @staticmethod
    def _limit(a: Action) -> Decimal | None:
        if a.order_type in (None, "market"):
            return None
        if a.order_type != "limit":
            raise OrderRejected(f"order_type must be market or limit, not {a.order_type!r}")
        if a.limit_price is None or a.limit_price <= 0:
            raise OrderRejected("a limit order needs a limit_price greater than 0")
        return a.limit_price


def _level(price: Decimal | None) -> Level | None:
    return Level(price, False) if price is not None else None


def _utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _describe(a: Action) -> str:
    parts = [a.type.value, a.symbol or a.order_id or ""]
    if a.quote_amount is not None:
        parts.append(f"{a.quote_amount} USD")
    if a.sell_pct is not None:
        parts.append(f"{a.sell_pct} %")
    if a.limit_price is not None:
        parts.append(f"@ {a.limit_price}")
    if a.stop_loss is not None:
        parts.append(f"sl {a.stop_loss}")
    if a.take_profit is not None:
        parts.append(f"tp {a.take_profit}")
    return " ".join(p for p in parts if p)


def _summary(s: Snapshot) -> str:
    return json.dumps({
        "equity": f"{s.equity:.2f}", "cash": f"{s.cash:.2f}",
        "positions": {p.symbol: f"{p.unrealized_pct:+.2f}%" for p in s.positions},
        "orders": len(s.orders), "coins": len(s.coins), "overdue": list(s.overdue),
    }, sort_keys=True)
