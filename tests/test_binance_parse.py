import unittest
from decimal import Decimal

from neontape.adapters.outbound.binance import parse_trade


class ParseTradeTest(unittest.TestCase):
    def test_parses_combined_stream_message(self):
        raw = ('{"stream":"btcusdt@trade","data":{"e":"trade","E":1,"s":"BTCUSDT","t":42,'
               '"p":"91234.56000000","q":"0.00100000","T":1733700000000,"m":true,"M":true}}')
        t = parse_trade(raw)
        self.assertEqual(t.symbol, "BTCUSDT")
        self.assertEqual(t.price, Decimal("91234.56"))
        self.assertEqual(t.quantity, Decimal("0.001"))
        self.assertEqual(t.timestamp_ms, 1733700000000)
