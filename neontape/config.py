"""Read plan.toml into a validated AppConfig (DESIGN.md 10).

This module sits at the edge, next to the composition root: it does file I/O
and TOML parsing, and hands the core only finished domain objects. Every key
is optional and defaults to the values in DESIGN.md; unknown keys are errors,
so typos don't silently fall back to a default. All problems are reported at
once, each with the key it belongs to.
"""
import dataclasses
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Any, TypeVar

from neontape.domain.decision import ModelPrice
from neontape.domain.plan import (
    AccountSettings,
    AIBudget,
    ApprovalMode,
    ApprovalSettings,
    Benchmark,
    Endpoint,
    ExitMethod,
    FeeSettings,
    GoalSettings,
    KillSwitchAction,
    MarketSettings,
    OnEnd,
    Plan,
    RiskSettings,
    RunSettings,
    StrategySettings,
    Style,
    TriggerSettings,
    UniverseSettings,
    UniverseSource,
)
from neontape.domain.market import BINANCE_INTERVALS     # shared with domain/controls.py
from neontape.domain.strategy import PRESETS

T = TypeVar("T")
E = TypeVar("E", bound=StrEnum)

UNTIL_STOPPED = "until-stopped"
UI_NAMES = ("terminal", "web")
_SPAN_RE = re.compile(r"^(\d+)([mhd])$")
_SPAN_UNITS = {"m": timedelta(minutes=1), "h": timedelta(hours=1), "d": timedelta(days=1)}


class AIProvider(StrEnum):
    ANTHROPIC = "anthropic"     # Claude (costs money per review)
    OPENROUTER = "openrouter"   # any model on OpenRouter (costs money per review), D26
    COUNCIL = "council"         # several models deliberate; a trade needs all of them (D34)
    RULE_BASED = "rule_based"   # simple built-in rules, free: tests the pipeline
    NONE = "none"               # no AI: manual trading only


# USD per million tokens: input, output, cache read, cache write (5-minute TTL,
# 1.25 x input). Other models need the four *_usd_per_mtok keys in [ai].
KNOWN_PRICES: dict[str, tuple[str, str, str, str]] = {
    "claude-opus-5-5": ("4", "20", "0.20", "5"),
    "claude-sonnet-5-5": ("2", "10", "0.10", "2.5"),
    "claude-fable-5-2": ("8", "40", "0.20", "10"),
}
# The default decision maker (D27): OpenRouter with a low-cost model. Each provider
# has its own default model, used when [ai] model is left out or --ai switches provider.
DEFAULT_PROVIDER = AIProvider.OPENROUTER
DEFAULT_MODELS = {AIProvider.OPENROUTER: "deepseek/deepseek-v4.1-flash", AIProvider.ANTHROPIC: "claude-opus-5-5"}
# The council (D34): the first member chairs (its details and journal are kept).
DEFAULT_COUNCIL = ("anthropic:claude-opus-5-5", "openrouter:deepseek/deepseek-v4.1-flash")
COUNCIL_SIZE = (2, 4)


def model_fits(provider: AIProvider, model: str) -> bool:
    """OpenRouter IDs look like vendor/model; Anthropic model names have no slash."""
    if provider == AIProvider.OPENROUTER:
        return "/" in model
    if provider == AIProvider.ANTHROPIC:
        return "/" not in model
    return True


PRICE_KEYS = ("input_usd_per_mtok", "output_usd_per_mtok", "cache_read_usd_per_mtok", "cache_write_usd_per_mtok")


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
    price: ModelPrice | None        # None: unknown model without prices in [ai]
    members: tuple["AIModelSettings", ...] = ()     # provider = council only (D34)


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

def parse_span(text: str, *, allow_zero: bool = False) -> timedelta:
    """'15m', '8h', '14d' -> timedelta ('0' too when allow_zero)."""
    t = text.strip().lower()
    if allow_zero and t == "0":
        return timedelta(0)
    m = _SPAN_RE.match(t)
    if m is None or int(m[1]) == 0:
        raise ValueError("use a number followed by m, h or d (e.g. 30m, 4h, 14d)"
                         + (", or 0" if allow_zero else ""))
    return int(m[1]) * _SPAN_UNITS[m[2]]


def parse_duration(text: str) -> timedelta | None:
    """Run length: 'until-stopped' -> None, otherwise a span ('15m', '8h', '7d')."""
    if text.strip().lower() == UNTIL_STOPPED:
        return None
    try:
        return parse_span(text)
    except ValueError:
        raise ValueError(f"use '{UNTIL_STOPPED}' or a number followed by m, h or d "
                         "(15m, 30m, 1h, 6h, 8h, 7d, ...)") from None


