"""CoinListProvider adapters for market-cap rankings (DESIGN.md 4.1).

CoinMarketCap needs a free API key; CoinGecko works without one (public,
rate-limited) and uses a demo key when given. Keys come from environment
variables via the composition root, never from plan.toml. Tickers are matched to Binance
by symbol; coins Binance doesn't list are dropped later by the volume filter.
"""
from typing import Any

import httpx

from neontape.domain.market import MarketError


async def _get_json(name: str, url: str, params: dict[str, Any], headers: dict[str, str]) -> Any:
    try:
        async with httpx.AsyncClient(timeout=15.0) as http:
            r = await http.get(url, params=params, headers=headers)
    except httpx.HTTPError as e:
        raise MarketError(f"cannot reach {name}: {e!r}") from None
    if r.status_code in (401, 403):
        raise MarketError(f"{name} rejected the API key (HTTP {r.status_code})")
    if r.status_code == 429:
        raise MarketError(f"{name} rate limit reached (HTTP 429); try again later")
    if r.status_code != 200:
        raise MarketError(f"{name} request failed: HTTP {r.status_code} {r.text[:200]}")
    return r.json()


class CoinMarketCapCoinList:
    URL = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/latest"

    def __init__(self, api_key: str):
        self._key = api_key

    async def ranked_coins(self, limit: int) -> list[str]:
        body = await _get_json("CoinMarketCap", self.URL,
                               {"limit": limit, "sort": "market_cap", "convert": "USD"},
                               {"X-CMC_PRO_API_KEY": self._key, "Accept": "application/json"})
        return [str(c["symbol"]).upper() for c in body.get("data", [])]


class CoinGeckoCoinList:
    URL = "https://api.coingecko.com/api/v3/coins/markets"

    def __init__(self, api_key: str | None):
        self._key = api_key

    async def ranked_coins(self, limit: int) -> list[str]:
        body = await _get_json("CoinGecko", self.URL,
                               {"vs_currency": "usd", "order": "market_cap_desc", "per_page": min(limit, 250),
                                "page": 1},
                               {"Accept": "application/json"} | ({"x-cg-demo-api-key": self._key} if self._key else {}))
        return [str(c["symbol"]).upper() for c in body]
