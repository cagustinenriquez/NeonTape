"""Indicators for the AI snapshot (DESIGN.md 5.2). Computed in code, so the AI
gets the same numbers every time instead of estimating them. Pure, no I/O.

Each function returns None when there isn't enough history.
"""
from collections.abc import Sequence
from decimal import Decimal

from neontape.domain.market import Candle


def pct_change(old: Decimal, new: Decimal) -> Decimal:
    return (new / old - 1) * 100 if old else Decimal(0)


def sma(closes: Sequence[Decimal], n: int) -> Decimal | None:
    if len(closes) < n or n <= 0:
        return None
    return sum(closes[-n:], Decimal(0)) / n


def rsi(closes: Sequence[Decimal], n: int = 14) -> Decimal | None:
    """Wilder's RSI over the last n changes, seeded with a simple average."""
    if len(closes) < n + 1:
        return None
    changes = [b - a for a, b in zip(closes, closes[1:])]
    gains = [max(c, Decimal(0)) for c in changes]
    losses = [max(-c, Decimal(0)) for c in changes]
    avg_gain = sum(gains[:n], Decimal(0)) / n
    avg_loss = sum(losses[:n], Decimal(0)) / n
    for g, l in zip(gains[n:], losses[n:]):
        avg_gain = (avg_gain * (n - 1) + g) / n
        avg_loss = (avg_loss * (n - 1) + l) / n
    if avg_loss == 0:
        return Decimal(100) if avg_gain > 0 else Decimal(50)
    return 100 - 100 / (1 + avg_gain / avg_loss)


def return_over(hourly: Sequence[Candle], hours: int, price: Decimal) -> Decimal | None:
    """Change from the open `hours` hourly candles ago to `price`. The last
    candle may still be open, so it counts as the current hour."""
    if len(hourly) < hours:
        return None
    return pct_change(hourly[-hours].open, price)


def volatility(hourly: Sequence[Candle], hours: int = 24) -> Decimal | None:
    """Standard deviation of hourly returns, in %."""
    closes = [c.close for c in hourly]
    if len(closes) < hours + 1:
        return None
    rets = [pct_change(a, b) for a, b in zip(closes[-hours - 1:], closes[-hours:])]
    mean = sum(rets, Decimal(0)) / len(rets)
    return (sum(((r - mean) ** 2 for r in rets), Decimal(0)) / len(rets)).sqrt()


def volume_ratio(candles: Sequence[Candle], n: int = 20) -> Decimal | None:
    """Volume of the last closed candle compared with the average of the n before it."""
    closed = [c for c in candles if c.closed]
    if len(closed) < n + 1:
        return None
    avg = sum((c.volume for c in closed[-n - 1:-1]), Decimal(0)) / n
    return closed[-1].volume / avg if avg else None
