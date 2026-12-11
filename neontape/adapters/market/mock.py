"""Mock market: random-walk prices for running without internet (--mock).

Produces the same events as the Binance adapters: trades, quotes with a small
spread, and 1m candles built from the mock trades.
"""
import asyncio
import random
import time
from collections.abc import Sequence
from decimal import Decimal

from neontape.domain.market import Candle, FeedStatus, Quote, SymbolRules, Trade, interval_ms
from neontape.ports.outbound import MarketEventSink

START_PRICES = {"BTCUSDT": 50_000.0, "ETHUSDT": 1_500.0, "SOLUSDT": 90.0, "XRPUSDT": 1.2, "BNBUSDT": 600.0}
# Mock ranking by volume, including coins the filters must drop (stablecoins, a tokenized stock).
MOCK_RANKING = ["USDC", "BTC", "ETH", "SOL", "XRP", "USD1", "NVDAB", "BNB", "DOGE", "ADA", "TRX",
                "LINK", "AVAX", "SUI", "LTC", "DOT"]
MOCK_TAGS = {"USDC": frozenset({"stablecoin"}), "USD1": frozenset({"stablecoin"}), "NVDAB": frozenset({"bStocks"})}
MOCK_NAMES = {"BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "XRP": "XRP", "BNB": "BNB", "DOGE": "Dogecoin",
              "ADA": "Cardano", "TRX": "TRON", "LINK": "Chainlink", "AVAX": "Avalanche", "SUI": "Sui",
              "LTC": "Litecoin", "DOT": "Polkadot", "USDC": "USD Coin"}
MINUTE_MS = 60_000


def _d(x: float, places: int = 2) -> Decimal:
    return Decimal(f"{x:.{places}f}")


class MockMarketFeed:
    def __init__(self, tick_seconds: float = 0.5, spread_bps: float = 1.0, seed: int | None = None):
        self._tick = tick_seconds
        self._spread = spread_bps / 10_000
        self._rng = random.Random(seed)
        self._prices: dict[str, float] = {}

    def _price(self, symbol: str) -> float:
        return self._prices.setdefault(symbol, START_PRICES.get(symbol, 100.0))

    def _walk(self, price: float, minutes: float = 1) -> float:
        return price * (1 + self._rng.gauss(0, 0.0003 * minutes ** 0.5))

    async def recent_candles(self, symbol: str, limit: int, interval: str = "1m") -> list[Candle]:
        """Synthetic history that ends at the current mock price."""
        now = int(time.time() * 1000)
        step = interval_ms(interval)
        current_open = now // step * step
        close = self._price(symbol)
        candles: list[Candle] = []
        for i in range(1, limit + 1):                   # walk backwards in time
            open_ = self._walk(close, step / MINUTE_MS)
            hi, lo = max(open_, close) * 1.0002, min(open_, close) * 0.9998
            start = current_open - i * step
            candles.append(Candle(symbol, interval, start, start + step - 1, _d(open_), _d(hi), _d(lo),
                                  _d(close), _d(self._rng.uniform(5, 50), 4), closed=True))
            close = open_
        return candles[::-1]

    async def stream(self, symbols: Sequence[str], sink: MarketEventSink) -> None:
        sink(FeedStatus(True, "mock feed", int(time.time() * 1000)))
        candles: dict[str, Candle] = {}
        trade_id = 0
        while True:
            now = int(time.time() * 1000)
            bucket = now // MINUTE_MS * MINUTE_MS
            for s in symbols:
                price = self._prices[s] = self._walk(self._price(s))
                qty = self._rng.uniform(0.001, 0.5)
                trade_id += 1
                sink(Trade(s, trade_id, _d(price), _d(qty, 5), now, self._rng.random() < 0.5))
                half = price * self._spread / 2
                sink(Quote(s, _d(price - half), _d(self._rng.uniform(0.1, 3), 5),
                           _d(price + half), _d(self._rng.uniform(0.1, 3), 5), now))
                c = candles.get(s)
                if c is not None and c.open_time_ms != bucket:
                    sink(Candle(c.symbol, c.interval, c.open_time_ms, c.close_time_ms, c.open, c.high,
                                c.low, c.close, c.volume, closed=True))
                    c = None
                p = _d(price)
                if c is None:
                    c = Candle(s, "1m", bucket, bucket + MINUTE_MS - 1, p, p, p, p, Decimal(0), closed=False)
                c = Candle(s, "1m", c.open_time_ms, c.close_time_ms, c.open, max(c.high, p), min(c.low, p),
                           p, c.volume + _d(qty, 5), closed=False)
                candles[s] = c
                sink(c)
            await asyncio.sleep(self._tick)


class MockExchangeRules:
    def __init__(self, quote_asset: str = "USDT"):
        self._quote = quote_asset

    async def quote_volumes_24h(self, quote_asset: str) -> dict[str, Decimal]:
        return {b + quote_asset: Decimal(2_000_000_000 // (i + 1)) for i, b in enumerate(MOCK_RANKING)}

    async def asset_tags(self) -> dict[str, frozenset[str]]:
        return dict(MOCK_TAGS)

    async def asset_names(self) -> dict[str, str]:
        return dict(MOCK_NAMES)

    async def rules(self, symbols: Sequence[str]) -> dict[str, SymbolRules]:
        return {s: SymbolRules(s, s.removesuffix(self._quote), self._quote, True,
                               tick_size=Decimal("0.01"), step_size=Decimal("0.00001"),
                               min_qty=Decimal("0.00001"), min_notional=Decimal("5"))
                for s in symbols}


class MockCoinList:
    async def ranked_coins(self, limit: int) -> list[str]:
        return MOCK_RANKING[:limit]


class MockMarket:
    def __init__(self, quote_asset: str = "USDT"):
        self.feed = MockMarketFeed()
        self.rules = MockExchangeRules(quote_asset)
        self.coin_list = MockCoinList()

    async def aclose(self) -> None:
        pass
