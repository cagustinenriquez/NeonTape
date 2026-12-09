"""Composition root: picks the adapters and wires them to the core.

  python -m neontape                  # real Binance data
  python -m neontape --mock           # fake prices, no internet needed
  python -m neontape --symbols BTCUSDT SOLUSDT --host 0.0.0.0
"""
import argparse
import asyncio
import logging

from neontape.application.price_hub import PriceHub
from neontape.ports.outbound import TradeSource

log = logging.getLogger("neontape")

DEFAULT_SYMBOLS = ["BTCUSDT", "ETHUSDT"]


def build_source(mock: bool) -> TradeSource:
    if mock:
        from neontape.adapters.outbound.mock import MockTradeSource
        return MockTradeSource()
    from neontape.adapters.outbound.binance import BinanceTradeSource
    return BinanceTradeSource()


async def run(symbols: list[str], mock: bool, host: str, port: int) -> None:
    from neontape.adapters.inbound.grpc_server import start_grpc_server

    hub = PriceHub(symbols)
    source = build_source(mock)
    server = await start_grpc_server(hub, host, port)
    log.info("gRPC MarketFeed on %s:%d (%s data: %s)", host, port,
             "mock" if mock else "Binance", ", ".join(sorted(hub.tracked_symbols())))

    # Keep references to both tasks and stop if either ends, so a dead
    # ingest task fails loudly instead of leaving a silent, stale feed.
    ingest = asyncio.create_task(source.run(sorted(hub.tracked_symbols()), hub.publish), name="ingest")
    serving = asyncio.create_task(server.wait_for_termination(), name="grpc")
    try:
        done, _ = await asyncio.wait({ingest, serving}, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            t.result()   # re-raise the error, if any
        if ingest in done:
            raise RuntimeError("trade source stopped unexpectedly")
    finally:
        ingest.cancel()
        await server.stop(grace=1)


def main() -> None:
    p = argparse.ArgumentParser(prog="neontape")
    p.add_argument("--mock", action="store_true", help="fake prices, no internet needed")
    p.add_argument("--symbols", nargs="+", default=DEFAULT_SYMBOLS)
    p.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to accept remote clients")
    p.add_argument("--port", type=int, default=50051)
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(run(a.symbols, a.mock, a.host, a.port))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
