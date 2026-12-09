"""TradingService: places orders against the paper account (DESIGN.md 6, 8).

It sizes orders, applies the exchange filters, checks that the money or coins
are available, sends the order to the broker, applies fills to the account
and stores everything. M3 adds the risk check in front of it.
"""
import logging
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from neontape.application.market_state import MarketState
from neontape.domain.account import Account
from neontape.domain.market import MarketEvent, Quote, SymbolRules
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


class TradingService:
    def __init__(self, account: Account, open_orders: list[Order], broker: Broker, repo: Repository,
                 state: MarketState, rules: Callable[[str], SymbolRules | None], fees: FeeModel, clock: Clock):
        self.account = account
        self._orders = {o.id: o for o in open_orders if o.status == OrderStatus.OPEN}
        self._broker = broker
        self._repo = repo
        self._state = state
        self._rules = rules
        self.fees = fees
        self._clock = clock
        self.stats = SessionStats()
        self.on_fill: list[Callable[[Fill, Decimal], None]] = []

    # --- reading ----------------------------------------------------------
    def open_orders(self) -> list[Order]:
        return list(self._orders.values())

    def held_symbols(self) -> set[str]:
        return set(self.account.positions) | {o.symbol for o in self._orders.values()}

    def quote(self, symbol: str) -> Quote | None:
        return self._state.quote(symbol)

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

    def equity(self) -> Decimal:
        symbol_of = {p.base_asset: s for s, p in self.account.positions.items()}
        for s in self._state.symbols:
            r = self._rules(s)
            if r is not None:
                symbol_of.setdefault(r.base_asset, s)
        return self.account.equity(self.bids(), self.fees.rate, symbol_of)

    # --- placing orders ---------------------------------------------------
    async def buy(self, symbol: str, *, quote_amount: Decimal | None = None, quantity: Decimal | None = None,
                  limit_price: Decimal | None = None, origin: Origin = Origin.MANUAL, reason: str = "") -> Order:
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
        return await self._place(symbol, Side.BUY, qty, limit, origin, reason)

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
        return await self._place(symbol, Side.SELL, qty, limit, origin, reason)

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
            try:
                done.append(await self.sell(symbol, fraction=Decimal(1), origin=Origin.SYSTEM, reason=reason))
            except OrderRejected as e:
                log.warning("could not sell %s: %s", symbol, e)
        return done

    # --- fills ------------------------------------------------------------
    def on_market_event(self, event: MarketEvent) -> None:
        fills = self._broker.on_market_event(event)
        if fills:
            orders = [self._orders.pop(f.order_id) for f in fills if f.order_id in self._orders]
            self._apply(orders, fills)

    async def _place(self, symbol: str, side: Side, qty: Decimal, limit_price: Decimal | None,
                     origin: Origin, reason: str) -> Order:
        order = Order(self._repo.next_order_id(), symbol, side,
                      OrderType.LIMIT if limit_price is not None else OrderType.MARKET,
                      qty, limit_price, self._clock.now_ms(), origin, reason)
        fills = await self._broker.submit(order)
        if order.status == OrderStatus.OPEN:
            self._orders[order.id] = order
        self._apply([order], fills)
        return order

    def _apply(self, orders: list[Order], fills: list[Fill]) -> None:
        recorded = []
        for f in fills:
            rules = self._rules_for(f.symbol)
            pnl = self.account.apply_fill(f, rules)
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
