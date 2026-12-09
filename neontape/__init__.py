"""
NeonTape: market-data relay, hexagonal (ports & adapters) layout.

    outbound adapters             core                    inbound adapters
  (where trades come from)                              (who asks for trades)

  BinanceTradeSource  ─┐                             ┌─  GrpcMarketFeed  ◀── bot, council, backtester
                       ├─▶ TradeSource ─▶ PriceHub ─▶ MarketFeed
  MockTradeSource     ─┘     (port)     (application)   (port)

  domain/       Trade + domain errors. Pure Python, no I/O.
  ports/        Protocols the core depends on (outbound) and offers (inbound).
  application/  PriceHub: latest price per symbol + fan-out to subscribers.
  adapters/     Everything that talks to the outside world (Binance, gRPC, mock).
  __main__.py   Composition root: the only place adapters are chosen and wired.

Rule: imports point inward. domain imports nothing; application imports
domain + ports; adapters import the core. Nothing in the core imports grpc
or websockets.
"""
