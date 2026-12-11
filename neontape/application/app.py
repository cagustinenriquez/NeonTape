"""Paper-trading session: the TradingApp port implementation (DESIGN.md 9.2, 12.1).

Owns the session lifecycle: start (record the starting equity and prices for
the baselines), watch (equity snapshots, risk state, max_hold, the `target`
goal), stop and finish (cancel open orders, optionally sell everything, build
and save the report).
"""
import asyncio
import logging
from collections import deque
from collections.abc import Collection
from datetime import datetime, timezone
from decimal import Decimal

from neontape.application.decisions import DecisionCycle
from neontape.application.market_state import MarketState
from neontape.application.report import SessionTracker, format_report
from neontape.application.trading import TradingService
from neontape.domain.account import Position
from neontape.domain.controls import (AIChoice, ControlChange, Controls, ControlsRejected, ControlsView, apply_controls,
                                      control_problems, controls_of, describe_changes)
from neontape.domain.dashboard import CoinTicker, Dashboard, RunStatus
from neontape.domain.decision import AIStatus
from neontape.domain.plan import Benchmark, KillSwitchAction, OnEnd, Plan
from neontape.domain.report import PositionLine, SessionReport
from neontape.domain.risk import Level, RiskStatus
from neontape.domain.trading import Fill, Order, Origin
from neontape.ports.outbound import Clock, DecisionMaker, Repository

log = logging.getLogger(__name__)