def format_span(d: timedelta) -> str:
    minutes = int(d.total_seconds()) // 60
    if minutes == 0:
        return "0"
    if minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    return f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes}m"


def format_duration(d: timedelta | None) -> str:
    return UNTIL_STOPPED if d is None else format_span(d)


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


def parse_council(v: Any) -> tuple[AIModelSettings, ...]:
    """["anthropic:claude-opus-5-5", "openrouter:vendor/model", ...]; Anthropic
    members need a known price, since a council's cost must be counted."""
    if not isinstance(v, list) or not all(isinstance(m, str) for m in v):
        raise TypeError('must be a list like ["anthropic:claude-opus-5-5", "openrouter:deepseek/deepseek-v4.1-flash"]')
    lo, hi = COUNCIL_SIZE
    if not lo <= len(v) <= hi:
        raise ValueError(f"must have {lo} to {hi} members")
    members = []
    for m in v:
        provider, _, model = m.strip().partition(":")
        if provider not in (AIProvider.ANTHROPIC, AIProvider.OPENROUTER) or not model:
            raise ValueError(f"{m!r}: each member is anthropic:<model> or openrouter:<vendor/model>")
        p = AIProvider(provider)
        if not model_fits(p, model):
            raise ValueError(f"{m!r}: that model ID doesn't fit {provider}")
        known = KNOWN_PRICES.get(model)
        if p == AIProvider.ANTHROPIC and known is None:
            raise ValueError(f"{m!r}: no known prices for this Claude model")
        members.append(AIModelSettings(p, model, Effort.MEDIUM,
                                       ModelPrice(*(Decimal(x) for x in known)) if known else None))
    return tuple(members)


def _duration(v: Any) -> timedelta | None:
    return parse_duration(_str(v))


def _span(v: Any) -> timedelta:
    return parse_span(_str(v))


def _span_or_zero(v: Any) -> timedelta:
    return parse_span(str(v) if v == 0 else _str(v), allow_zero=True)


