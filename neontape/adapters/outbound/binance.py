"""Outbound adapter: Binance combined trade WebSocket (free, no API key)."""
import asyncio
import json
import logging
from collections.abc import Sequence
from decimal import Decimal

from neontape.domain.model import Trade
from neontape.ports.outbound import TradeSink

log = logging.getLogger(__name__)

DEFAULT_URL = "wss://stream.binance.com:9443"   # US IPs get HTTP 451: use wss://stream.binance.us:9443


def parse_trade(raw: str | bytes) -> Trade:
    """Binance combined-stream message -> domain Trade."""
    d = json.loads(raw)["data"]   # combined stream wraps the payload in "data"
    return Trade(
        symbol=d["s"],
        price=Decimal(d["p"]),
        quantity=Decimal(d["q"]),
        timestamp_ms=int(d["T"]),
    )


class BinanceTradeSource:
    def __init__(self, base_url: str = DEFAULT_URL, retry_delay: float = 3.0):
        self._base_url = base_url.rstrip("/")
        self._retry_delay = retry_delay

    async def run(self, symbols: Sequence[str], sink: TradeSink) -> None:
        import websockets   # imported here so mock mode and tests don't need it

        streams = "/".join(f"{s.lower()}@trade" for s in symbols)
        url = f"{self._base_url}/stream?streams={streams}"
        while True:
            try:
                async with websockets.connect(url) as ws:
                    log.info("connected to Binance (%s)", ", ".join(symbols))
                    async for raw in ws:
                        sink(parse_trade(raw))
            except Exception as e:   # CancelledError is not an Exception, so shutdown still works
                log.warning("Binance connection lost (%s), retrying in %.0fs", e, self._retry_delay)
                await asyncio.sleep(self._retry_delay)
