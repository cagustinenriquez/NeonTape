"""Read plan.toml into a validated AppConfig (DESIGN.md 10).

This module sits at the edge, next to the composition root: it does file I/O
and TOML parsing, and hands the core only finished domain objects. Every key
is optional and defaults to the values in DESIGN.md; unknown keys are errors,
so typos don't silently fall back to a default. All problems are reported at
once, each with the key it belongs to.
"""
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Any, TypeVar

from neontape.domain.plan import (
    AccountSettings,
    AIBudget,
    ApprovalMode,
    ApprovalSettings,
    Endpoint,
    FeeSettings,
    KillSwitchAction,
    MarketSettings,
    OnEnd,
    Plan,
    RiskSettings,
    RunSettings,
    TriggerSettings,
)

T = TypeVar("T")
E = TypeVar("E", bound=StrEnum)

UNTIL_STOPPED = "until-stopped"
BINANCE_INTERVALS = ("1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d")
UI_NAMES = ("terminal", "web")
_DURATION_RE = re.compile(r"^(\d+)([mh])$")


class AIProvider(StrEnum):
    ANTHROPIC = "anthropic"


class Effort(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"
    MAX = "max"


@dataclass(frozen=True, slots=True)
class AIModelSettings:
    """Adapter-level AI settings. The budget part of [ai] lives in Plan.ai_budget."""
    provider: AIProvider
    model: str
    effort: Effort


@dataclass(frozen=True, slots=True)
class UISettings:
    terminal: bool
    web: bool
    web_port: int


@dataclass(frozen=True, slots=True)
class AppConfig:
    plan: Plan
    ai: AIModelSettings
    ui: UISettings


class PlanError(Exception):
    def __init__(self, source: str, problems: list[str]):
        self.source = source
        self.problems = problems
        super().__init__(f"{source} has {len(problems)} problem(s):\n" + "\n".join(f"  - {p}" for p in problems))


# --- small parsers, shared with the CLI ---------------------------------------

def parse_duration(text: str) -> timedelta | None:
    """'until-stopped' -> None; '15m' -> 15 minutes; '8h' -> 8 hours."""
    t = text.strip().lower()
    if t == UNTIL_STOPPED:
        return None
    m = _DURATION_RE.match(t)
    if m is None or int(m[1]) == 0:
        raise ValueError(f"use '{UNTIL_STOPPED}' or a number followed by m or h (15m, 30m, 1h, 6h, 8h, ...)")
    n = int(m[1])
    return timedelta(minutes=n) if m[2] == "m" else timedelta(hours=n)


def format_duration(d: timedelta | None) -> str:
    if d is None:
        return UNTIL_STOPPED
    minutes = int(d.total_seconds()) // 60
    return f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes}m"


def parse_ui(text: str) -> tuple[bool, bool]:
    """'terminal', 'web', 'terminal,web' or 'none' -> (terminal, web)."""
    t = text.strip().lower()
    if t == "none":
        return False, False
    names = {n.strip() for n in t.split(",") if n.strip()}
    unknown = names - set(UI_NAMES)
    if not names or unknown:
        raise ValueError("use terminal, web, terminal,web or none")
    return "terminal" in names, "web" in names


# --- value converters (raise ValueError/TypeError with a readable message) ----

def _decimal(v: Any) -> Decimal:
    if isinstance(v, bool) or not isinstance(v, (str, int, float)):
        raise TypeError("must be a number")
    try:
        d = Decimal(str(v).strip())
    except InvalidOperation:
        raise ValueError("must be a number") from None
    if not d.is_finite():
        raise ValueError("must be a finite number")
    return d


