"""Binance market-data adapters: public endpoints only, no API key (D1).

  BinanceMarketFeed      MarketDataFeed: one combined WebSocket stream with
                         <symbol>@trade, @bookTicker and @kline_1m; candle
                         history from REST /api/v3/klines
  BinanceExchangeRules   ExchangeRulesProvider: REST /api/v3/exchangeInfo,
                         24h volumes (/api/v3/ticker/24hr) and asset tags
  BinanceVolumeCoinList  CoinListProvider: coins ranked by 24h volume
  BinanceMarket          builds them for an endpoint and owns the HTTP client
"""
import asyncio
import json
import logging
import time
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import httpx
from websockets.asyncio.client import connect

from neontape.domain.market import (
    Candle, FeedStatus, MarketError, MarketEvent, Quote, SymbolRules, Trade, UnknownSymbols,
)
from neontape.domain.plan import Endpoint
from neontape.ports.outbound import MarketEventSink

log = logging.getLogger(__name__)

URLS: dict[Endpoint, tuple[str, str]] = {   # (REST, WebSocket)
    Endpoint.BINANCE: ("https://api.binance.com", "wss://stream.binance.com:9443"),
    Endpoint.BINANCE_US: ("https://api.binance.us", "wss://stream.binance.us:9443"),
}
INVALID_SYMBOL = -1121
# Public asset list used by binance.com's own website; the only public source of
# tags such as "stablecoin" and "bStocks". Not an official API: used best effort.
ASSET_LIST_SECONDS = 600
ASSET_TAGS_URL = "https://www.binance.com/bapi/asset/v2/public/asset/asset/get-all-asset"


def _now_ms() -> int:
    return int(time.time() * 1000)


# --- parsing (pure functions) -------------------------------------------------

def parse_stream_message(raw: str | bytes, received_ms: int) -> MarketEvent | None:
    """One combined-stream message -> domain event (None for anything else)."""
    msg = json.loads(raw)
    stream, d = msg.get("stream", ""), msg.get("data")
    if not isinstance(d, dict):
        return None
    if stream.endswith("@trade"):
        return Trade(symbol=d["s"], trade_id=int(d["t"]), price=Decimal(d["p"]),
                     quantity=Decimal(d["q"]), time_ms=int(d["T"]), buyer_is_maker=bool(d["m"]))
    if stream.endswith("@bookTicker"):
        return Quote(symbol=d["s"], bid=Decimal(d["b"]), bid_qty=Decimal(d["B"]),
                     ask=Decimal(d["a"]), ask_qty=Decimal(d["A"]), time_ms=received_ms)
    if "@kline_" in stream:
        k = d["k"]
        return Candle(symbol=k["s"], interval=k["i"], open_time_ms=int(k["t"]), close_time_ms=int(k["T"]),
                      open=Decimal(k["o"]), high=Decimal(k["h"]), low=Decimal(k["l"]),
                      close=Decimal(k["c"]), volume=Decimal(k["v"]), closed=bool(k["x"]))
    return None


def parse_kline_row(symbol: str, row: list[Any], now_ms: int, interval: str = "1m") -> Candle:
    close_time = int(row[6])
    return Candle(symbol=symbol, interval=interval, open_time_ms=int(row[0]), close_time_ms=close_time,
                  open=Decimal(row[1]), high=Decimal(row[2]), low=Decimal(row[3]),
                  close=Decimal(row[4]), volume=Decimal(row[5]), closed=close_time < now_ms)


def parse_symbol_rules(info: dict[str, Any]) -> SymbolRules:
    filters = {f["filterType"]: f for f in info.get("filters", [])}
    price, lot = filters.get("PRICE_FILTER", {}), filters.get("LOT_SIZE", {})
    notional = filters.get("NOTIONAL") or filters.get("MIN_NOTIONAL") or {}
    return SymbolRules(
        symbol=info["symbol"], base_asset=info["baseAsset"], quote_asset=info["quoteAsset"],
        trading=info.get("status") == "TRADING",
        tick_size=Decimal(price.get("tickSize", "0")), step_size=Decimal(lot.get("stepSize", "0")),
        min_qty=Decimal(lot.get("minQty", "0")), min_notional=Decimal(notional.get("minNotional", "0")),
    )


# --- adapters -----------------------------------------------------------------

class _Rest:
    def __init__(self, http: httpx.AsyncClient):
        self._http = http

    async def get(self, path: str, params: dict[str, Any]) -> Any:
        try:
            r = await self._http.get(path, params=params)
        except httpx.HTTPError as e:
            raise MarketError(f"cannot reach {self._http.base_url}: {e!r}") from None
        if r.status_code == 451:
            raise MarketError("Binance.com refuses this location (HTTP 451); set endpoint = \"binance_us\"")
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else None
        if r.status_code == 400 and isinstance(body, dict) and body.get("code") == INVALID_SYMBOL:
            raise UnknownSymbols([str(params.get("symbol", params.get("symbols", "?")))])
        if r.status_code != 200 or body is None:
            raise MarketError(f"{path} failed: HTTP {r.status_code} {r.text[:200]}")
        return body


