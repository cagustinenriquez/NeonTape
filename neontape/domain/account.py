"""The paper account: balances, positions and their cost (DESIGN.md 8). Pure, no I/O.

Fees are charged as on Binance: in the asset received. A buy of Q coins gives
Q × (1 − fee) coins; a sell gives quantity × price × (1 − fee) in the quote asset.
"""
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from neontape.domain.market import SymbolRules
from neontape.domain.trading import Fill, Order, OrderStatus, Side


@dataclass(slots=True)
class Position:
    symbol: str
    base_asset: str
    quantity: Decimal           # coins held (after fees)
    cost: Decimal               # quote spent on them, fees included
    opened_ms: int
    # Exit levels, enforced by the engine (DESIGN.md 5.6, 7.2)
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    trail_pct: Decimal | None = None    # trailing exit: distance of the stop below the highest bid
    high_water: Decimal | None = None   # highest bid since entry (trailing exit)
    hold_until_ms: int | None = None    # max_hold deadline

    @property
    def avg_entry(self) -> Decimal:
        return self.cost / self.quantity if self.quantity else Decimal(0)


@dataclass(slots=True)
class Account:
    quote_asset: str
    starting_usd: Decimal
    created_ms: int
    balances: dict[str, Decimal] = field(default_factory=dict)
    positions: dict[str, Position] = field(default_factory=dict)

    def balance(self, asset: str) -> Decimal:
        return self.balances.get(asset, Decimal(0))

    def available(self, asset: str, open_orders: Iterable[Order], base_of: Mapping[str, str]) -> Decimal:
        """Balance minus what open limit orders hold back."""
        held = Decimal(0)
        for o in open_orders:
            if o.status != OrderStatus.OPEN:
                continue
            kind, amount = o.reserved()
            if (kind == "quote" and asset == self.quote_asset) or (kind == "base" and base_of.get(o.symbol) == asset):
                held += amount
        return self.balance(asset) - held

    def apply_fill(self, fill: Fill, rules: SymbolRules) -> Decimal:
        """Update balances and the position; return the realized P&L (sells only)."""
        base, quote = rules.base_asset, self.quote_asset
        if fill.side == Side.BUY:
            received = fill.quantity - (fill.fee if fill.fee_asset == base else Decimal(0))
            self.balances[quote] = self.balance(quote) - fill.notional
            self.balances[base] = self.balance(base) + received
            pos = self.positions.get(fill.symbol)
            if pos is None:
                self.positions[fill.symbol] = Position(fill.symbol, base, received, fill.notional, fill.time_ms)
            else:
                pos.quantity += received
                pos.cost += fill.notional
            return Decimal(0)

        proceeds = fill.notional - (fill.fee if fill.fee_asset == quote else Decimal(0))
        self.balances[base] = self.balance(base) - fill.quantity
        self.balances[quote] = self.balance(quote) + proceeds
        pos = self.positions.get(fill.symbol)
        if pos is None or pos.quantity <= 0:
            return proceeds
        share = min(Decimal(1), fill.quantity / pos.quantity)
        cost_sold = pos.cost * share
        pos.quantity -= fill.quantity
        pos.cost -= cost_sold
        if pos.quantity < rules.step_size or pos.quantity <= 0:
            # Leftover below the exchange's step can't be sold ("dust"): the position is
            # closed; the dust stays in the balance and still counts in equity.
            cost_sold += pos.cost
            del self.positions[fill.symbol]
        return proceeds - cost_sold

    def equity(self, bids: Mapping[str, Decimal], fee_rate: Decimal, symbol_of: Mapping[str, str]) -> Decimal:
        """Cash + every coin at bid minus the selling fee (what you'd actually get)."""
        total = self.balance(self.quote_asset)
        for asset, qty in self.balances.items():
            if asset == self.quote_asset or qty == 0:
                continue
            bid = bids.get(symbol_of.get(asset, ""))
            if bid is not None:
                total += qty * bid * (1 - fee_rate)
        return total
