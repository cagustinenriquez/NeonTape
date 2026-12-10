"""RiskManager: the state behind the account-wide risk rules (DESIGN.md 7).

Tracks peak equity (kill switch), the day's starting equity (daily loss
limit, UTC days) and recent order times (order-rate limit). Everything is
persisted, so a restart doesn't reset a tripped kill switch.
"""
import logging
from collections import deque
from datetime import datetime, timezone
from decimal import Decimal

from neontape.domain.plan import RiskSettings
from neontape.domain.risk import RiskStatus
from neontape.ports.outbound import Clock, Repository

log = logging.getLogger(__name__)
HOUR_MS = 3_600_000


def _utc_day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


class RiskManager:
    def __init__(self, risk: RiskSettings, repo: Repository, clock: Clock):
        self.settings = risk
        self._repo = repo
        self._clock = clock
        g = repo.get_state
        self._peak = Decimal(g("peak_equity") or "0")
        self._day = g("day") or ""
        self._day_start = Decimal(g("day_start_equity") or "0")
        self._daily_hit = g("daily_limit_day") == self._day and bool(self._day)
        self.kill_switch = g("kill_switch") == "1"
        self.kill_reason = g("kill_reason") or ""
        now = clock.now_ms()
        self._orders: deque[int] = deque(sorted(repo.order_times_since(now - HOUR_MS)))

    @property
    def daily_limit_hit(self) -> bool:
        return self._daily_hit and self._day == _utc_day(self._clock.now_ms())

    def orders_last_hour(self) -> int:
        cutoff = self._clock.now_ms() - HOUR_MS
        while self._orders and self._orders[0] < cutoff:
            self._orders.popleft()
        return len(self._orders)

    def note_order(self) -> None:
        self._orders.append(self._clock.now_ms())

    def update(self, equity: Decimal) -> list[str]:
        """Feed the current equity; returns events: 'kill_switch', 'daily_limit'."""
        events: list[str] = []
        state: dict[str, str] = {}
        day = _utc_day(self._clock.now_ms())
        if day != self._day:
            self._day, self._day_start, self._daily_hit = day, equity, False
            state |= {"day": day, "day_start_equity": str(equity)}
        if equity > self._peak:
            self._peak = equity
            state["peak_equity"] = str(equity)
        s = self.settings
        if not self._daily_hit and self._day_start and equity <= self._day_start * (1 - s.daily_loss_limit_pct / 100):
            self._daily_hit = True
            state["daily_limit_day"] = day
            events.append("daily_limit")
        drawdown = (self._peak - equity) / self._peak * 100 if self._peak else Decimal(0)
        if not self.kill_switch and drawdown >= s.max_drawdown_pct:
            self.kill_switch = True
            self.kill_reason = f"drawdown {drawdown:.2f} % from peak {self._peak:,.2f}"
            state |= {"kill_switch": "1", "kill_reason": self.kill_reason}
            events.append("kill_switch")
        if state:
            self._repo.set_state(state)
        return events

    def resume(self, equity: Decimal) -> None:
        """Clear the kill switch; the drawdown is measured again from here."""
        self.kill_switch, self.kill_reason, self._peak = False, "", equity
        self._repo.set_state({"kill_switch": "0", "kill_reason": "", "peak_equity": str(equity)})

    def status(self, equity: Decimal) -> RiskStatus:
        peak = max(self._peak, equity)      # before the first update() the peak is unknown
        dd = (peak - equity) / peak * 100 if peak else Decimal(0)
        day = (equity / self._day_start - 1) * 100 if self._day_start else Decimal(0)
        return RiskStatus(equity, peak, dd, self._day_start, day, self.kill_switch, self.kill_reason,
                          self.daily_limit_hit, self.orders_last_hour(), self.settings.max_orders_per_hour)
