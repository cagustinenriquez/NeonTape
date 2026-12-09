"""Driving port: what UIs (terminal now, web later) and the AI layer call
(DESIGN.md 9.2). Changing it is a design change."""
from decimal import Decimal
from typing import Protocol

from neontape.domain.report import PositionLine, SessionReport
from neontape.domain.trading import Order


class TradingApp(Protocol):
    @property
    def quote_asset(self) -> str: ...

    async def buy(self, symbol: str, quote_amount: Decimal, limit_price: Decimal | None = None) -> Order: ...

    async def sell(self, symbol: str, *, quantity: Decimal | None = None, fraction: Decimal | None = None,
                   limit_price: Decimal | None = None) -> Order: ...

    async def cancel(self, order_id: str) -> Order: ...

    async def cancel_all(self) -> int: ...

    def open_orders(self) -> list[Order]: ...

    def portfolio(self) -> tuple[Decimal, Decimal, list[PositionLine]]:
        """(cash, equity, positions)."""
        ...

    def report(self) -> SessionReport:
        """The session report so far."""
        ...

    def stop(self, reason: str) -> None: ...
