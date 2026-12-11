"""Report data: positions and the session result (DESIGN.md 7.3, 8). Pure, no I/O."""
from dataclasses import dataclass, field
from decimal import Decimal

from neontape.domain.decision import AIUsage
from neontape.domain.plan import Benchmark


MIN_PACE_HOURS = 1      # shorter runs show no pace: a few minutes say nothing about a day


@dataclass(frozen=True, slots=True)
class PositionLine:
    symbol: str
    quantity: Decimal
    avg_entry: Decimal
    price: Decimal | None
    value: Decimal
    unrealized: Decimal
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    trailing: bool = False
    hold_until_ms: int | None = None


@dataclass(frozen=True, slots=True)
class ClosedTrade:
    """A filled sell: realized P&L after both fees (the buy fee is in the cost)."""
    order_id: str
    symbol: str
    time_ms: int
    pnl: Decimal


@dataclass(frozen=True, slots=True)
class TradeStats:
    closed: tuple[ClosedTrade, ...]
    buys: int                           # filled buy orders
    sells: int                          # filled sell orders
    volume: Decimal                     # traded value, quote asset

    @property
    def wins(self) -> tuple[ClosedTrade, ...]:
        return tuple(t for t in self.closed if t.pnl > 0)

    @property
    def losses(self) -> tuple[ClosedTrade, ...]:
        return tuple(t for t in self.closed if t.pnl <= 0)

    @property
    def win_rate_pct(self) -> Decimal | None:
        return Decimal(len(self.wins)) / len(self.closed) * 100 if self.closed else None

    @property
    def avg_win(self) -> Decimal | None:
        w = self.wins
        return sum((t.pnl for t in w), Decimal(0)) / len(w) if w else None

    @property
    def avg_loss(self) -> Decimal | None:
        lo = self.losses
        return sum((t.pnl for t in lo), Decimal(0)) / len(lo) if lo else None

    @property
    def best(self) -> ClosedTrade | None:
        return max(self.closed, key=lambda t: t.pnl, default=None)

    @property
    def worst(self) -> ClosedTrade | None:
        return min(self.closed, key=lambda t: t.pnl, default=None)


@dataclass(frozen=True, slots=True)
class CoinLine:
    symbol: str
    buys: int
    sells: int
    realized: Decimal
    fees: Decimal                       # quote asset


@dataclass(frozen=True, slots=True)
class EquityCurve:
    samples: tuple[Decimal, ...]        # about one per minute, oldest first
    low: Decimal
    low_ms: int
    peak: Decimal
    peak_ms: int
    max_drawdown_pct: Decimal           # largest fall from a running peak during the session
    drawdown_from_ms: int
    drawdown_to_ms: int


@dataclass(frozen=True, slots=True)
class AIReport:
    maker: str                          # "claude" or "rule_based"
    model: str
    reviews: int
    failed: int                         # no usable answer: counted as hold
    executed: int                       # actions that went through
    rejected: int                       # actions refused by validation or the risk check
    holds: int
    usage: AIUsage
    cost: Decimal


@dataclass(frozen=True, slots=True)
class SessionReport:
    started_ms: int
    ended_ms: int
    start_equity: Decimal
    end_equity: Decimal
    fees_paid: Decimal
    ai_cost: Decimal
    fills: int
    realized_pnl: Decimal
    positions: list[PositionLine]
    baselines: dict[str, Decimal]       # name -> return in %
    benchmark: Benchmark
    target_pct: Decimal | None
    account_start: Decimal
    quote_asset: str
    stop_reason: str
    style: str = ""
    fees_due: Decimal = Decimal(0)              # selling fees for coins still held (deducted in equity)
    trades: TradeStats = TradeStats((), 0, 0, Decimal(0))
    coins: tuple[CoinLine, ...] = ()
    curve: EquityCurve | None = None
    exits: dict[str, int] = field(default_factory=dict)     # engine exits by kind
    risk_rejections: int = 0
    risk_events: tuple[str, ...] = ()
    ai: AIReport | None = None
    setting_changes: tuple[str, ...] = ()      # from the Controls panel, "HH:MM UTC  change; change" (D31)

    @property
    def result(self) -> Decimal:
        return self.end_equity - self.start_equity - self.ai_cost

    @property
    def result_pct(self) -> Decimal:
        return self.result / self.start_equity * 100 if self.start_equity else Decimal(0)

    @property
    def hours(self) -> Decimal:
        return Decimal(max(0, self.ended_ms - self.started_ms)) / 3_600_000

    @property
    def pct_per_hour(self) -> Decimal | None:
        """The result spread evenly over the run (D33): compares runs of different lengths.
        None for runs too short to say anything."""
        return self.result_pct / self.hours if self.hours >= MIN_PACE_HOURS else None

    @property
    def pct_per_day(self) -> Decimal | None:
        per_hour = self.pct_per_hour
        return per_hour * 24 if per_hour is not None else None

    @property
    def unrealized(self) -> Decimal:
        return sum((p.unrealized for p in self.positions), Decimal(0))

    @property
    def gross(self) -> Decimal:
        """The change in equity before trading fees and AI cost (DESIGN.md 8)."""
        return self.end_equity - self.start_equity + self.fees_paid + self.fees_due

    @property
    def fee_share_pct(self) -> Decimal | None:
        """Fees (paid and due) as a share of the gross result; None if there was no gross profit."""
        return (self.fees_paid + self.fees_due) / self.gross * 100 if self.gross > 0 else None

    @property
    def account_pct(self) -> Decimal:
        return (self.end_equity / self.account_start - 1) * 100 if self.account_start else Decimal(0)

    @property
    def verdict(self) -> tuple[bool, str]:
        if self.benchmark == Benchmark.BEAT_CASH:
            return self.result_pct > 0, "beat holding cash (0 %)"
        if self.benchmark == Benchmark.TARGET:
            assert self.target_pct is not None
            return self.result_pct >= self.target_pct, f"reach the +{self.target_pct} % target"
        hold = self.baselines.get("hold the coins")
        if hold is None:
            return self.result_pct > 0, "beat holding the coins (no prices: compared with cash)"
        return self.result_pct > hold, f"beat holding the coins ({hold:+.2f} %)"