def _utc_clock(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%H:%M UTC")

EQUITY_SNAPSHOT_SECONDS = 60
WATCH_SECONDS = 5
EQUITY_LINE_POINTS = 60           # one per WATCH_SECONDS: the last 5 minutes
PRICE_LINE_CANDLES = 60           # one-minute closes per coin on the dashboard
FILLS_KEPT = 500


class PaperTradingApp:
    def __init__(self, plan: Plan, trading: TradingService, repo: Repository, clock: Clock, market: MarketState):
        self._plan = plan
        self._market = market
        self._trading = trading
        self._repo = repo
        self._clock = clock
        self._tracker = SessionTracker(plan.goal, trading.fees, trading.account.quote_asset)
        trading.on_fill.append(self._tracker.on_fill)
        trading.on_exit.append(self._tracker.on_exit)
        trading.on_fill.append(self._keep_fill)
        self._fills: deque[Fill] = deque(maxlen=FILLS_KEPT)
        self._equity_line: deque[tuple[int, Decimal]] = deque(maxlen=EQUITY_LINE_POINTS)
        self.tradable: tuple[str, ...] = ()
        self.ends_at_ms: int | None = None
        self._names: dict[str, str] = {}
        self._plan_controls = controls_of(plan)     # what Reset to plan goes back to
        self._changes: list[ControlChange] = []
        self._session_id = 0
        self.ai: DecisionCycle | None = None
        self._ai_makers: dict[str, DecisionMaker] = {}
        self._ai_choices: tuple[AIChoice, ...] = ()
        self._ai_choice = ""
        self.stopped = asyncio.Event()
        self.stop_reason = ""

    @property
    def start_equity(self) -> Decimal:
        return self._tracker.start_equity

    @property
    def quote_asset(self) -> str:
        return self._trading.account.quote_asset

    # --- session lifecycle -----------------------------------------------
    def start(self, universe: tuple[str, ...], summary: str) -> None:
        self.tradable = universe
        asks = {}
        for s in universe:
            q = self._trading.quote(s)
            if q is not None:
                asks[s] = q.ask
        now, equity = self._clock.now_ms(), self._trading.equity()
        self._tracker.start(now, equity, asks)
        duration = self._plan.run.duration
        self.ends_at_ms = now + int(duration.total_seconds() * 1000) if duration else None
        self._equity_line.append((now, equity))
        self._session_id = self._repo.start_session(now, equity, summary)
        self._repo.save_equity(now, equity)
        log.info("session %d started: equity %.2f %s", self._session_id, equity, self.quote_asset)

    async def watch(self) -> None:
        last_snapshot = 0
        goal = self._plan.goal
        while not self.stopped.is_set():
            await self._clock.sleep(WATCH_SECONDS)
            now, equity = self._clock.now_ms(), self._trading.equity()
            self._tracker.observe(now, equity)
            self._equity_line.append((now, equity))
            if now - last_snapshot >= EQUITY_SNAPSHOT_SECONDS * 1000:
                self._repo.save_equity(now, equity)
                last_snapshot = now
            await self._check_risk(equity)
            if self.ai is None:     # with an AI, the decision cycle reviews these (DESIGN.md 7.2)
                for symbol in self._trading.overdue():
                    await self._trading.exit_position(symbol, "max_hold reached (no AI)")
            self._trading.save_if_levels_moved()
            if goal.benchmark == Benchmark.TARGET and goal.target_pct is not None:
                pct = self._tracker.result_pct(equity, self.ai.session_cost if self.ai else Decimal(0))
                if pct >= goal.target_pct:
                    log.info("target +%s %% reached (%+.2f %%): selling everything", goal.target_pct, pct)
                    await self._trading.close_all("target reached")
                    self.stop(f"target +{goal.target_pct} % reached")

    async def _check_risk(self, equity: Decimal) -> None:
        risk = self._trading.risk
        for event in risk.update(equity):
            self._tracker.note(self._clock.now_ms(), "daily loss limit reached" if event == "daily_limit"
                               else f"kill switch: {risk.kill_reason}")
            if event == "daily_limit":
                log.warning("RISK daily loss limit (-%s %%) reached: no new buys until tomorrow (UTC)",
                            risk.settings.daily_loss_limit_pct)
            elif event == "kill_switch":
                action = risk.settings.on_kill_switch
                log.warning("RISK kill switch: %s. Buying stopped; type 'resume' to continue%s", risk.kill_reason,
                            "; selling everything" if action == KillSwitchAction.CLOSE_ALL else "")
                if action == KillSwitchAction.CLOSE_ALL:
                    await self._trading.close_all("kill switch")

    def set_tradable(self, symbols: Collection[str]) -> None:
        """The universe changed: new buys only in these coins."""
        self.tradable = tuple(symbols)
        if self.ai is not None:
            self.ai.set_tradable(symbols)

    def set_names(self, names: dict[str, str]) -> None:
        """Full coin names per base asset, for display only (D30)."""
        self._names = dict(names)

    def coin_name(self, symbol: str) -> str:
        rules = self._trading.rules(symbol)
        base = rules.base_asset if rules else symbol.removesuffix(self.quote_asset)
        return self._names.get(base) or base

    def _keep_fill(self, fill: Fill, pnl: Decimal) -> None:
        self._fills.append(fill)

    def stop(self, reason: str) -> None:
        if not self.stopped.is_set():
            self.stop_reason = reason
            self.stopped.set()

    async def finish(self) -> SessionReport:
        cancelled = await self._trading.cancel_all()
        if cancelled:
            log.info("cancelled %d open order(s)", cancelled)
        if self._plan.run.on_end == OnEnd.CLOSE_ALL and self._trading.account.positions:
            await self._trading.close_all("end of run (on_end = close_all)")
        report = self.report()
        self._repo.save_equity(report.ended_ms, report.end_equity)
        self._repo.end_session(self._session_id, report.ended_ms, report.end_equity, format_report(report))
        return report

    # --- TradingApp port ---------------------------------------------------
    async def buy(self, symbol: str, quote_amount: Decimal, limit_price: Decimal | None = None,
                  stop_loss: Level | None = None, take_profit: Level | None = None) -> Order:
        if stop_loss is None:
            stop_loss = Level(self._plan.risk.max_stop_loss_pct, True)
        if take_profit is None:
            take_profit = Level(self._plan.strategy.take_profit_guidance[0], True)
        return await self._trading.buy(symbol, quote_amount=quote_amount, limit_price=limit_price,
                                       stop_loss=stop_loss, take_profit=take_profit,
                                       origin=Origin.MANUAL, reason="typed by the user")

    async def sell(self, symbol: str, *, quantity: Decimal | None = None, fraction: Decimal | None = None,
                   limit_price: Decimal | None = None) -> Order:
        return await self._trading.sell(symbol, quantity=quantity, fraction=fraction, limit_price=limit_price,
                                        origin=Origin.MANUAL, reason="typed by the user")

    async def cancel(self, order_id: str) -> Order:
        return await self._trading.cancel(order_id)

    async def cancel_all(self) -> int:
        return await self._trading.cancel_all()

    def open_orders(self) -> list[Order]:
        return self._trading.open_orders()

    def portfolio(self) -> tuple[Decimal, Decimal, list[PositionLine]]:
        acct, fees = self._trading.account, self._trading.fees
        lines = []
        for s, p in sorted(acct.positions.items()):
            price = self._trading.price(s)
            value = fees.liquidation_value(p.quantity, price) if price is not None else Decimal(0)
            lines.append(self._line(p, price, value))
        return acct.balance(acct.quote_asset), self._trading.equity(), lines

    @staticmethod
    def _line(p: Position, price: Decimal | None, value: Decimal) -> PositionLine:
        return PositionLine(p.symbol, p.quantity, p.avg_entry, price, value, value - p.cost,
                            p.stop_loss, p.take_profit, p.trail_pct is not None, p.hold_until_ms)

    def set_levels(self, symbol: str, stop_loss: Level | None, take_profit: Level | None) -> PositionLine:
        p = self._trading.set_levels(symbol, stop_loss, take_profit)
        price = self._trading.price(symbol)
        value = self._trading.fees.liquidation_value(p.quantity, price) if price is not None else Decimal(0)
        log.info("LEVELS %s: stop %s, take-profit %s", symbol, p.stop_loss, p.take_profit)
        return self._line(p, price, value)

    def risk_status(self) -> RiskStatus:
        return self._trading.risk.status(self._trading.equity())

    def review_now(self) -> bool:
        if self.ai is None:
            return False
        self.ai.request("user", "the user asked for a review")
        return True

    def ai_status(self) -> AIStatus:
        a, budget = self.ai, self._plan.ai_budget.max_cost_per_day_usd
        if a is None:
            return AIStatus("none", 0, False, Decimal(0), Decimal(0), budget, None)
        return AIStatus(a.maker_name, a.reviews, a.reviewing, a.session_cost, a.cost_today(), budget, a.last)

    def resume(self) -> None:
        equity = self._trading.equity()
        self._trading.risk.resume(equity)
        log.info("RISK kill switch cleared by the user; drawdown measured from %.2f", equity)

    def report(self) -> SessionReport:
        _, equity, positions = self.portfolio()
        st, t, now = self._trading.stats, self._tracker, self._clock.now_ms()
        return SessionReport(
            started_ms=t.started_ms, ended_ms=now, start_equity=t.start_equity,
            end_equity=equity, fees_paid=st.fees_paid,
            ai_cost=self.ai.session_cost if self.ai is not None else Decimal(0), fills=st.fills,
            realized_pnl=st.realized_pnl, positions=positions, baselines=t.baselines(self._trading.bids()),
            benchmark=self._plan.goal.benchmark, target_pct=self._plan.goal.target_pct,
            account_start=self._trading.account.starting_usd, quote_asset=self.quote_asset,
            stop_reason=self.stop_reason or "still running", style=self._plan.strategy.style.value,
            fees_due=self._trading.exit_fees_due(), trades=t.trades(), coins=t.coin_lines(),
            curve=t.curve(now, equity) if t.started_ms else None, exits=dict(t.exits),
            risk_rejections=st.risk_rejections, risk_events=tuple(t.events),
            ai=self.ai.report() if self.ai is not None else None,
            setting_changes=tuple(f"{_utc_clock(c.time_ms)}  " + "; ".join(c.changes) for c in self._changes))

    # --- Controls panel (DESIGN.md 12.3, D31) ------------------------------------
    def controls(self) -> ControlsView:
        return ControlsView(controls_of(self._plan), self._plan_controls, tuple(self._changes),
                            self._ai_choice, self._ai_choices)

    def set_ai_choices(self, choices: list[tuple[AIChoice, DecisionMaker]], current: str) -> None:
        """From the composition root: the makers the user may switch between (D35)."""
        self._ai_choices = tuple(c for c, _ in choices)
        self._ai_makers = {c.key: m for c, m in choices}
        self._ai_choice = current

    def choose_ai(self, key: str) -> ControlsView:
        maker = self._ai_makers.get(key)
        if maker is None or self.ai is None:
            raise ControlsRejected([f"ai: {key!r} is not one of the choices"])
        if key != self._ai_choice:
            labels = {c.key: c.label for c in self._ai_choices}
            change = f"AI {labels.get(self._ai_choice, self._ai_choice)} -> {labels[key]}"
            self.ai.set_maker(maker)
            self._ai_choice = key
            self._changes.append(ControlChange(self._clock.now_ms(), (change,)))
            log.info("SETTINGS changed by the user: %s", change)
        return self.controls()

    def update_controls(self, new: Controls) -> ControlsView:
        problems = control_problems(new, self.quote_asset)
        if problems:
            raise ControlsRejected(problems)
        changed = describe_changes(controls_of(self._plan), new)
        if changed:
            plan = apply_controls(self._plan, new)
            self._plan = plan
            self._trading.strategy = plan.strategy
            self._trading.risk.settings = plan.risk
            if self.ai is not None:
                self.ai.set_plan(plan)
            self._changes.append(ControlChange(self._clock.now_ms(), changed))
            log.info("SETTINGS changed by the user: %s", "; ".join(changed))
        return self.controls()

    def reset_controls(self) -> ControlsView:
        return self.update_controls(self._plan_controls)

    def dashboard(self) -> Dashboard:
        m, tradable = self._market, set(self.tradable)
        coins = []
        for s in m.symbols:
            q, t = m.quote(s), m.last_trade(s)
            closes = [c.close for c in m.candles(s)[-PRICE_LINE_CANDLES:]]
            live = m.open_candle(s)
            if live is not None:
                closes = [*closes[1 - PRICE_LINE_CANDLES:], live.close]
            coins.append(CoinTicker(s, self.coin_name(s), s in tradable, t.price if t else (closes[-1] if closes else None),
                                    q.bid if q else None, q.ask if q else None, q.spread_bps if q else None,
                                    tuple(closes)))
        run = RunStatus(not self.stopped.is_set(), self.stop_reason, self._clock.now_ms(), self._tracker.started_ms,
                        self.ends_at_ms, m.connected, m.status_detail)
        decisions = tuple(self.ai.history) if self.ai is not None else ()
        return Dashboard(run, tuple(coins), tuple(self._fills), decisions, tuple(self._equity_line))
