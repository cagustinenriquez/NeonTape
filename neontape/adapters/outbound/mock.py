"""Outbound adapter: random-walk prices, for running without internet."""
import asyncio
import random
import time
from collections.abc import Sequence
from decimal import Decimal

from neontape.domain.model import Trade
from neontape.ports.outbound import TradeSink

START_PRICES = {"BTCUSDT": 90000.0, "ETHUSDT": 3000.0}


class MockTradeSource:
    def __init__(self, interval: float = 0.2, seed: int | None = None):
        self._interval = interval
        self._rng = random.Random(seed)

    async def run(self, symbols: Sequence[str], sink: TradeSink) -> None:
        prices = {s: START_PRICES.get(s, 100.0) for s in symbols}
        while True:
            for s in prices:
                prices[s] *= 1 + self._rng.uniform(-0.001, 0.001)
                sink(Trade(
                    symbol=s,
                    price=Decimal(f"{prices[s]:.2f}"),
                    quantity=Decimal(f"{self._rng.uniform(0.001, 1):.4f}"),
                    timestamp_ms=int(time.time() * 1000),
                ))
            await asyncio.sleep(self._interval)
