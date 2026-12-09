import asyncio
import unittest
from decimal import Decimal

from neontape.application.price_hub import PriceHub
from neontape.domain.model import NoDataYet, Trade, UnknownSymbol


def trade(symbol: str, price: str = "1") -> Trade:
    return Trade(symbol, Decimal(price), Decimal("0.1"), 0)


class PriceHubTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hub = PriceHub(["btcusdt", "ETHUSDT"], max_queue=2)

    def test_latest_normalizes_and_returns_last_trade(self):
        self.hub.publish(trade("BTCUSDT", "1"))
        self.hub.publish(trade("BTCUSDT", "2"))
        self.assertEqual(self.hub.latest(" btcusdt ").price, Decimal("2"))

    def test_latest_errors(self):
        with self.assertRaises(NoDataYet):
            self.hub.latest("ETHUSDT")
        with self.assertRaises(UnknownSymbol):
            self.hub.latest("SOLUSDT")

    def test_stream_rejects_unknown_symbol_eagerly(self):
        with self.assertRaises(UnknownSymbol):
            self.hub.stream(["BTCUSDT", "SOLUSDT"])

    async def _first(self, it, publish):
        nxt = asyncio.ensure_future(anext(it))
        await asyncio.sleep(0)          # let the stream subscribe
        publish()
        return await asyncio.wait_for(nxt, 1)

    async def test_stream_filters_by_symbol(self):
        it = self.hub.stream(["ETHUSDT"])
        got = await self._first(it, lambda: (self.hub.publish(trade("BTCUSDT")),
                                             self.hub.publish(trade("ETHUSDT", "3"))))
        self.assertEqual((got.symbol, got.price), ("ETHUSDT", Decimal("3")))
        await it.aclose()

    async def test_empty_symbols_means_all(self):
        it = self.hub.stream([])
        got = await self._first(it, lambda: self.hub.publish(trade("BTCUSDT")))
        self.assertEqual(got.symbol, "BTCUSDT")
        await it.aclose()

    async def test_slow_client_drops_and_unsubscribes_on_close(self):
        it = self.hub.stream(["BTCUSDT"])
        await self._first(it, lambda: [self.hub.publish(trade("BTCUSDT", str(i))) for i in range(5)])
        # max_queue=2: first trade consumed, next 2 queued, rest dropped
        self.assertEqual((await anext(it)).price, Decimal("1"))
        self.assertEqual((await anext(it)).price, Decimal("2"))
        await it.aclose()
        self.assertEqual(self.hub._subs["BTCUSDT"], set())

    def test_ignores_untracked_symbol(self):
        self.hub.publish(trade("SOLUSDT"))
        with self.assertRaises(UnknownSymbol):
            self.hub.latest("SOLUSDT")
