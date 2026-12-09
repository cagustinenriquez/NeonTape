"""MarketState: the latest view of the market for each tracked symbol.

Filled by MarketDataService; read by the decision cycle, exit watcher and UIs
in later milestones. Pure in-memory logic, no I/O.
"""
from collections import deque
from collections.abc import Iterable

from neontape.domain.market import Candle, FeedStatus, MarketEvent, Quote, Trade


class MarketState:
    def __init__(self, symbols: Iterable[str], max_candles: int = 1440):
        self.symbols: tuple[str, ...] = tuple(symbols)
        self._max_candles = max_candles
        self._trades: dict[str, Trade] = {}
        self._quotes: dict[str, Quote] = {}
        self._closed: dict[str, deque[Candle]] = {s: deque(maxlen=max_candles) for s in self.symbols}
        self._open: dict[str, Candle] = {}
        self.connected = False
        self.status_detail = "not started"
        self.disconnects = 0
        self.last_event_ms: dict[str, int] = {}

    # --- which symbols are tracked -----------------------------------------
    def track(self, symbols: Iterable[str]) -> None:
        added = [s for s in symbols if s not in self._closed]
        for s in added:
            self._closed[s] = deque(maxlen=self._max_candles)
        self.symbols = self.symbols + tuple(added)

    def untrack(self, symbols: Iterable[str]) -> None:
        gone = set(symbols)
        self.symbols = tuple(s for s in self.symbols if s not in gone)
        for s in gone:
            for store in (self._closed, self._open, self._trades, self._quotes, self.last_event_ms):
                store.pop(s, None)

    def mark_restarting(self, detail: str) -> None:
        """The feed is being restarted on purpose (not counted as a disconnect)."""
        self.connected = False
        self.status_detail = detail

    # --- writing ----------------------------------------------------------
    def apply(self, event: MarketEvent) -> None:
        match event:
            case FeedStatus():
                if self.connected and not event.connected:
                    self.disconnects += 1
                self.connected = event.connected
                self.status_detail = event.detail
            case Trade() if event.symbol in self._closed:
                self._trades[event.symbol] = event
                self.last_event_ms[event.symbol] = event.time_ms
            case Quote() if event.symbol in self._closed:
                self._quotes[event.symbol] = event
                self.last_event_ms[event.symbol] = event.time_ms
            case Candle() if event.symbol in self._closed:
                self._add_candle(event)

    def merge_candles(self, symbol: str, candles: Iterable[Candle]) -> None:
        """Merge candles fetched from history (warm-up or backfill after a
        reconnect), dropping duplicates and keeping time order."""
        if symbol not in self._closed:
            return
        by_time = {c.open_time_ms: c for c in self._closed[symbol]}
        for c in candles:
            if c.closed:
                by_time[c.open_time_ms] = c
            else:
                self._set_open(c)
        merged = sorted(by_time.values(), key=lambda c: c.open_time_ms)[-self._max_candles:]
        self._closed[symbol] = deque(merged, maxlen=self._max_candles)
        self._drop_stale_open(symbol)

    def _add_candle(self, c: Candle) -> None:
        if not c.closed:
            self._set_open(c)
            return
        closed = self._closed[c.symbol]
        if closed and c.open_time_ms <= closed[-1].open_time_ms:
            if c.open_time_ms == closed[-1].open_time_ms:
                closed[-1] = c          # a correction of the newest candle
            else:
                self.merge_candles(c.symbol, [c])
        else:
            closed.append(c)
        self._drop_stale_open(c.symbol)

    def _set_open(self, c: Candle) -> None:
        current = self._open.get(c.symbol)
        if current is None or c.open_time_ms >= current.open_time_ms:
            self._open[c.symbol] = c
        self._drop_stale_open(c.symbol)

    def _drop_stale_open(self, symbol: str) -> None:
        current, closed = self._open.get(symbol), self._closed[symbol]
        if current is not None and closed and current.open_time_ms <= closed[-1].open_time_ms:
            del self._open[symbol]

    # --- reading ----------------------------------------------------------
    def last_trade(self, symbol: str) -> Trade | None:
        return self._trades.get(symbol)

    def quote(self, symbol: str) -> Quote | None:
        return self._quotes.get(symbol)

    def candles(self, symbol: str) -> list[Candle]:
        """Closed 1m candles, oldest first."""
        return list(self._closed.get(symbol, ()))

    def open_candle(self, symbol: str) -> Candle | None:
        return self._open.get(symbol)

    def last_closed_ms(self, symbol: str) -> int | None:
        closed = self._closed.get(symbol)
        return closed[-1].close_time_ms if closed else None
