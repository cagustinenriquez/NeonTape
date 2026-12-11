"""Driving port: what UIs (terminal now, web later) and the AI layer call
(DESIGN.md 9.2). Changing it is a design change."""
from decimal import Decimal
from typing import Protocol

from neontape.domain.controls import Controls, ControlsView
from neontape.domain.dashboard import Dashboard
from neontape.domain.decision import AIStatus
from neontape.domain.report import PositionLine, SessionReport
from neontape.domain.risk import Level, RiskStatus
from neontape.domain.trading import Order


class TradingApp(Protocol):
    @property
    def quote_asset(self) -> str: ...

    async def buy(self, symbol: str, quote_amount: Decimal, limit_price: Decimal | None = None,
                  stop_loss: Level | None = None, take_profit: Level | None = None) -> Order:
        """Levels left out default to the style's maximum stop-loss and the low end
        of its take-profit guidance (DESIGN.md 7.1)."""
        ...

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

    def set_levels(self, symbol: str, stop_loss: Level | None, take_profit: Level | None) -> PositionLine:
        """Move a position's exit levels (percentages from the current bid)."""
        ...

    def risk_status(self) -> RiskStatus: ...

    def review_now(self) -> bool:
        """Ask the AI for a review at the next chance; False if there is no AI."""
        ...

    def ai_status(self) -> AIStatus: ...

    def resume(self) -> None:
        """Clear the kill switch."""
        ...

    def stop(self, reason: str) -> None: ...

    def controls(self) -> ControlsView:
        """The settings the user may change during the run (DESIGN.md 12.3)."""
        ...

    def update_controls(self, new: Controls) -> ControlsView:
        """Apply new settings from now on. Raises ControlsRejected and changes nothing if any value is wrong."""
        ...

    def reset_controls(self) -> ControlsView:
        """Back to the values the run started with."""
        ...

    def choose_ai(self, key: str) -> ControlsView:
        """Switch who decides from the next review on: the council or one model
        (D35). Raises ControlsRejected for a key that isn't offered."""
        ...

    def dashboard(self) -> Dashboard:
        """What a live dashboard shows besides the calls above (DESIGN.md 12.2)."""
        ...
