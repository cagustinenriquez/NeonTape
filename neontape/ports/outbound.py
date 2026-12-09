"""Driven ports: what the core needs from the outside world (DESIGN.md 9.2).
Changing a Protocol here is a design change: record it in DESIGN.md."""
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Protocol

from neontape.domain.market import Candle, MarketEvent, SymbolRules

MarketEventSink = Callable[[MarketEvent], None]


class MarketDataFeed(Protocol):
    async def stream(self, symbols: Sequence[str], sink: MarketEventSink) -> None:
        """Push live trades, quotes and 1m candles for `symbols` into `sink`
        until cancelled. Reconnects by itself and reports every connection
        change as a FeedStatus event. Returning or raising means the feed is dead."""
        ...

    async def recent_candles(self, symbol: str, limit: int) -> list[Candle]:
        """The last `limit` 1m candles, oldest first; the newest may still be open.
        Raises MarketError if they can't be fetched."""
        ...


class ExchangeRulesProvider(Protocol):
    async def rules(self, symbols: Sequence[str]) -> dict[str, SymbolRules]:
        """Filters for each symbol. Raises UnknownSymbols for symbols the
        exchange doesn't list, MarketError if the exchange can't be reached."""
        ...

    async def quote_volumes_24h(self, quote_asset: str) -> dict[str, Decimal]:
        """24h traded volume, in the quote asset, of every symbol quoted in it."""
        ...

    async def asset_tags(self) -> dict[str, frozenset[str]]:
        """Exchange tags per base asset (e.g. "stablecoin", "bStocks").
        Best effort: returns {} if the exchange doesn't provide them."""
        ...


class CoinListProvider(Protocol):
    async def ranked_coins(self, limit: int) -> list[str]:
        """Up to `limit` base assets ("BTC", "ETH", ...), best first.
        Raises MarketError if the list can't be fetched."""
        ...


class Clock(Protocol):
    def now_ms(self) -> int: ...

    async def sleep(self, seconds: float) -> None: ...
