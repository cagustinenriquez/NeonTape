"""Paper broker: simulates Binance spot execution (DESIGN.md 6).

- Market orders fill at the best ask (buy) or bid (sell), worsened by slippage.
- Limit orders fill at their price only when the market trades *through* it.
  A limit that is already marketable fills at once, like a market order
  but never worse than its limit.
- Fees are charged in the asset received, at the same rate for maker and taker.
"""
from collections.abc import Callable
from decimal import Decimal

from neontape.domain.market import MarketEvent, Quote, SymbolRules, Trade
from neontape.domain.trading import Fill, FeeModel, Order, OrderRejected, OrderStatus, OrderType, Side
from neontape.ports.outbound import Clock

MAX_QUOTE_AGE_MS = 15_000


class PaperBroker:
    def __init__(self, fees: FeeModel, quotes: Callable[[str], Quote | None],
                 rules: Callable[[str], SymbolRules | None], clock: Clock):
        self._fees = fees
        self._quotes = quotes
        self._rules = rules
        self._clock = clock
        self._resting: dict[str, Order] = {}

    def restore(self, open_orders: list[Order]) -> None:
        """Re-arm open limit orders loaded from storage after a restart."""
        self._resting = {o.id: o for o in open_orders if o.status == OrderStatus.OPEN}

    async def submit(self, order: Order) -> list[Fill]:
        quote = self._fresh_quote(order.symbol)
        if order.type == OrderType.MARKET:
            return [self._fill(order, self._fees.market_price(order.side, quote), maker=False)]
        assert order.limit_price is not None
        market = self._fees.market_price(order.side, quote)
        if (order.side == Side.BUY and order.limit_price >= quote.ask) or \
           (order.side == Side.SELL and order.limit_price <= quote.bid):
            price = min(market, order.limit_price) if order.side == Side.BUY else max(market, order.limit_price)
            return [self._fill(order, price, maker=False)]
        self._resting[order.id] = order
        return []

    async def cancel(self, order_id: str) -> bool:
        order = self._resting.pop(order_id, None)
        if order is None:
            return False
        order.status = OrderStatus.CANCELLED
        order.closed_ms = self._clock.now_ms()
        return True

    def on_market_event(self, event: MarketEvent) -> list[Fill]:
        if not isinstance(event, Trade) or not self._resting:
            return []
        fills = []
        for order in [o for o in self._resting.values() if o.symbol == event.symbol]:
            assert order.limit_price is not None
            crossed = event.price < order.limit_price if order.side == Side.BUY else event.price > order.limit_price
            if crossed:
                del self._resting[order.id]
                fills.append(self._fill(order, order.limit_price, maker=True))
        return fills

    def _fresh_quote(self, symbol: str) -> Quote:
        quote = self._quotes(symbol)
        if quote is None or self._clock.now_ms() - quote.time_ms > MAX_QUOTE_AGE_MS:
            raise OrderRejected(f"no fresh price for {symbol} (is the market feed connected?)")
        return quote

    def _fill(self, order: Order, price: Decimal, *, maker: bool) -> Fill:
        rules = self._rules(order.symbol)
        assert rules is not None
        now = self._clock.now_ms()
        order.status = OrderStatus.FILLED
        order.closed_ms = now
        if order.side == Side.BUY:
            fee, asset = order.quantity * self._fees.rate, rules.base_asset
        else:
            fee, asset = order.quantity * price * self._fees.rate, rules.quote_asset
        return Fill(order.id, order.symbol, order.side, price, order.quantity, fee, asset, now, maker)
