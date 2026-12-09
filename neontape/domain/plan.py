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


@dataclass(frozen=True, slots=True)
class AccountSettings:
    starting_usd: Decimal
    quote_asset: str            # USD is modeled as this stablecoin at 1:1 (D9)


@dataclass(frozen=True, slots=True)
class MarketSettings:
    symbols: tuple[str, ...]
    endpoint: Endpoint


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
class Plan:
    account: AccountSettings
    market: MarketSettings
    fees: FeeSettings
    ai_budget: AIBudget
    triggers: TriggerSettings
    approval: ApprovalSettings
    risk: RiskSettings
    run: RunSettings
