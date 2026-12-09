"""Trading style presets (DESIGN.md 7.1).

A style fills in every time-related default. Priority when resolving a value:
an explicit setting in plan.toml > the style's preset > the global default.
"""
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from neontape.domain.plan import ExitMethod, Style


@dataclass(frozen=True, slots=True)
class StylePreset:
    candle_close: str                   # review candle (Binance interval)
    price_move_pct: Decimal
    heartbeat_minutes: int
    take_profit_guidance: tuple[Decimal, Decimal | None]
    max_stop_loss_pct: Decimal
    min_hold: timedelta
    max_hold: timedelta
    exit: ExitMethod
    max_orders_per_hour: int
    min_run: timedelta


def _d(x: str) -> Decimal:
    return Decimal(x)


PRESETS: dict[Style, StylePreset] = {
    Style.SCALP: StylePreset("1m", _d("0.3"), 15, (_d("0.5"), _d("1")), _d("0.5"),
                             timedelta(0), timedelta(hours=1), ExitMethod.FIXED, 12, timedelta(minutes=15)),
    Style.DAY: StylePreset("15m", _d("1"), 60, (_d("1.5"), _d("3")), _d("1.5"),
                           timedelta(minutes=30), timedelta(hours=24), ExitMethod.FIXED, 6, timedelta(hours=1)),
    Style.SWING: StylePreset("1h", _d("3"), 240, (_d("5"), _d("10")), _d("5"),
                             timedelta(hours=4), timedelta(days=14), ExitMethod.TRAILING, 2, timedelta(days=1)),
    Style.POSITION: StylePreset("1d", _d("7"), 1440, (_d("20"), None), _d("12"),
                                timedelta(days=3), timedelta(days=90), ExitMethod.AI_DECIDES, 1, timedelta(days=7)),
}
