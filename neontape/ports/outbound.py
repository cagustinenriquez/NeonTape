"""Driven port: what the core needs from the outside world (a source of trades)."""
from collections.abc import Callable, Sequence
from typing import Protocol

from neontape.domain.model import Trade

TradeSink = Callable[[Trade], None]


class TradeSource(Protocol):
    async def run(self, symbols: Sequence[str], sink: TradeSink) -> None:
        """Push trades for symbols into sink until cancelled.
        Should handle its own reconnects; returning or raising means the feed is dead."""
        ...
