"""UniverseService: builds the list of coins the AI may trade (DESIGN.md 4.1)
and refreshes it while the run goes on."""
import logging
from collections.abc import Callable, Sequence
from decimal import Decimal

from neontape.application.market_data import MarketDataService
from neontape.domain.market import MarketError, SymbolRules, UnknownSymbols
from neontape.domain.plan import UniverseSettings, UniverseSource
from neontape.domain.universe import Universe, exclusion_reason, rank_candidates
from neontape.ports.outbound import Clock, CoinListProvider, ExchangeRulesProvider

log = logging.getLogger(__name__)

CANDIDATES = 250        # how many ranked coins to ask the coin list for
CHECK_BATCH = 20        # symbols per exchangeInfo request


class UniverseService:
    def __init__(self, settings: UniverseSettings, quote_asset: str,
                 coin_list: CoinListProvider | None, exchange: ExchangeRulesProvider):
        if coin_list is None and settings.source != UniverseSource.FIXED:
            raise ValueError("a coin list provider is needed unless source = fixed")
        self._settings = settings
        self._quote = quote_asset
        self._coins = coin_list
        self._exchange = exchange

    async def build(self) -> Universe:
        s = self._settings
        volumes = await self._exchange.quote_volumes_24h(self._quote)
        tags = await self._exchange.asset_tags()
        if not tags:
            log.warning("exchange asset tags unavailable; using the built-in stablecoin list only")

        # Explicit choices: fixed symbols and `include`. They must exist and trade.
        explicit = [x for x in dict.fromkeys((s.symbols if s.source == UniverseSource.FIXED else ()) + s.include)
                    if x not in s.exclude]
        rules: dict[str, SymbolRules] = await self._exchange.rules(explicit) if explicit else {}
        halted = [x for x in explicit if not rules[x].trading]
        if halted:
            raise MarketError(f"not currently trading on the exchange: {', '.join(halted)}")
        for x in explicit:
            base = rules[x].base_asset
            reason = exclusion_reason(base, tags.get(base, frozenset()))
            if reason:
                log.warning("%s is a %s; trading it anyway because you listed it", x, reason)

        chosen = list(explicit)
        if s.source != UniverseSource.FIXED:
            assert self._coins is not None
            ranked = rank_candidates(await self._coins.ranked_coins(CANDIDATES), s, self._quote, volumes, tags)
            target = max(s.top_n, len(chosen))
            await self._fill(chosen, rules, ranked, target)
            if len(chosen) < s.top_n:
                log.info("only %d coins pass the filters (top_n = %d); lower min_volume_usd (%s) for more",
                         len(chosen), s.top_n, f"{s.min_volume_usd:,f}")

        if not chosen:
            raise MarketError("no coins left after the universe filters; lower min_volume_usd or add `include`")
        return Universe(tuple(chosen), {x: rules[x] for x in chosen},
                        {x: volumes.get(x, Decimal(0)) for x in chosen})

    async def _fill(self, chosen: list[str], rules: dict[str, SymbolRules],
                    ranked: Sequence[str], target: int) -> None:
        """Add ranked symbols that are trading until `target` coins are chosen."""
        i = 0
        while len(chosen) < target and i < len(ranked):
            batch = list(ranked[i:i + CHECK_BATCH])
            i += CHECK_BATCH
            try:
                found = await self._exchange.rules(batch)
            except UnknownSymbols as e:
                batch = [x for x in batch if x not in e.symbols]
                found = await self._exchange.rules(batch) if batch else {}
            for x in batch:
                if x in found and found[x].trading and len(chosen) < target:
                    chosen.append(x)
                    rules[x] = found[x]


async def keep_universe_fresh(universe: UniverseService, market: MarketDataService, clock: Clock,
                              every_seconds: float, held: Callable[[], set[str]],
                              on_change: Callable[[tuple[str, ...]], None] | None = None) -> None:
    """Rebuild the universe periodically. Coins still held stay tracked (DESIGN.md 4.1);
    `on_change` gets the new universe (the coins the AI may buy)."""
    while True:
        await clock.sleep(every_seconds)
        try:
            u = await universe.build()
        except MarketError as e:
            log.warning("universe refresh failed (%s); keeping the current coins", e)
            continue
        keep = [x for x in held() if x not in u.symbols]
        await market.set_symbols(u.symbols + tuple(keep), u.rules)
        if on_change is not None:
            on_change(u.symbols)
