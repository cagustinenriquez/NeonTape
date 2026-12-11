"""What a live dashboard shows beyond the terminal port (DESIGN.md 12.2, D29). Pure, no I/O."""
from dataclasses import dataclass
from decimal import Decimal

from neontape.domain.decision import DecisionRecord
from neontape.domain.trading import Fill


@dataclass(frozen=True, slots=True)
class RunStatus:
    running: bool
    stop_reason: str
    now_ms: int
    started_ms: int
    ends_at_ms: int | None              # None: until stopped
    feed_connected: bool
    feed_detail: str


@dataclass(frozen=True, slots=True)
class CoinTicker:
    symbol: str
    name: str                           # "Bitcoin"; the base asset when the exchange gives no name (D30)
    tradable: bool                      # in the current universe; otherwise only held coins can be sold
    last: Decimal | None
    bid: Decimal | None
    ask: Decimal | None
    spread_bps: Decimal | None
    closes: tuple[Decimal, ...]         # the last one-minute closes, oldest first


@dataclass(frozen=True, slots=True)
class Dashboard:
    run: RunStatus
    coins: tuple[CoinTicker, ...]
    fills: tuple[Fill, ...]             # this session, oldest first
    decisions: tuple[DecisionRecord, ...]   # this session's latest reviews, oldest first
    equity_line: tuple[tuple[int, Decimal], ...]    # (time_ms, equity), about the last 5 minutes
