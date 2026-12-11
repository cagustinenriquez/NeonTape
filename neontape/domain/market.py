"""Market data as the core sees it (DESIGN.md 9.1). Prices and sizes are Decimal.

The live stream carries only 1-minute candles (D15). Longer candles for the AI
snapshot are fetched from history when a review runs (D24).
"""
from dataclasses import dataclass
from decimal import Decimal
from typing import TypeAlias

_UNIT_MS = {"m": 60_000, "h": 3_600_000, "d": 86_400_000}


BINANCE_INTERVALS = ("1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d")


def interval_ms(interval: str) -> int:
    """Length of a Binance candle interval such as "15m", "1h" or "1d"."""
    return int(interval[:-1]) * _UNIT_MS[interval[-1]]


@dataclass(frozen=True, slots=True)
class Trade:
    symbol: str
    trade_id: int
    price: Decimal
    quantity: Decimal
    time_ms: int                # exchange trade time
    buyer_is_maker: bool


@dataclass(frozen=True, slots=True)
class Quote:
    """Best bid and ask. Binance's spot bookTicker carries no exchange
    timestamp, so time_ms is when the quote was received."""
    symbol: str
    bid: Decimal
    bid_qty: Decimal
    ask: Decimal
    ask_qty: Decimal
    time_ms: int

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / 2

    @property
    def spread_bps(self) -> Decimal:
        mid = self.mid
        return (self.ask - self.bid) / mid * 10_000 if mid else Decimal(0)


@dataclass(frozen=True, slots=True)
class Candle:
    symbol: str
    interval: str               # "1m"
    open_time_ms: int
    close_time_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    closed: bool                # False while the minute is still running


@dataclass(frozen=True, slots=True)
class FeedStatus:
    """Sent by a feed when its connection goes up or down."""
    connected: bool
    detail: str
    time_ms: int


MarketEvent: TypeAlias = Trade | Quote | Candle | FeedStatus


@dataclass(frozen=True, slots=True)
class SymbolRules:
    """Exchange filters for one symbol (Binance exchangeInfo)."""
    symbol: str
    base_asset: str
    quote_asset: str
    trading: bool
    tick_size: Decimal          # price step
    step_size: Decimal          # quantity step
    min_qty: Decimal
    min_notional: Decimal       # minimum order value in the quote asset


class MarketError(Exception):
    """Market data can't be used: exchange unreachable, bad symbols, etc."""


class UnknownSymbols(MarketError):
    def __init__(self, symbols: list[str]):
        self.symbols = sorted(symbols)
        super().__init__(f"the exchange does not list: {', '.join(self.symbols)}")
