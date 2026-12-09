"""MarketDataService: keeps MarketState filled for a set of symbols that can
change while running (when the universe is refreshed).

  set_symbols(): track new symbols (loading their candle history), drop old
                 ones, and restart the live stream with the new set
  run():         stream live data; after a reconnect, backfill the candles
                 missed while disconnected so indicators never see a gap
"""
import asyncio
import logging
from collections.abc import Callable, Iterable

from neontape.application.market_state import MarketState
from neontape.domain.market import FeedStatus, MarketError, MarketEvent, SymbolRules
from neontape.ports.outbound import MarketDataFeed

log = logging.getLogger(__name__)

MAX_BACKFILL = 1000     # Binance's limit for one klines request


class MarketDataService:
    def __init__(self, feed: MarketDataFeed, state: MarketState, warmup_candles: int = 240):
        self._feed = feed
        self._state = state
        self._warmup = warmup_candles
        self._ever_connected = False
        self._changed = asyncio.Event()
        self._backfills: set[asyncio.Task[None]] = set()
        self.symbol_rules: dict[str, SymbolRules] = {}
        self.listeners: list[Callable[[MarketEvent], None]] = []   # e.g. the broker's fill check

    async def set_symbols(self, symbols: Iterable[str], rules: dict[str, SymbolRules]) -> None:
        wanted = list(dict.fromkeys(symbols))
        current = set(self._state.symbols)
        added = [s for s in wanted if s not in current]
        removed = [s for s in self._state.symbols if s not in set(wanted)]
        if not added and not removed:
            return
        for s in added:     # load history before the symbol goes live
            candles = await self._feed.recent_candles(s, self._warmup)
            self._state.track([s])
            self._state.merge_candles(s, candles)
        self._state.untrack(removed)
        self.symbol_rules = {s: rules.get(s) or self.symbol_rules[s] for s in self._state.symbols}
        self._changed.set()
        if added or removed:
            log.info("tracking %d coins (+%s -%s)", len(self._state.symbols),
                     ",".join(added) or "none", ",".join(removed) or "none")

    async def run(self) -> None:
        """Stream until cancelled; restart the stream whenever the symbols change."""
        while True:
            self._changed.clear()
            if not self._state.symbols:
                await self._changed.wait()
                continue
            stream = asyncio.create_task(self._feed.stream(self._state.symbols, self._on_event))
            changed = asyncio.create_task(self._changed.wait())
            try:
                done, _ = await asyncio.wait({stream, changed}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for t in (stream, changed):
                    t.cancel()
                await asyncio.gather(stream, changed, return_exceptions=True)
            if stream in done:
                stream.result()
                raise MarketError("the market feed stopped unexpectedly")
            self._state.mark_restarting("restarting stream with the new coin list")

    def _on_event(self, event: MarketEvent) -> None:
        was_connected = self._state.connected
        self._state.apply(event)
        for listener in self.listeners:
            listener(event)
        if isinstance(event, FeedStatus) and event.connected:
            if self._ever_connected and not was_connected:
                task = asyncio.get_running_loop().create_task(self._backfill(event.time_ms))
                self._backfills.add(task)
                task.add_done_callback(self._backfills.discard)
            self._ever_connected = True

    async def _backfill(self, now_ms: int) -> None:
        for symbol in self._state.symbols:
            last = self._state.last_closed_ms(symbol)
            missed = (now_ms - last) // 60_000 + 2 if last is not None else self._warmup
            limit = max(2, min(MAX_BACKFILL, missed))
            try:
                self._state.merge_candles(symbol, await self._feed.recent_candles(symbol, limit))
                if limit > 2:
                    log.info("backfilled %s with the last %d candles after reconnect", symbol, limit)
            except MarketError as e:
                log.warning("could not backfill %s after reconnect: %s", symbol, e)
