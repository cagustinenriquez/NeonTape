"""
Example gRPC client: gets the latest price, then streams live trades.

Run (with server.py running):
  python client.py BTCUSDT ETHUSDT
"""
import asyncio
import sys

import grpc

import market_pb2
import market_pb2_grpc


async def main(symbols):
    async with grpc.aio.insecure_channel("localhost:50051") as channel:
        stub = market_pb2_grpc.MarketFeedStub(channel)

        await asyncio.sleep(1)  # give the server a moment to receive first trades
        last = await stub.GetPrice(market_pb2.PriceRequest(symbol=symbols[0]))
        print(f"latest {last.symbol}: {last.price}")

        # Server streaming: trades arrive as they happen
        async for t in stub.StreamTrades(market_pb2.StreamRequest(symbols=symbols)):
            print(f"{t.timestamp_ms}  {t.symbol:8}  {t.price:>12.2f}  qty {t.quantity}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or ["BTCUSDT"]))