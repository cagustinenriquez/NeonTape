"""
gRPC price feed: connects to Binance's WebSocket (free, no API key)
and re-publishes trades to your own services over gRPC.

  Binance WebSocket  -->  this server  -->  gRPC clients (bot, council, ...)

Setup:
  pip install grpcio grpcio-tools websockets
  python -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. market.proto
Run:
  python server.py                 # real Binance data
  python server.py --mock          # fake prices, no internet needed
"""
import argparse
import asyncio
import json
import random
import time

import grpc
import websockets

import market_pb2
import market_pb2_grpc

SYMBOLS = ["BTCUSDT", "ETHUSDT"]   # symbols to listen to on Binance


class PriceHub:
    """Keeps the latest trade per symbol and fans out new trades to subscribers."""

    def __init__(self):
        self.latest: dict[str, market_pb2.Trade] = {}
        self.subscribers: set[asyncio.Queue] = set()

    def publish(self, trade: market_pb2.Trade):
        self.latest[trade.symbol] = trade
        for q in list(self.subscribers):
            if q.qsize() < 1000:       # drop trades for very slow clients instead of blocking
                q.put_nowait(trade)

    def subscribe(self) -> asyncio.Queue:
        q = asyncio.Queue()
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        self.subscribers.discard(q)


async def binance_ingest(hub: PriceHub):
    """Read the Binance combined trade stream forever, reconnecting on errors."""
    streams = "/".join(f"{s.lower()}@trade" for s in SYMBOLS)
    url = f"wss://stream.binance.com:9443/stream?streams={streams}"
    while True:
        try:
            async with websockets.connect(url) as ws:
                print("connected to Binance")
                async for raw in ws:
                    d = json.loads(raw)["data"]   # combined stream wraps payload in "data"
                    hub.publish(market_pb2.Trade(
                        symbol=d["s"], price=float(d["p"]),
                        quantity=float(d["q"]), timestamp_ms=d["T"],
                    ))
        except Exception as e:
            print(f"Binance connection lost ({e}), retrying in 3s")
            await asyncio.sleep(3)


async def mock_ingest(hub: PriceHub):
    """Fake random-walk prices, for testing without internet."""
    prices = {"BTCUSDT": 90000.0, "ETHUSDT": 3000.0}
    while True:
        for s in prices:
            prices[s] *= 1 + random.uniform(-0.001, 0.001)
            hub.publish(market_pb2.Trade(
                symbol=s, price=round(prices[s], 2),
                quantity=round(random.uniform(0.001, 1), 4),
                timestamp_ms=int(time.time() * 1000),
            ))
        await asyncio.sleep(0.2)


class MarketFeedService(market_pb2_grpc.MarketFeedServicer):
    def __init__(self, hub: PriceHub):
        self.hub = hub

    async def GetPrice(self, request, context):
        trade = self.hub.latest.get(request.symbol.upper())
        if trade is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, "no data yet for that symbol")
        return trade

    async def StreamTrades(self, request, context):
        wanted = {s.upper() for s in request.symbols} or set(SYMBOLS)
        q = self.hub.subscribe()
        try:
            while True:
                trade = await q.get()
                if trade.symbol in wanted:
                    yield trade
        finally:
            self.hub.unsubscribe(q)   # client disconnected


async def main(mock: bool, port: int):
    hub = PriceHub()
    server = grpc.aio.server()
    market_pb2_grpc.add_MarketFeedServicer_to_server(MarketFeedService(hub), server)
    server.add_insecure_port(f"[::]:{port}")
    await server.start()
    print(f"gRPC MarketFeed listening on :{port} ({'mock' if mock else 'Binance'} data)")
    asyncio.create_task(mock_ingest(hub) if mock else binance_ingest(hub))
    await server.wait_for_termination()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mock", action="store_true")
    p.add_argument("--port", type=int, default=50051)
    a = p.parse_args()
    asyncio.run(main(a.mock, a.port))