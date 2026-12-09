"""Domain model: what a trade is and what can go wrong. No I/O, no frameworks."""
from dataclasses import dataclass
from decimal import Decimal


def normalize_symbol(symbol: str) -> str:
    return symbol.strip().upper()


@dataclass(frozen=True, slots=True)
class Trade:
    symbol: str
    price: Decimal          # Decimal, not float: Binance sends exact decimal strings
    quantity: Decimal
    timestamp_ms: int       # exchange trade time


class FeedError(Exception):
    """Base class for errors the core reports to inbound adapters."""


class UnknownSymbol(FeedError):
    def __init__(self, symbols: set[str] | frozenset[str]):
        self.symbols = sorted(symbols)
        super().__init__(f"symbol(s) not tracked by this feed: {', '.join(self.symbols)}")


class NoDataYet(FeedError):
    def __init__(self, symbol: str):
        self.symbol = symbol
        super().__init__(f"no trades received yet for {symbol}")
