"""MarketDataService: keeps MarketState filled.

  prepare(): check every symbol exists and is trading, load candle history
  run():     stream live data; after a reconnect, backfill the candles missed
             while disconnected so indicators never see a gap
"""
import asyncio
import logging

from neontape.application.market_state import MarketState
from neontape.domain.market import FeedStatus, MarketError, MarketEvent, SymbolRules
from neontape.ports.outbound import ExchangeRulesProvider, MarketDataFeed

log = logging.getLogger(__name__)

MAX_BACKFILL = 1000     # Binance's limit for one klines request


class MarketDataService:
    def __init__(self, feed: MarketDataFeed, rules: ExchangeRulesProvider, state: MarketState,
                 warmup_candles: int = 240):
        self._feed = feed
        self._rules = rules
        self._state = state
        self._warmup = warmup_candles
        self._ever_connected = False
        self._backfills: set[asyncio.Task[None]] = set()
        self.symbol_rules: dict[str, SymbolRules] = {}

    async def prepare(self) -> dict[str, SymbolRules]:
        rules = await self._rules.rules(self._state.symbols)
        halted = sorted(s for s, r in rules.items() if not r.trading)
        if halted:
            raise MarketError(f"not currently trading on the exchange: {', '.join(halted)}")
        self.symbol_rules = rules
        for symbol in self._state.symbols:
            self._state.merge_candles(symbol, await self._feed.recent_candles(symbol, self._warmup))
        return rules

    async def run(self) -> None:
        await self._feed.stream(self._state.symbols, self._on_event)

    def _on_event(self, event: MarketEvent) -> None:
        was_connected = self._state.connected
        self._state.apply(event)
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
                log.info("backfilled %s with the last %d candles after reconnect", symbol, limit)
            except MarketError as e:
                log.warning("could not backfill %s after reconnect: %s", symbol, e)
