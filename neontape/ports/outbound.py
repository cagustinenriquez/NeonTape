"""Driven ports: what the core needs from the outside world (DESIGN.md 9.2).
Changing a Protocol here is a design change: record it in DESIGN.md."""
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Protocol

from neontape.domain.account import Account
from neontape.domain.decision import DecisionRecord, DecisionResult, Snapshot
from neontape.domain.market import Candle, MarketEvent, SymbolRules
from neontape.domain.trading import Fill, Order

MarketEventSink = Callable[[MarketEvent], None]


class MarketDataFeed(Protocol):
    async def stream(self, symbols: Sequence[str], sink: MarketEventSink) -> None:
        """Push live trades, quotes and 1m candles for `symbols` into `sink`
        until cancelled. Reconnects by itself and reports every connection
        change as a FeedStatus event. Returning or raising means the feed is dead."""
        ...

    async def recent_candles(self, symbol: str, limit: int, interval: str = "1m") -> list[Candle]:
        """The last `limit` candles of `interval` (e.g. "1m", "1h"), oldest first;
        the newest may still be open. Raises MarketError if they can't be fetched."""
        ...


class ExchangeRulesProvider(Protocol):
    async def rules(self, symbols: Sequence[str]) -> dict[str, SymbolRules]:
        """Filters for each symbol. Raises UnknownSymbols for symbols the
        exchange doesn't list, MarketError if the exchange can't be reached."""
        ...

    async def quote_volumes_24h(self, quote_asset: str) -> dict[str, Decimal]:
        """24h traded volume, in the quote asset, of every symbol quoted in it."""
        ...

    async def asset_tags(self) -> dict[str, frozenset[str]]:
        """Exchange tags per base asset (e.g. "stablecoin", "bStocks").
        Best effort: returns {} if the exchange doesn't provide them."""
        ...

    async def asset_names(self) -> dict[str, str]:
        """Full name per base asset ("BTC" -> "Bitcoin"), for display (D30).
        Best effort: returns {} if the exchange doesn't provide them."""
        ...


class CoinListProvider(Protocol):
    async def ranked_coins(self, limit: int) -> list[str]:
        """Up to `limit` base assets ("BTC", "ETH", ...), best first.
        Raises MarketError if the list can't be fetched."""
        ...


class Clock(Protocol):
    def now_ms(self) -> int: ...

    async def sleep(self, seconds: float) -> None: ...


class Broker(Protocol):
    """Where orders go. The only adapter is the paper broker (DESIGN.md 6, D1)."""

    async def submit(self, order: Order) -> list[Fill]:
        """Accept an order. Returns any fills that happen immediately (market
        orders, marketable limits); raises OrderRejected if it can't execute."""
        ...

    async def cancel(self, order_id: str) -> bool:
        """Cancel an open order; False if it isn't open."""
        ...

    def on_market_event(self, event: MarketEvent) -> list[Fill]:
        """Called for every market event; returns fills that happened since
        (e.g. a resting limit order the market traded through)."""
        ...


class Repository(Protocol):
    """Persistent storage for the account (DESIGN.md 11)."""

    def load(self) -> tuple[Account, list[Order]] | None:
        """The account and its open orders, or None if none exists yet."""
        ...

    def create(self, account: Account) -> None: ...

    def next_order_id(self) -> str: ...

    def record(self, account: Account, orders: Sequence[Order], fills: Sequence[tuple[Fill, Decimal]]) -> None:
        """Save changed orders, new fills (with their realized P&L) and the
        resulting balances and positions, in one transaction."""
        ...

    def save_account(self, account: Account) -> None:
        """Save balances and positions only (e.g. after a trailing stop moved)."""
        ...

    def get_state(self, key: str) -> str | None:
        """Small persistent values such as the risk state (peak equity, kill switch)."""
        ...

    def set_state(self, values: dict[str, str]) -> None: ...

    def order_times_since(self, since_ms: int) -> list[int]:
        """Creation times of non-system orders since `since_ms` (order-rate limit)."""
        ...

    def save_decision(self, record: DecisionRecord) -> None: ...

    def recent_decisions(self, n: int) -> list[DecisionRecord]:
        """The last `n` decisions, oldest first (the AI's memory, DESIGN.md 5.2)."""
        ...

    def save_equity(self, time_ms: int, equity: Decimal) -> None: ...

    def start_session(self, time_ms: int, start_equity: Decimal, summary: str) -> int: ...

    def end_session(self, session_id: int, time_ms: int, end_equity: Decimal, report: str) -> None: ...


class DecisionMaker(Protocol):
    """Decides what to do given a snapshot (DESIGN.md 5.3). Adapters: claude,
    rule_based. Must not raise for model problems: a failed or refused call
    returns a DecisionResult with `decision = None` and the error."""

    @property
    def name(self) -> str: ...

    async def decide(self, snapshot: Snapshot) -> DecisionResult: ...
