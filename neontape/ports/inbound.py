"""Driving port: what the core offers to the outside world (gRPC, CLI, tests...)."""
from collections.abc import AsyncIterator, Iterable
from typing import Protocol

from neontape.domain.model import Trade


class MarketFeed(Protocol):
    def tracked_symbols(self) -> frozenset[str]: ...

    def latest(self, symbol: str) -> Trade:
        """Latest trade for symbol. Raises UnknownSymbol or NoDataYet."""
        ...

    def stream(self, symbols: Iterable[str]) -> AsyncIterator[Trade]:
        """Live trades for symbols (empty = all tracked).
        Raises UnknownSymbol immediately, before iteration starts."""
        ...
