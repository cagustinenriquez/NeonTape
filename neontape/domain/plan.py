"""The user's plan: everything decided before a run starts (DESIGN.md 10).

Pure data. Reading and validating plan.toml happens in neontape/config.py;
settings that only matter to adapters (AI model, UI) live there too, not here.
"""
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum


class Endpoint(StrEnum):
    BINANCE = "binance"
    BINANCE_US = "binance_us"


class ApprovalMode(StrEnum):
    AUTO = "auto"
    MANUAL = "manual"


class KillSwitchAction(StrEnum):
    STOP_BUYING = "stop_buying"
    CLOSE_ALL = "close_all"


class OnEnd(StrEnum):
    KEEP = "keep"
    CLOSE_ALL = "close_all"


class UniverseSource(StrEnum):
    BINANCE_VOLUME = "binance_volume"
    COINMARKETCAP = "coinmarketcap"
    COINGECKO = "coingecko"
    FIXED = "fixed"


class Style(StrEnum):
    SCALP = "scalp"
    DAY = "day"
    SWING = "swing"
    POSITION = "position"


class ExitMethod(StrEnum):
    FIXED = "fixed"
    TRAILING = "trailing"
    AI_DECIDES = "ai_decides"


class RiskAppetite(StrEnum):
    VERY_CAUTIOUS = "very_cautious"
    CAUTIOUS = "cautious"
    BALANCED = "balanced"
    BOLD = "bold"
    VERY_BOLD = "very_bold"


class Activity(StrEnum):
    RARELY = "rarely"
    NORMAL = "normal"
    ACTIVELY = "actively"


class Speed(StrEnum):
    PATIENT = "patient"
    NORMAL = "normal"
    FAST = "fast"


class Benchmark(StrEnum):
    BEAT_CASH = "beat_cash"
    BEAT_HOLD = "beat_hold"
    TARGET = "target"


@dataclass(frozen=True, slots=True)
class AccountSettings:
    starting_usd: Decimal
    quote_asset: str            # USD is modeled as this stablecoin at 1:1 (D9)


@dataclass(frozen=True, slots=True)
class MarketSettings:
    endpoint: Endpoint


@dataclass(frozen=True, slots=True)
class UniverseSettings:
    """Which coins the AI may trade (DESIGN.md 4.1)."""
    source: UniverseSource
    top_n: int
    min_volume_usd: Decimal
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    refresh: timedelta
    symbols: tuple[str, ...]    # only for source = fixed


@dataclass(frozen=True, slots=True)
class StrategySettings:
    """The chosen style with its presets already applied (DESIGN.md 7.1, 7.2)."""
    style: Style
    min_hold: timedelta
    max_hold: timedelta
    exit: ExitMethod
    take_profit_guidance: tuple[Decimal, Decimal | None]   # % range for the AI; None = open-ended
    min_run: timedelta          # shorter runs get a warning


@dataclass(frozen=True, slots=True)
class GoalSettings:
    """What counts as earning money (DESIGN.md 7.3)."""
    benchmark: Benchmark
    target_pct: Decimal | None  # only for benchmark = target


@dataclass(frozen=True, slots=True)
class FeeSettings:
    rate: Decimal               # per side, e.g. 0.001 = 0.1 %
    slippage_bps: Decimal


@dataclass(frozen=True, slots=True)
class AIBudget:
    max_cost_per_day_usd: Decimal
    min_seconds_between_reviews: int


@dataclass(frozen=True, slots=True)
class TriggerSettings:
    candle_close: str           # Binance interval, e.g. "15m"
    price_move_pct: Decimal
    heartbeat_minutes: int


@dataclass(frozen=True, slots=True)
class ApprovalSettings:
    mode: ApprovalMode
    proposal_ttl_seconds: int


@dataclass(frozen=True, slots=True)
class RiskSettings:
    max_trade_pct: Decimal
    max_position_pct: Decimal
    min_cash_reserve_pct: Decimal
    require_stop_loss: bool
    max_stop_loss_pct: Decimal
    min_profit_to_cost_ratio: Decimal
    max_orders_per_hour: int
    daily_loss_limit_pct: Decimal
    max_drawdown_pct: Decimal
    on_kill_switch: KillSwitchAction


@dataclass(frozen=True, slots=True)
class RunSettings:
    duration: timedelta | None  # None = run until stopped
    on_end: OnEnd


@dataclass(frozen=True, slots=True)
class AIPreferences:
    """How the user wants the AI to trade (DESIGN.md 12.3). Guidance for the AI, except `avoid`,
    which is enforced in code. Neutral by default; set from the Controls panel."""
    risk_appetite: RiskAppetite = RiskAppetite.BALANCED
    activity: Activity = Activity.NORMAL
    speed: Speed = Speed.NORMAL         # how much time matters (D33)
    focus: tuple[str, ...] = ()         # symbols to prefer
    avoid: tuple[str, ...] = ()         # symbols the AI must not buy
    note: str = ""

    @property
    def neutral(self) -> bool:
        return self == AIPreferences()


@dataclass(frozen=True, slots=True)
class Plan:
    account: AccountSettings
    market: MarketSettings
    universe: UniverseSettings
    strategy: StrategySettings
    goal: GoalSettings
    fees: FeeSettings
    ai_budget: AIBudget
    triggers: TriggerSettings
    approval: ApprovalSettings
    risk: RiskSettings
    run: RunSettings
    preferences: AIPreferences = AIPreferences()