def _int(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise TypeError("must be a whole number")
    return v


def _bool(v: Any) -> bool:
    if not isinstance(v, bool):
        raise TypeError("must be true or false")
    return v


def _str(v: Any) -> str:
    if not isinstance(v, str) or not v.strip():
        raise TypeError("must be a non-empty string")
    return v.strip()


def _enum(cls: type[E]) -> Callable[[Any], E]:
    def convert(v: Any) -> E:
        allowed = [m.value for m in cls]
        if v not in allowed:
            raise ValueError("must be one of: " + ", ".join(allowed))
        return cls(v)
    return convert


def _one_of(*allowed: str) -> Callable[[Any], str]:
    def convert(v: Any) -> str:
        if v not in allowed:
            raise ValueError("must be one of: " + ", ".join(allowed))
        return str(v)
    return convert


def _symbols(v: Any) -> tuple[str, ...]:
    if not isinstance(v, list) or not v or not all(isinstance(s, str) for s in v):
        raise TypeError('must be a non-empty list of strings, e.g. ["BTCUSDT", "ETHUSDT"]')
    return tuple(s.strip().upper() for s in v)


def _duration(v: Any) -> timedelta | None:
    return parse_duration(_str(v))


# --- reading sections ---------------------------------------------------------

class _Reader:
    def __init__(self, data: dict[str, Any]):
        self.data = data
        self.problems: list[str] = []
        self.sections_seen: set[str] = set()

    def section(self, name: str) -> "_Section":
        self.sections_seen.add(name)
        raw = self.data.get(name, {})
        if not isinstance(raw, dict):
            self.problems.append(f"[{name}] must be a table")
            raw = {}
        return _Section(self, name, raw)

    def check_unknown_sections(self) -> None:
        for name in sorted(set(self.data) - self.sections_seen):
            self.problems.append(f"[{name}]: unknown section")


class _Section:
    def __init__(self, reader: _Reader, name: str, raw: dict[str, Any]):
        self._reader, self._name, self._raw = reader, name, raw
        self._used: set[str] = set()

    def get(self, key: str, default: Any, convert: Callable[[Any], T],
            check: Callable[[T], bool] | None = None, rule: str = "") -> T:
        self._used.add(key)
        value = self._raw.get(key, default)
        try:
            result = convert(value)
        except (ValueError, TypeError) as e:
            self._problem(key, value, str(e))
            return convert(default)
        if check is not None and not check(result):
            self._problem(key, value, f"must be {rule}")
            return convert(default)
        return result

    def done(self) -> None:
        for key in sorted(set(self._raw) - self._used):
            self._reader.problems.append(f"{self._name}.{key}: unknown setting")

    def _problem(self, key: str, value: Any, message: str) -> None:
        self._reader.problems.append(f"{self._name}.{key} = {value!r}: {message}")


def _pct(lo: int, hi: int, *, lo_inclusive: bool = False) -> tuple[Callable[[Decimal], bool], str]:
    if lo_inclusive:
        return (lambda d: lo <= d <= hi), f"between {lo} and {hi}"
    return (lambda d: lo < d <= hi), f"greater than {lo} and at most {hi}"


def _positive_int(n: int) -> bool:
    return n > 0


# --- public entry point -------------------------------------------------------

def load_config(path: Path) -> AppConfig:
    """Read and validate a plan file. Raises FileNotFoundError or PlanError."""
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise PlanError(str(path), [f"not valid TOML: {e}"]) from None
    return parse_config(data, source=str(path))


def parse_config(data: dict[str, Any], source: str = "plan") -> AppConfig:
    r = _Reader(data)

    s = r.section("account")
    account = AccountSettings(
        starting_usd=s.get("starting_usd", "1000", _decimal, lambda d: d > 0, "greater than 0"),
        quote_asset=s.get("quote_asset", "USDT", _str).upper(),
    )
    s.done()

    s = r.section("market")
    market = MarketSettings(
        symbols=s.get("symbols", ["BTCUSDT", "ETHUSDT"], _symbols),
        endpoint=s.get("endpoint", "binance", _enum(Endpoint)),
    )
    s.done()

    s = r.section("fees")
    fees = FeeSettings(
        rate=s.get("rate", "0.001", _decimal, lambda d: 0 <= d < Decimal("0.05"),
                   "between 0 and 0.05 (0.001 = 0.1 %)"),
        slippage_bps=s.get("slippage_bps", "2", _decimal, lambda d: 0 <= d <= 500, "between 0 and 500"),
    )
    s.done()

    s = r.section("ai")
    ai = AIModelSettings(
        provider=s.get("provider", "anthropic", _enum(AIProvider)),
        model=s.get("model", "claude-opus-5-5", _str),
        effort=s.get("effort", "medium", _enum(Effort)),
    )
    ai_budget = AIBudget(
        max_cost_per_day_usd=s.get("max_cost_per_day_usd", "5", _decimal, lambda d: d >= 0, "0 or more"),
        min_seconds_between_reviews=s.get("min_seconds_between_reviews", 120, _int, lambda n: n >= 0, "0 or more"),
    )
    s.done()

    s = r.section("triggers")
    triggers = TriggerSettings(
        candle_close=s.get("candle_close", "15m", _one_of(*BINANCE_INTERVALS)),
        price_move_pct=s.get("price_move_pct", "1.0", _decimal, lambda d: 0 < d <= 100,
                             "greater than 0 and at most 100"),
        heartbeat_minutes=s.get("heartbeat_minutes", 60, _int, _positive_int, "greater than 0"),
    )
    s.done()

    s = r.section("approval")
    approval = ApprovalSettings(
        mode=s.get("mode", "auto", _enum(ApprovalMode)),
        proposal_ttl_seconds=s.get("proposal_ttl_seconds", 120, _int, _positive_int, "greater than 0"),
    )
    s.done()

    s = r.section("risk")
    risk = RiskSettings(
        max_trade_pct=s.get("max_trade_pct", "10", _decimal, *_pct(0, 100)),
        max_position_pct=s.get("max_position_pct", "40", _decimal, *_pct(0, 100)),
        min_cash_reserve_pct=s.get("min_cash_reserve_pct", "10", _decimal,
                                   lambda d: 0 <= d < 100, "at least 0 and less than 100"),
        require_stop_loss=s.get("require_stop_loss", True, _bool),
        max_stop_loss_pct=s.get("max_stop_loss_pct", "5", _decimal,
                                lambda d: 0 < d < 100, "greater than 0 and less than 100"),
        min_profit_to_cost_ratio=s.get("min_profit_to_cost_ratio", "2", _decimal, lambda d: d >= 1, "1 or more"),
        max_orders_per_hour=s.get("max_orders_per_hour", 6, _int, _positive_int, "greater than 0"),
        daily_loss_limit_pct=s.get("daily_loss_limit_pct", "3", _decimal, *_pct(0, 100)),
        max_drawdown_pct=s.get("max_drawdown_pct", "20", _decimal, *_pct(0, 100)),
        on_kill_switch=s.get("on_kill_switch", "stop_buying", _enum(KillSwitchAction)),
    )
    s.done()

    s = r.section("run")
    run = RunSettings(
        duration=s.get("duration", UNTIL_STOPPED, _duration),
        on_end=s.get("on_end", "keep", _enum(OnEnd)),
    )
    s.done()

    s = r.section("ui")
    ui = UISettings(
        terminal=s.get("terminal", True, _bool),
        web=s.get("web", False, _bool),
        web_port=s.get("web_port", 8080, _int, lambda n: 1 <= n <= 65535, "between 1 and 65535"),
    )
    s.done()

    r.check_unknown_sections()

    # Rules that involve more than one setting.
    for sym in market.symbols:
        if not sym.isalnum() or not sym.endswith(account.quote_asset) or sym == account.quote_asset:
            r.problems.append(f"market.symbols: {sym!r} must be a coin traded against "
                              f"{account.quote_asset}, e.g. BTC{account.quote_asset}")
    if len(set(market.symbols)) != len(market.symbols):
        r.problems.append("market.symbols: contains duplicates")
    if risk.max_trade_pct > risk.max_position_pct:
        r.problems.append("risk.max_trade_pct must not be larger than risk.max_position_pct")

    if r.problems:
        raise PlanError(source, r.problems)

    plan = Plan(account=account, market=market, fees=fees, ai_budget=ai_budget,
                triggers=triggers, approval=approval, risk=risk, run=run)
    return AppConfig(plan=plan, ai=ai, ui=ui)