def _symbol_list(v: Any) -> tuple[str, ...]:
    if not isinstance(v, list) or not all(isinstance(s, str) for s in v):
        raise TypeError('must be a list of strings, e.g. ["SOLUSDT"]')
    return tuple(s.strip().upper() for s in v)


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

    def has(self, key: str) -> bool:
        return key in self._raw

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
    if s.has("symbols"):
        s.get("symbols", [], lambda v: v)
        r.problems.append('market.symbols: moved to [universe]; use source = "fixed" and symbols = [...] there')
    market = MarketSettings(endpoint=s.get("endpoint", "binance", _enum(Endpoint)))
    s.done()

    s = r.section("universe")
    universe = UniverseSettings(
        source=s.get("source", "binance_volume", _enum(UniverseSource)),
        top_n=s.get("top_n", 10, _int, lambda n: 1 <= n <= 50, "between 1 and 50"),
        min_volume_usd=s.get("min_volume_usd", "50000000", _decimal, lambda d: d >= 0, "0 or more"),
        include=s.get("include", [], _symbol_list),
        exclude=s.get("exclude", [], _symbol_list),
        refresh=s.get("refresh", "24h", _span, lambda t: t >= timedelta(hours=1), "at least 1h"),
        symbols=s.get("symbols", [], _symbol_list),
    )
    s.done()

    s = r.section("strategy")
    style = s.get("style", "swing", _enum(Style))
    preset = PRESETS[style]
    strategy = StrategySettings(
        style=style,
        min_hold=s.get("min_hold", format_span(preset.min_hold), _span_or_zero),
        max_hold=s.get("max_hold", format_span(preset.max_hold), _span),
        exit=s.get("exit", preset.exit.value, _enum(ExitMethod)),
        take_profit_guidance=preset.take_profit_guidance,
        min_run=preset.min_run,
    )
    s.done()

    s = r.section("goal")
    benchmark = s.get("benchmark", "beat_hold", _enum(Benchmark))
    target_pct = s.get("target_pct", None, lambda v: None if v is None else _decimal(v),
                       lambda d: d is None or d > 0, "greater than 0")
    goal = GoalSettings(benchmark=benchmark, target_pct=target_pct)
    s.done()

    s = r.section("fees")
    fees = FeeSettings(
        rate=s.get("rate", "0.001", _decimal, lambda d: 0 <= d < Decimal("0.05"),
                   "between 0 and 0.05 (0.001 = 0.1 %)"),
        slippage_bps=s.get("slippage_bps", "2", _decimal, lambda d: 0 <= d <= 500, "between 0 and 500"),
    )
    s.done()

    s = r.section("ai")
    provider = s.get("provider", DEFAULT_PROVIDER.value, _enum(AIProvider))
    model = s.get("model", DEFAULT_MODELS.get(provider, provider.value), _str)
    given = [s.get(k, None, lambda v: None if v is None else _decimal(v), lambda d: d is None or d >= 0, "0 or more")
             for k in PRICE_KEYS]
    price = None
    if all(v is not None for v in given):
        price = ModelPrice(*(v for v in given if v is not None))
    elif any(v is not None for v in given):
        r.problems.append("ai: give all four of " + ", ".join(PRICE_KEYS) + " or none")
    elif model in KNOWN_PRICES:
        price = ModelPrice(*(Decimal(x) for x in KNOWN_PRICES[model]))
    effort = s.get("effort", "medium", _enum(Effort))
    members = s.get("council", list(DEFAULT_COUNCIL), parse_council)
    ai = AIModelSettings(
        provider=provider,
        model=model,
        effort=effort,
        price=price,
        members=tuple(dataclasses.replace(m, effort=effort) for m in members),
    )
    ai_budget = AIBudget(
        max_cost_per_day_usd=s.get("max_cost_per_day_usd", "5", _decimal, lambda d: d >= 0, "0 or more"),
        min_seconds_between_reviews=s.get("min_seconds_between_reviews", 120, _int, lambda n: n >= 0, "0 or more"),
    )
    s.done()

    s = r.section("triggers")      # defaults come from the style (DESIGN.md 7.1)
    triggers = TriggerSettings(
        candle_close=s.get("candle_close", preset.candle_close, _one_of(*BINANCE_INTERVALS)),
        price_move_pct=s.get("price_move_pct", str(preset.price_move_pct), _decimal,
                             lambda d: 0 < d <= 100, "greater than 0 and at most 100"),
        heartbeat_minutes=s.get("heartbeat_minutes", preset.heartbeat_minutes, _int, _positive_int,
                                "greater than 0"),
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
        max_stop_loss_pct=s.get("max_stop_loss_pct", str(preset.max_stop_loss_pct), _decimal,
                                lambda d: 0 < d < 100, "greater than 0 and less than 100"),
        min_profit_to_cost_ratio=s.get("min_profit_to_cost_ratio", "2", _decimal, lambda d: d >= 1, "1 or more"),
        max_orders_per_hour=s.get("max_orders_per_hour", preset.max_orders_per_hour, _int, _positive_int,
                                  "greater than 0"),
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
    q = account.quote_asset
    for key, values in (("symbols", universe.symbols), ("include", universe.include), ("exclude", universe.exclude)):
        for sym in values:
            if not sym.isalnum() or not sym.endswith(q) or sym == q:
                r.problems.append(f"universe.{key}: {sym!r} must be a coin traded against {q}, e.g. BTC{q}")
        if len(set(values)) != len(values):
            r.problems.append(f"universe.{key}: contains duplicates")
    if universe.source == UniverseSource.FIXED and not universe.symbols:
        r.problems.append('universe.symbols: required when source = "fixed"')
    if universe.source != UniverseSource.FIXED and universe.symbols:
        r.problems.append('universe.symbols: only used when source = "fixed" (use include to add coins)')
    if strategy.min_hold >= strategy.max_hold:
        r.problems.append("strategy.min_hold must be shorter than strategy.max_hold")
    if goal.benchmark == Benchmark.TARGET and goal.target_pct is None:
        r.problems.append('goal.target_pct: required when benchmark = "target"')
    if goal.benchmark != Benchmark.TARGET and goal.target_pct is not None:
        r.problems.append('goal.target_pct: only used when benchmark = "target"')
    if ai.provider == AIProvider.OPENROUTER and "/" not in ai.model:
        r.problems.append(f'ai.model: {ai.model!r} is not an OpenRouter model ID; use one like "openai/gpt-5" '
                          "(see https://openrouter.ai/models)")
    if ai.provider == AIProvider.ANTHROPIC and ai.price is None and not r.problems:
        r.problems.append(f"ai: no known prices for model {ai.model!r}; add " + ", ".join(PRICE_KEYS)
                          + " (USD per million tokens) so the AI cost can be tracked")
    if risk.max_trade_pct > risk.max_position_pct:
        r.problems.append("risk.max_trade_pct must not be larger than risk.max_position_pct")

    if r.problems:
        raise PlanError(source, r.problems)

    plan = Plan(account=account, market=market, universe=universe, strategy=strategy, goal=goal,
                fees=fees, ai_budget=ai_budget,
                triggers=triggers, approval=approval, risk=risk, run=run)
    return AppConfig(plan=plan, ai=ai, ui=ui)
