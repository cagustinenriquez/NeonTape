"""TradingService: places orders against the paper account (DESIGN.md 6, 8).

It sizes orders, applies the exchange filters, checks that the money or coins
are available, sends the order to the broker, applies fills to the account
and stores everything. Orders from the user or the AI pass the risk check
first (DESIGN.md 7); exits placed by the engine itself (stop-loss,
take-profit, max_hold, kill switch, end of run) don't.
"""
import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from neontape.application.market_state import MarketState
from neontape.application.risk import RiskManager
from neontape.domain.account import Account, Position
from neontape.domain.market import MarketEvent, Quote, SymbolRules
from neontape.domain.plan import ExitMethod, StrategySettings
from neontape.domain.risk import (
    BuyContext, Level, apply_levels, buy_violations, exit_reason, level_violations, sell_violations,
    update_trailing,
)
from neontape.domain.trading import (
    FeeModel, Fill, Order, OrderRejected, OrderStatus, OrderType, Origin, Side, check_filters, floor_to_step,
    round_limit_price,
)
from neontape.ports.outbound import Broker, Clock, Repository

log = logging.getLogger(__name__)


@dataclass(slots=True)
class SessionStats:
    fills: int = 0
    fees_paid: Decimal = Decimal(0)        # in the quote asset
    realized_pnl: Decimal = Decimal(0)
    volume: Decimal = Decimal(0)
    risk_rejections: int = 0               # orders and level changes refused by the risk check


