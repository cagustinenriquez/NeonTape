"""PriceHub: the core use case. Keeps the latest trade per symbol and fans out
new trades to subscribers. Implements the MarketFeed port; its publish() method
is the TradeSink handed to whichever TradeSource is plugged in."""
import asyncio
from collections.abc import AsyncIterator, Iterable

from neontape.domain.model import NoDataYet, Trade, UnknownSymbol, normalize_symbol


class PriceHub:
    def __init__(self, symbols: Iterable[str], max_queue: int = 1000):
        self._symbols = frozenset(normalize_symbol(s) for s in symbols)
        if not self._symbols:
            raise ValueError("PriceHub needs at least one symbol")
        self._latest: dict[str, Trade] = {}
        # Subscribers are indexed per symbol, so a client only queues trades it
        # asked for (a BTC burst can't push out an ETH-only client's trades).
        self._subs: dict[str, set[asyncio.Queue[Trade]]] = {s: set() for s in self._symbols}
        self._max_queue = max_queue

    # --- TradeSink (called by the outbound adapter) -----------------------
    def publish(self, trade: Trade) -> None:
        if trade.symbol not in self._symbols:
            return
        self._latest[trade.symbol] = trade
        for q in self._subs[trade.symbol]:
            try:
                q.put_nowait(trade)
            except asyncio.QueueFull:
                pass  # slow client: drop rather than block everyone

    # --- MarketFeed port (called by inbound adapters) ----------------------
    def tracked_symbols(self) -> frozenset[str]:
        return self._symbols

    def latest(self, symbol: str) -> Trade:
        (s,) = self._resolve([symbol])
        trade = self._latest.get(s)
        if trade is None:
            raise NoDataYet(s)
        return trade

    def stream(self, symbols: Iterable[str]) -> AsyncIterator[Trade]:
        wanted = self._resolve(symbols)   # validate eagerly, not on first iteration
        return self._stream(wanted)

    # --- internals ----------------------------------------------------------
    def _resolve(self, symbols: Iterable[str]) -> frozenset[str]:
        wanted = frozenset(normalize_symbol(s) for s in symbols) or self._symbols
        unknown = wanted - self._symbols
        if unknown:
            raise UnknownSymbol(unknown)
        return wanted

    async def _stream(self, wanted: frozenset[str]) -> AsyncIterator[Trade]:
        q: asyncio.Queue[Trade] = asyncio.Queue(maxsize=self._max_queue)
        for s in wanted:
            self._subs[s].add(q)
        try:
            while True:
                yield await q.get()
        finally:   # client disconnected / iteration cancelled
            for s in wanted:
                self._subs[s].discard(q)