class BinanceExchangeRules:
    def __init__(self, rest: _Rest, tags_url: str | None):
        self._rest = rest
        self._tags_url = tags_url
        self._volumes: tuple[float, str, dict[str, Decimal]] | None = None
        self._assets: tuple[float, list[dict[str, Any]]] | None = None

    async def quote_volumes_24h(self, quote_asset: str) -> dict[str, Decimal]:
        # The coin list and the volume filter both need this; fetch once per minute at most.
        if self._volumes and self._volumes[1] == quote_asset and time.monotonic() - self._volumes[0] < 60:
            return self._volumes[2]
        rows = await self._rest.get("/api/v3/ticker/24hr", {"type": "MINI"})
        volumes = {r["symbol"]: Decimal(r["quoteVolume"]) for r in rows if r["symbol"].endswith(quote_asset)}
        self._volumes = (time.monotonic(), quote_asset, volumes)
        return volumes

    async def _asset_list(self) -> list[dict[str, Any]]:
        # Tags and names come from the same list; fetch it once per 10 minutes at most.
        if self._assets and time.monotonic() - self._assets[0] < ASSET_LIST_SECONDS:
            return self._assets[1]
        if self._tags_url is None:
            return []
        body = await self._rest.get(self._tags_url, {})
        assets = [a for a in body["data"] if isinstance(a, dict) and isinstance(a.get("assetCode"), str)]
        self._assets = (time.monotonic(), assets)
        return assets

    async def asset_tags(self) -> dict[str, frozenset[str]]:
        try:
            return {a["assetCode"]: frozenset(a.get("tags") or ()) for a in await self._asset_list()}
        except (MarketError, KeyError, TypeError) as e:
            log.warning("could not load Binance asset tags: %s", e)
            return {}

    async def asset_names(self) -> dict[str, str]:
        try:
            return {a["assetCode"]: name.strip() for a in await self._asset_list()
                    if isinstance(name := a.get("assetName"), str) and name.strip()}
        except (MarketError, KeyError, TypeError) as e:
            log.warning("could not load Binance asset names: %s", e)
            return {}

    async def rules(self, symbols: Sequence[str]) -> dict[str, SymbolRules]:
        try:
            return await self._fetch(symbols)
        except UnknownSymbols:
            if len(symbols) == 1:
                raise UnknownSymbols(list(symbols)) from None
        # The batch request doesn't say which symbol is wrong: ask one by one.
        unknown: list[str] = []
        found: dict[str, SymbolRules] = {}
        for s in symbols:
            try:
                found.update(await self._fetch([s]))
            except UnknownSymbols:
                unknown.append(s)
        if unknown:
            raise UnknownSymbols(unknown)
        return found

    async def _fetch(self, symbols: Sequence[str]) -> dict[str, SymbolRules]:
        body = await self._rest.get("/api/v3/exchangeInfo",
                                    {"symbols": json.dumps(list(symbols), separators=(",", ":"))})
        rules = {r.symbol: r for r in map(parse_symbol_rules, body.get("symbols", []))}
        missing = [s for s in symbols if s not in rules]
        if missing:
            raise UnknownSymbols(missing)
        return rules


class BinanceVolumeCoinList:
    def __init__(self, exchange: BinanceExchangeRules, quote_asset: str):
        self._exchange = exchange
        self._quote = quote_asset

    async def ranked_coins(self, limit: int) -> list[str]:
        volumes = await self._exchange.quote_volumes_24h(self._quote)
        ranked = sorted(volumes.items(), key=lambda kv: kv[1], reverse=True)[:limit]
        return [symbol.removesuffix(self._quote) for symbol, _ in ranked]


class BinanceMarketFeed:
    def __init__(self, ws_url: str, rest: _Rest, max_retry_delay: float = 30.0):
        self._ws_url = ws_url
        self._rest = rest
        self._max_delay = max_retry_delay

    async def recent_candles(self, symbol: str, limit: int, interval: str = "1m") -> list[Candle]:
        rows = await self._rest.get("/api/v3/klines", {"symbol": symbol, "interval": interval, "limit": limit})
        now = _now_ms()
        return [parse_kline_row(symbol, row, now, interval) for row in rows]

    async def stream(self, symbols: Sequence[str], sink: MarketEventSink) -> None:
        streams = "/".join(f"{s.lower()}@{kind}" for s in symbols for kind in ("trade", "bookTicker", "kline_1m"))
        url = f"{self._ws_url}/stream?streams={streams}"
        delay = 1.0
        while True:
            connected = False
            try:
                async with connect(url, open_timeout=10) as ws:
                    connected = True
                    sink(FeedStatus(True, "connected to Binance", _now_ms()))
                    async for raw in ws:
                        event = parse_stream_message(raw, _now_ms())
                        if event is not None:
                            sink(event)
                        delay = 1.0     # healthy again: reset the backoff
                    reason = "closed by Binance"
            except asyncio.CancelledError:
                raise
            except Exception as e:      # network errors, closed connections, bad messages
                reason = repr(e)
            if connected:
                sink(FeedStatus(False, f"disconnected ({reason})", _now_ms()))
            log.warning("Binance stream unavailable (%s); retrying in %.0fs", reason, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, self._max_delay)


class BinanceMarket:
    """Both Binance adapters for one endpoint, sharing one HTTP client."""

    def __init__(self, endpoint: Endpoint):
        rest_url, ws_url = URLS[endpoint]
        self._http = httpx.AsyncClient(base_url=rest_url, timeout=10.0)
        rest = _Rest(self._http)
        self.feed = BinanceMarketFeed(ws_url, rest)
        self.rules = BinanceExchangeRules(rest, ASSET_TAGS_URL if endpoint == Endpoint.BINANCE else None)

    async def aclose(self) -> None:
        await self._http.aclose()
