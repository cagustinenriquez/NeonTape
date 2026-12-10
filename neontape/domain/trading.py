"""Orders, fills, fees and exchange filters (DESIGN.md 6). Pure rules, no I/O."""
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from enum import StrEnum

from neontape.domain.market import Quote, SymbolRules


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"


class OrderStatus(StrEnum):
    OPEN = "open"
    FILLED = "filled"
    CANCELLED = "cancelled"


class Origin(StrEnum):
    MANUAL = "manual"       # typed by the user
    AI = "ai"               # M4
    SYSTEM = "system"       # stop-loss, end of run, kill switch...


class OrderRejected(Exception):
    """The order can't be placed; the message says why."""


@dataclass(slots=True)
class Order:
    id: str
    symbol: str
    side: Side
    type: OrderType
    quantity: Decimal               # in the base asset
    limit_price: Decimal | None
    created_ms: int
    origin: Origin
    reason: str = ""
    status: OrderStatus = OrderStatus.OPEN
    closed_ms: int | None = None
    stop_loss: Decimal | None = None     # buys: exit levels for the position once filled
    take_profit: Decimal | None = None

    def reserved(self) -> tuple[str, Decimal]:
        """What an open limit order holds back: ('quote', amount) or ('base', amount)."""
        if self.side == Side.BUY:
            assert self.limit_price is not None
            return "quote", self.quantity * self.limit_price
        return "base", self.quantity


@dataclass(frozen=True, slots=True)
class Fill:
    order_id: str
    symbol: str
    side: Side
    price: Decimal
    quantity: Decimal               # base asset traded (before fees)
    fee: Decimal
    fee_asset: str
    time_ms: int
    maker: bool                     # limit order filled by the market (vs. taking liquidity)

    @property
    def notional(self) -> Decimal:
        return self.price * self.quantity


@dataclass(frozen=True, slots=True)
class FeeModel:
    rate: Decimal                   # per side, e.g. 0.001
    slippage_bps: Decimal

    def market_price(self, side: Side, quote: Quote) -> Decimal:
        """Fill price of a market order: the far side of the book, worsened by slippage."""
        slip = self.slippage_bps / 10_000
        return quote.ask * (1 + slip) if side == Side.BUY else quote.bid * (1 - slip)

    def round_trip_pct(self, quote: Quote) -> Decimal:
        """Cost of buying now and selling later at today's spread, in %."""
        return (2 * self.rate + 2 * self.slippage_bps / 10_000 + quote.spread_bps / 10_000) * 100

    def liquidation_value(self, quantity: Decimal, bid: Decimal) -> Decimal:
        """What `quantity` coins are worth if sold now: bid minus the selling fee."""
        return quantity * bid * (1 - self.rate)


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_FLOOR) * step


def round_limit_price(price: Decimal, tick: Decimal, side: Side) -> Decimal:
    """Onto the tick grid, never in the trader's favour: buys round down, sells up."""
    if tick <= 0:
        return price
    mode = ROUND_FLOOR if side == Side.BUY else ROUND_CEILING
    return (price / tick).to_integral_value(rounding=mode) * tick


def check_filters(rules: SymbolRules, quantity: Decimal, price: Decimal) -> None:
    if quantity <= 0:
        raise OrderRejected("quantity is zero after rounding to the exchange's step size "
                            f"({rules.step_size.normalize()} {rules.base_asset})")
    if quantity < rules.min_qty:
        raise OrderRejected(f"quantity {quantity.normalize()} is below the minimum "
                            f"{rules.min_qty.normalize()} {rules.base_asset}")
    if quantity * price < rules.min_notional:
        raise OrderRejected(f"order value {quantity * price:.2f} {rules.quote_asset} is below the "
                            f"exchange minimum of {rules.min_notional.normalize()} {rules.quote_asset}")
