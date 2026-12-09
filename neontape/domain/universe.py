"""Choosing the coins to trade (DESIGN.md 4.1). Pure rules, no I/O."""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from neontape.domain.market import SymbolRules
from neontape.domain.plan import UniverseSettings

# Exchange tags that mean "not a crypto coin to trade" (stablecoins, tokenized stocks).
EXCLUDED_TAGS = frozenset({"stablecoin", "bStocks"})

# Fallback when the exchange's tags are unavailable.
STABLECOINS = frozenset({
    "USDT", "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDE", "USD1", "PYUSD", "RLUSD",
    "USDS", "U", "XUSD", "BFUSD", "EUR", "EURI", "AEUR", "GBP", "TRY", "BRL",
})
_LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")


@dataclass(frozen=True, slots=True)
class Universe:
    symbols: tuple[str, ...]
    rules: dict[str, SymbolRules]
    volumes: dict[str, Decimal]     # 24h volume in the quote asset (≈ USD)


def is_leveraged_token(base: str) -> bool:
    """BTCUP, ETHDOWN, ... (but not JUP: the remaining name must be 3+ letters)."""
    return any(base.endswith(s) and len(base) - len(s) >= 3 for s in _LEVERAGED_SUFFIXES)


def exclusion_reason(base: str, tags: frozenset[str]) -> str | None:
    if tags & EXCLUDED_TAGS:
        return "/".join(sorted(tags & EXCLUDED_TAGS))
    if base in STABLECOINS:
        return "stablecoin"
    if is_leveraged_token(base):
        return "leveraged token"
    return None


def rank_candidates(ranked_bases: Sequence[str], settings: UniverseSettings, quote: str,
                    volumes: Mapping[str, Decimal], tags: Mapping[str, frozenset[str]]) -> list[str]:
    """Candidate symbols, best first, after the filters. `include` is handled separately."""
    excluded = set(settings.exclude) | set(settings.include)
    out: list[str] = []
    for raw in ranked_bases:
        base = raw.upper()
        symbol = base + quote
        if symbol in excluded or symbol in out:
            continue
        if exclusion_reason(base, tags.get(base, frozenset())) is not None:
            continue
        if volumes.get(symbol, Decimal(0)) < settings.min_volume_usd:
            continue                # also drops coins the exchange doesn't list (no volume)
        out.append(symbol)
    return out