class TradingService:
    def __init__(self, account: Account, open_orders: list[Order], broker: Broker, repo: Repository,
                 state: MarketState, rules: Callable[[str], SymbolRules | None], fees: FeeModel, clock: Clock,
                 risk: RiskManager, strategy: StrategySettings):
        self.account = account
        self._orders = {o.id: o for o in open_orders if o.status == OrderStatus.OPEN}
        self._broker = broker
        self._repo = repo
        self._state = state
        self._rules = rules
        self.fees = fees
        self._clock = clock
        self.risk = risk
        self.strategy = strategy
        self.stats = SessionStats()
        self.on_fill: list[Callable[[Fill, Decimal], None]] = []
        self.on_exit: list[Callable[[str, str], None]] = []    # (symbol, reason) after an engine exit sold
        self._levels_moved = False          # a trailing stop moved: save the account soon
        self._exiting: set[str] = set()     # symbols with an engine exit in progress
        self._stuck: dict[str, str] = {}    # symbol -> exit that failed; not retried until something changes
        self._tasks: set[asyncio.Task[None]] = set()
        for p in account.positions.values():   # positions opened before M3 get a max_hold deadline
            if p.hold_until_ms is None:
                p.hold_until_ms = p.opened_ms + _ms(strategy.max_hold)

    # --- reading ----------------------------------------------------------
    def open_orders(self) -> list[Order]:
        return list(self._orders.values())

    def held_symbols(self) -> set[str]:
        return set(self.account.positions) | {o.symbol for o in self._orders.values()}

    def quote(self, symbol: str) -> Quote | None:
        return self._state.quote(symbol)

    def rules(self, symbol: str) -> SymbolRules | None:
        return self._rules(symbol)

    def last_price(self, symbol: str) -> Decimal | None:
        t = self._state.last_trade(symbol)
        return t.price if t is not None else None

    def cash_available(self) -> Decimal:
        return self.account.available(self.account.quote_asset, self._orders.values(), self._base_of())

    def price(self, symbol: str) -> Decimal | None:
        """Best available sell price: bid, else last trade, else last candle close."""
        q, t = self._state.quote(symbol), self._state.last_trade(symbol)
        if q is not None:
            return q.bid
        if t is not None:
            return t.price
        candles = self._state.candles(symbol)
        return candles[-1].close if candles else None

    def bids(self) -> dict[str, Decimal]:
        out = {}
        for s in set(self._state.symbols) | set(self.account.positions):
            p = self.price(s)
            if p is not None:
                out[s] = p
        return out

    def _symbol_of(self) -> dict[str, str]:
        symbol_of = {p.base_asset: s for s, p in self.account.positions.items()}
        for s in self._state.symbols:
            r = self._rules(s)
            if r is not None:
                symbol_of.setdefault(r.base_asset, s)
        return symbol_of

    def equity(self) -> Decimal:
        return self.account.equity(self.bids(), self.fees.rate, self._symbol_of())

    def exit_fees_due(self) -> Decimal:
        """Selling fees that equity already deducts for the coins still held."""
        bids, symbol_of = self.bids(), self._symbol_of()
        return self.account.equity(bids, Decimal(0), symbol_of) - self.account.equity(bids, self.fees.rate, symbol_of)

    # --- placing orders ---------------------------------------------------
    async def buy(self, symbol: str, *, quote_amount: Decimal | None = None, quantity: Decimal | None = None,
                  limit_price: Decimal | None = None, stop_loss: Level | None = None, take_profit: Level | None = None,
                  origin: Origin = Origin.MANUAL, reason: str = "") -> Order:
        """Percentage levels are measured from the expected fill price."""
        rules = self._rules_for(symbol)
        limit, price = self._prices(symbol, Side.BUY, limit_price, rules)
        if quantity is None:
            if quote_amount is None or quote_amount <= 0:
                raise OrderRejected("give an amount to spend")
            quantity = quote_amount / price
        qty = floor_to_step(quantity, rules.step_size)
        check_filters(rules, qty, price)
        cost = qty * price
        available = self.account.available(self.account.quote_asset, self._orders.values(), self._base_of())
        if cost > available:
            raise OrderRejected(f"not enough {self.account.quote_asset}: needs {cost:.2f}, "
                                f"{max(available, Decimal(0)):.2f} available")
        stop = _on_tick(stop_loss.below(price), rules) if stop_loss is not None else None
        tp = _on_tick(take_profit.above(price), rules) if take_profit is not None else None
        if origin != Origin.SYSTEM:
            quote = self._state.quote(symbol)
            if quote is None:
                raise OrderRejected(f"no quote yet for {symbol}: the risk check needs the spread")
            pos = self.account.positions.get(symbol)
            ctx = BuyContext(
                equity=self.equity(), cash_available=available, notional=cost, entry=price,
                position_value=self.fees.liquidation_value(pos.quantity, quote.bid) if pos else Decimal(0),
                stop_loss=stop, take_profit=tp, round_trip_pct=self.fees.round_trip_pct(quote),
                orders_last_hour=self.risk.orders_last_hour(), kill_switch=self.risk.kill_switch,
                daily_limit_hit=self.risk.daily_limit_hit)
            self._check(f"buy {symbol}", origin, buy_violations(self.risk.settings, ctx))
        return await self._place(symbol, Side.BUY, qty, limit, origin, reason, stop, tp)

    async def sell(self, symbol: str, *, quantity: Decimal | None = None, fraction: Decimal | None = None,
                   limit_price: Decimal | None = None, origin: Origin = Origin.MANUAL, reason: str = "") -> Order:
        rules = self._rules_for(symbol)
        available = self.account.available(rules.base_asset, self._orders.values(), self._base_of())
        if available < rules.step_size:
            held = self.account.balance(rules.base_asset)
            raise OrderRejected(f"you hold no {rules.base_asset} to sell" if held < rules.step_size else
                                f"all your {rules.base_asset} is held by open orders")
        if quantity is None:
            if fraction is None or not 0 < fraction <= 1:
                raise OrderRejected("give a quantity or a fraction between 0 and 1")
            quantity = available * fraction
        qty = floor_to_step(quantity, rules.step_size)
        if qty > available:
            raise OrderRejected(f"not enough {rules.base_asset}: {available.normalize()} available")
        limit, price = self._prices(symbol, Side.SELL, limit_price, rules)
        check_filters(rules, qty, price)
        if origin != Origin.SYSTEM:
            pos = self.account.positions.get(symbol)
            age = timedelta(milliseconds=self._clock.now_ms() - pos.opened_ms) if pos else None
            self._check(f"sell {symbol}", origin,
                        sell_violations(self.risk.settings, self.strategy, age, self.risk.orders_last_hour()))
        return await self._place(symbol, Side.SELL, qty, limit, origin, reason)

    def _check(self, what: str, origin: Origin, violations: list[str]) -> None:
        if violations:
            self.stats.risk_rejections += 1
            log.info("RISK rejected %s (%s): %s", what, origin.value, "; ".join(violations))
            raise OrderRejected("risk check: " + "; ".join(violations))

    def _prices(self, symbol: str, side: Side, limit_price: Decimal | None,
                rules: SymbolRules) -> tuple[Decimal | None, Decimal]:
        """(limit on the tick grid or None, expected fill price). A limit that is
        already past the market fills at once at the market price, never worse than
        the limit, so sizing and the minimum-order check use that price."""
        quote = self._state.quote(symbol)
        market = self.fees.market_price(side, quote) if quote is not None else None
        if limit_price is None:
            if market is None:
                raise OrderRejected(f"no price yet for {symbol}")
            return None, market
        limit = round_limit_price(limit_price, rules.tick_size, side)
        if quote is None or market is None:
            return limit, limit
        if side == Side.BUY and limit >= quote.ask:
            return limit, min(limit, market)
        if side == Side.SELL and limit <= quote.bid:
            return limit, max(limit, market)
        return limit, limit

    async def cancel(self, order_id: str) -> Order:
        order = self._orders.get(order_id)
        if order is None or not await self._broker.cancel(order_id):
            raise OrderRejected(f"no open order {order_id}")
        del self._orders[order_id]
        self._repo.record(self.account, [order], [])
        return order

    async def cancel_all(self) -> int:
        ids = list(self._orders)
        for i in ids:
            await self.cancel(i)
        return len(ids)

    async def close_all(self, reason: str) -> list[Order]:
        """Sell every position at market (end of run, target reached, kill switch)."""
        done = []
        for symbol in list(self.account.positions):
            order = await self.exit_position(symbol, reason)
            if order is not None:
                done.append(order)
        return done

    async def exit_position(self, symbol: str, reason: str) -> Order | None:
        """Engine exit: cancel the coin's open sell orders, then sell all of it at
        market. Not subject to the risk check. A failure is logged once and not
        retried until the position or its levels change."""
        if symbol in self._exiting or symbol not in self.account.positions:
            return None
        self._exiting.add(symbol)
        try:
            for o in [o for o in self._orders.values() if o.symbol == symbol and o.side == Side.SELL]:
                await self.cancel(o.id)
            order = await self.sell(symbol, fraction=Decimal(1), origin=Origin.SYSTEM, reason=reason)
            log.info("EXIT %s: %s", symbol, reason)
            for cb in self.on_exit:
                cb(symbol, reason)
            return order
        except OrderRejected as e:
            if self._stuck.get(symbol) != reason:
                log.warning("could not sell %s (%s): %s", symbol, reason, e)
            self._stuck[symbol] = reason
            return None
        finally:
            self._exiting.discard(symbol)

    def overdue(self) -> list[str]:
        """Positions past their max_hold deadline (DESIGN.md 7.2)."""
        now = self._clock.now_ms()
        return [s for s, p in self.account.positions.items()
                if p.hold_until_ms is not None and p.hold_until_ms <= now and s not in self._stuck]

    def extend_hold(self, symbol: str, by: timedelta) -> int:
        """Keep a position past max_hold (DESIGN.md 7.2); returns the new deadline."""
        pos = self.account.positions.get(symbol)
        if pos is None:
            raise OrderRejected(f"no open position in {symbol}")
        pos.hold_until_ms = max(pos.hold_until_ms or 0, self._clock.now_ms()) + _ms(by)
        self._repo.save_account(self.account)
        return pos.hold_until_ms

    def set_levels(self, symbol: str, stop_loss: Level | None, take_profit: Level | None,
                   origin: Origin = Origin.MANUAL) -> Position:
        """Move a position's stop-loss and/or take-profit. Percentages are measured
        from the current bid; the risk rules apply as for a new buy."""
        pos = self.account.positions.get(symbol)
        if pos is None:
            raise OrderRejected(f"no open position in {symbol}")
        rules, quote = self._rules_for(symbol), self._state.quote(symbol)
        if quote is None:
            raise OrderRejected(f"no quote yet for {symbol}")
        bid = quote.bid
        stop = _on_tick(stop_loss.below(bid), rules) if stop_loss is not None else pos.stop_loss
        tp = _on_tick(take_profit.above(bid), rules) if take_profit is not None else pos.take_profit
        exit_method = self.strategy.exit
        self._check(f"levels {symbol}", origin, level_violations(
            self.risk.settings, bid, stop, tp, self.fees.round_trip_pct(quote),
            need_take_profit=exit_method != ExitMethod.AI_DECIDES))
        apply_levels(pos, exit_method, bid, stop, tp)
        self._stuck.pop(symbol, None)
        self._repo.save_account(self.account)
        return pos

    def save_if_levels_moved(self) -> None:
        if self._levels_moved:
            self._levels_moved = False
            self._repo.save_account(self.account)

    # --- fills ------------------------------------------------------------
    def on_market_event(self, event: MarketEvent) -> None:
        fills = self._broker.on_market_event(event)
        if fills:
            orders = [self._orders.pop(f.order_id) for f in fills if f.order_id in self._orders]
            self._apply(orders, fills)
        if isinstance(event, Quote):
            self._check_exits(event)

    def _check_exits(self, quote: Quote) -> None:
        """The fast loop of DESIGN.md 5.6: trailing stops, stop-loss, take-profit."""
        pos = self.account.positions.get(quote.symbol)
        if pos is None or quote.symbol in self._exiting:
            return
        if update_trailing(pos, quote.bid):
            rules = self._rules(quote.symbol)
            if rules is not None and pos.stop_loss is not None:
                pos.stop_loss = _on_tick(pos.stop_loss, rules)
            self._levels_moved = True
        reason = exit_reason(pos, quote.bid)
        if reason is not None and self._stuck.get(quote.symbol) != reason:
            task = asyncio.get_running_loop().create_task(self._exit_task(quote.symbol, reason))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _exit_task(self, symbol: str, reason: str) -> None:
        try:
            await self.exit_position(symbol, reason)
        except Exception:
            log.exception("exit of %s failed", symbol)

    async def _place(self, symbol: str, side: Side, qty: Decimal, limit_price: Decimal | None,
                     origin: Origin, reason: str, stop_loss: Decimal | None = None,
                     take_profit: Decimal | None = None) -> Order:
        order = Order(self._repo.next_order_id(), symbol, side,
                      OrderType.LIMIT if limit_price is not None else OrderType.MARKET,
                      qty, limit_price, self._clock.now_ms(), origin, reason,
                      stop_loss=stop_loss, take_profit=take_profit)
        fills = await self._broker.submit(order)
        if origin != Origin.SYSTEM:
            self.risk.note_order()
        if order.status == OrderStatus.OPEN:
            self._orders[order.id] = order
        self._apply([order], fills)
        return order

    def _apply(self, orders: list[Order], fills: list[Fill]) -> None:
        recorded = []
        by_id = {o.id: o for o in orders}
        for f in fills:
            rules = self._rules_for(f.symbol)
            pnl = self.account.apply_fill(f, rules)
            self._stuck.pop(f.symbol, None)
            pos = self.account.positions.get(f.symbol)
            order = by_id.get(f.order_id)
            if f.side == Side.BUY and pos is not None:
                if order is not None and (order.stop_loss is not None or order.take_profit is not None):
                    apply_levels(pos, self.strategy.exit, f.price, order.stop_loss, order.take_profit)
                if pos.hold_until_ms is None:
                    pos.hold_until_ms = pos.opened_ms + _ms(self.strategy.max_hold)
            fee_in_quote = f.fee * f.price if f.fee_asset == rules.base_asset else f.fee
            self.stats.fills += 1
            self.stats.fees_paid += fee_in_quote
            self.stats.volume += f.notional
            if f.side == Side.SELL:
                self.stats.realized_pnl += pnl
            recorded.append((f, pnl))
        self._repo.record(self.account, orders, recorded)
        for f, pnl in recorded:
            log.info("FILLED %s %s %s %s @ %s (fee %s %s)%s", f.order_id, f.side.value, f.quantity.normalize(),
                     f.symbol, f.price.normalize(), f.fee.normalize(), f.fee_asset,
                     f" realized {pnl:+.2f} {self.account.quote_asset}" if f.side == Side.SELL else "")
            for cb in self.on_fill:
                cb(f, pnl)

    def _rules_for(self, symbol: str) -> SymbolRules:
        rules = self._rules(symbol)
        if rules is None:
            raise OrderRejected(f"{symbol} is not in the current coin list")
        return rules

    def _base_of(self) -> dict[str, str]:
        out = {}
        for o in self._orders.values():
            r = self._rules(o.symbol)
            if r is not None:
                out[o.symbol] = r.base_asset
        return out


def _ms(t: timedelta) -> int:
    return int(t.total_seconds() * 1000)


def _on_tick(price: Decimal, rules: SymbolRules) -> Decimal:
    """Exit levels go onto the tick grid toward the entry side: a stop rounds up
    (never further than asked), a take-profit rounds up too (never below it)."""
    return round_limit_price(price, rules.tick_size, Side.SELL)
