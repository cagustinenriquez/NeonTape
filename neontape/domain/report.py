"""Report data: positions and the session result (DESIGN.md 7.3, 8). Pure, no I/O."""
from dataclasses import dataclass
from decimal import Decimal

from neontape.domain.plan import Benchmark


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

    @property
    def result(self) -> Decimal:
        return self.end_equity - self.start_equity - self.ai_cost

    @property
    def result_pct(self) -> Decimal:
        return self.result / self.start_equity * 100 if self.start_equity else Decimal(0)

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
