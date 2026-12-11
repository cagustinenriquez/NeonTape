"""Builds the snapshot the decision maker sees (DESIGN.md 5.2).

Prices and the book come from MarketState (live). Longer candles (hourly for
the returns and volatility, the review candle for SMA, RSI and volume) are
fetched from the feed's history when the review runs (D24).
"""
import asyncio
import logging
from collections.abc import Collection, Sequence
from datetime import timedelta
from decimal import Decimal

from neontape.application.trading import TradingService
from neontape.domain.decision import CoinView, OrderView, PastDecision, PositionView, Snapshot
from neontape.domain.indicators import return_over, rsi, sma, volatility, volume_ratio
from neontape.domain.market import Candle, MarketError
from neontape.domain.plan import Plan
from neontape.domain.trading import Origin
from neontape.ports.outbound import Clock, MarketDataFeed

log = logging.getLogger(__name__)

HISTORY_CANDLES = 60        # enough for SMA 50 and 24h of hourly returns
CANDLES_SHOWN = 24          # review candles included in the snapshot per coin


class SnapshotBuilder:
    def __init__(self, plan: Plan, trading: TradingService, feed: MarketDataFeed, clock: Clock):
        self._plan = plan
        self._trading = trading
        self._feed = feed
        self._clock = clock

    def set_plan(self, plan: Plan) -> None:
        self._plan = plan

    async def _history(self, symbol: str, interval: str) -> list[Candle]:
        try:
            return await self._feed.recent_candles(symbol, HISTORY_CANDLES, interval)
        except MarketError as e:
            log.warning("no %s candles for %s: %s", interval, symbol, e)
            return []

    async def _coin(self, symbol: str, tradable: bool) -> CoinView | None:
        t, fees = self._trading, self._trading.fees
        quote, rules = t.quote(symbol), t.rules(symbol)
        if quote is None or rules is None:
            return None
        review = self._plan.triggers.candle_close
        hourly = await self._history(symbol, "1h")
        candles = hourly if review == "1h" else await self._history(symbol, review)
        closes = [c.close for c in candles if c.closed]
        price = t.last_price(symbol) or quote.mid
        return CoinView(
            symbol=symbol, price=price, bid=quote.bid, ask=quote.ask, spread_bps=quote.spread_bps,
            round_trip_pct=fees.round_trip_pct(quote), min_notional=rules.min_notional,
            change_1h_pct=return_over(hourly, 1, price), change_4h_pct=return_over(hourly, 4, price),
            change_24h_pct=return_over(hourly, 24, price), volatility_1h_pct=volatility(hourly),
            sma20=sma(closes, 20), sma50=sma(closes, 50), rsi14=rsi(closes), volume_ratio=volume_ratio(candles),
            candles=tuple(candles[-CANDLES_SHOWN:]), tradable=tradable)

    async def build(self, triggers: Sequence[str], tradable: Collection[str], overdue: Sequence[str],
                    past: Sequence[PastDecision], journal: str, start_equity: Decimal) -> Snapshot:
        t, plan = self._trading, self._plan
        acct, now = t.account, self._clock.now_ms()
        held = set(acct.positions)
        symbols = [s for s in tradable] + sorted(held - set(tradable))
        coins = [c for c in await asyncio.gather(*(self._coin(s, s in tradable) for s in symbols)) if c is not None]

        positions = []
        for s, p in sorted(acct.positions.items()):
            bid = t.price(s)
            value = t.fees.liquidation_value(p.quantity, bid) if bid is not None else Decimal(0)
            positions.append(PositionView(
                symbol=s, quantity=p.quantity, avg_entry=p.avg_entry, bid=bid, value=value,
                unrealized_pct=(value / p.cost - 1) * 100 if p.cost else Decimal(0), opened_ms=p.opened_ms,
                stop_loss=p.stop_loss, take_profit=p.take_profit, trailing=p.trail_pct is not None,
                hold_until_ms=p.hold_until_ms, min_hold_until_ms=p.opened_ms + _ms(plan.strategy.min_hold)))
        orders = [OrderView(o.id, o.symbol, o.side.value, o.quantity, o.limit_price, o.created_ms,
                            o.origin == Origin.AI) for o in t.open_orders()]
        risk = t.risk
        equity = t.equity()
        status = risk.status(equity)
        return Snapshot(
            time_ms=now, triggers=tuple(triggers), review_interval=plan.triggers.candle_close,
            strategy=plan.strategy, goal=plan.goal, risk=plan.risk, fee_rate=plan.fees.rate,
            equity=equity, cash=acct.balance(acct.quote_asset), cash_available=t.cash_available(),
            start_equity=start_equity, peak_equity=status.peak, kill_switch=status.kill_switch,
            daily_limit_hit=status.daily_limit_hit,
            orders_left_this_hour=max(0, status.max_orders_per_hour - status.orders_last_hour),
            positions=tuple(positions), orders=tuple(orders), coins=tuple(coins), overdue=tuple(overdue),
            past=tuple(past), journal=journal, quote_asset=acct.quote_asset,
            preferences=plan.preferences)


def _ms(t: timedelta) -> int:
    return int(t.total_seconds() * 1000)
