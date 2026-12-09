"""Inbound adapter: exposes the MarketFeed port over gRPC (market.proto).
The only module that knows about protobuf; it translates domain <-> wire."""
import grpc

import market_pb2
import market_pb2_grpc
from neontape.domain.model import NoDataYet, Trade, UnknownSymbol
from neontape.ports.inbound import MarketFeed


def to_proto(t: Trade) -> market_pb2.Trade:
    return market_pb2.Trade(
        symbol=t.symbol,
        price=float(t.price),        # wire format is still double (see market.proto)
        quantity=float(t.quantity),
        timestamp_ms=t.timestamp_ms,
    )


class GrpcMarketFeed(market_pb2_grpc.MarketFeedServicer):
    def __init__(self, feed: MarketFeed):
        self._feed = feed

    async def GetPrice(self, request, context):
        try:
            return to_proto(self._feed.latest(request.symbol))
        except UnknownSymbol as e:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(e))
        except NoDataYet as e:
            await context.abort(grpc.StatusCode.NOT_FOUND, str(e))

    async def StreamTrades(self, request, context):
        try:
            trades = self._feed.stream(request.symbols)
        except UnknownSymbol as e:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(e))
        async for t in trades:
            yield to_proto(t)


async def start_grpc_server(feed: MarketFeed, host: str, port: int) -> grpc.aio.Server:
    server = grpc.aio.server()
    market_pb2_grpc.add_MarketFeedServicer_to_server(GrpcMarketFeed(feed), server)
    server.add_insecure_port(f"{host}:{port}")
    await server.start()
    return server
