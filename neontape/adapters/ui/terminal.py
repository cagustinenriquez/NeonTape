"""Terminal commands: manual trading while a run is going (M2, M3).

Reads lines from stdin without blocking the event loop and drives the
TradingApp port. The full terminal dashboard comes in M5.
"""
import asyncio
import logging
import sys
from decimal import Decimal, InvalidOperation

from datetime import datetime

from neontape.application.report import format_report
from neontape.domain.risk import Level
from neontape.domain.trading import Order, OrderRejected, OrderType
from neontape.ports.inbound import TradingApp

log = logging.getLogger(__name__)

HELP = """Commands (COIN can be BTC or BTCUSDT; amounts in USD):
  buy COIN USD [@ PRICE] [sl L] [tp L]
                                  buy for USD at market, or a limit order at PRICE     e.g. buy BTC 100 sl 3% tp 8%
                                  L is a price or a % from the entry; without sl/tp the style's
                                  maximum stop-loss and lowest take-profit are used
  sell COIN all|N%|QTY [@ PRICE]  sell all, a share, or a coin quantity                 e.g. sell ETH 50%
  levels COIN [sl L] [tp L]       move a position's stop-loss / take-profit (% from the current bid)
  cancel ID|all                   cancel an open limit order
  orders                          list open orders
  portfolio  (or p)               cash, equity, positions and their exit levels
  risk                            drawdown, daily result, order rate, kill switch
  ai                              AI reviews, cost and the last decision
  review                          ask the AI for a review now
  resume                          clear the kill switch
  report                          the session report so far
  stop                            end the run (same as Ctrl+C)
  help"""


def _decimal(text: str, what: str) -> Decimal:
    try:
        d = Decimal(text.replace(",", ""))
    except InvalidOperation:
        raise OrderRejected(f"{what} must be a number, not {text!r}") from None
    if d <= 0:
        raise OrderRejected(f"{what} must be greater than 0")
    return d


def _level(text: str, what: str) -> Level:
    if text.endswith("%"):
        return Level(_decimal(text[:-1], what), True)
    return Level(_decimal(text, what), False)


def _split_levels(args: list[str]) -> tuple[list[str], Level | None, Level | None]:
    """Take `sl X` and `tp Y` out of the arguments."""
    rest, found = [], {}
    i = 0
    while i < len(args):
        key = args[i].lower()
        if key in ("sl", "tp"):
            if i + 1 >= len(args):
                raise OrderRejected(f"give a price or a percentage after {key}")
            found[key] = _level(args[i + 1], "stop-loss" if key == "sl" else "take-profit")
            i += 2
        else:
            rest.append(args[i])
            i += 1
    return rest, found.get("sl"), found.get("tp")


def _num(d: Decimal | None) -> str:
    return f"{d.normalize():,f}" if d is not None else "-"


def format_order(o: Order) -> str:
    price = f" @ {o.limit_price.normalize():f}" if o.type == OrderType.LIMIT and o.limit_price else ""
    levels = (f"  sl {_num(o.stop_loss)} tp {_num(o.take_profit)}"
              if o.stop_loss is not None or o.take_profit is not None else "")
    return (f"{o.id}  {o.side.value} {o.quantity.normalize():f} {o.symbol} {o.type.value}{price}{levels}"
            f"  [{o.status.value}]")


class TerminalCommands:
    def __init__(self, app: TradingApp):
        self._app = app
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        loop.add_reader(sys.stdin.fileno(), self._on_input)
        print("Type 'help' for commands.", flush=True)

    def detach(self) -> None:
        if self._loop is not None:
            self._loop.remove_reader(sys.stdin.fileno())
            self._loop = None

    def _on_input(self) -> None:
        line = sys.stdin.readline()
        if line == "":              # end of input (e.g. piped stdin): stop listening
            self.detach()
            return
        task = asyncio.get_running_loop().create_task(self._run(line))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, line: str) -> None:
        try:
            out = await self.handle(line)
        except OrderRejected as e:
            out = f"rejected: {e}"
        if out:
            print(out, flush=True)

    def _symbol(self, coin: str) -> str:
        c, q = coin.upper(), self._app.quote_asset
        return c if c.endswith(q) and c != q else c + q

    @staticmethod
    def _split_price(args: list[str]) -> tuple[list[str], Decimal | None]:
        if "@" in args:
            i = args.index("@")
            if i + 1 >= len(args):
                raise OrderRejected("give a price after @")
            return args[:i], _decimal(args[i + 1], "price")
        for i, a in enumerate(args):
            if a.startswith("@") and len(a) > 1:
                return args[:i], _decimal(a[1:], "price")
        return args, None

    async def handle(self, line: str) -> str:
        words = line.strip().split()
        if not words:
            return ""
        cmd, args = words[0].lower(), words[1:]
        if cmd == "help":
            return HELP
        if cmd == "buy":
            args, sl, tp = _split_levels(args)
            args, limit = self._split_price(args)
            if len(args) != 2:
                return "usage: buy COIN USD [@ PRICE] [sl L] [tp L]"
            o = await self._app.buy(self._symbol(args[0]), _decimal(args[1], "USD amount"), limit, sl, tp)
            return format_order(o)
        if cmd == "levels":
            args, sl, tp = _split_levels(args)
            if len(args) != 1 or (sl is None and tp is None):
                return "usage: levels COIN [sl L] [tp L]"
            p = self._app.set_levels(self._symbol(args[0]), sl, tp)
            return f"{p.symbol}: stop {_num(p.stop_loss)}{' (trailing)' if p.trailing else ''}, " \
                   f"take-profit {_num(p.take_profit)}"
        if cmd == "risk":
            r = self._app.risk_status()
            lines = [f"equity {r.equity:,.2f}, peak {r.peak:,.2f}, drawdown {r.drawdown_pct:.2f} %",
                     f"today {r.day_pct:+.2f} % (day started at {r.day_start:,.2f})"
                     + ("  DAILY LOSS LIMIT HIT: no buys until tomorrow (UTC)" if r.daily_limit_hit else ""),
                     f"orders in the last hour: {r.orders_last_hour}/{r.max_orders_per_hour}",
                     f"kill switch: ACTIVE ({r.kill_reason}); type 'resume' to clear" if r.kill_switch
                     else "kill switch: off"]
            return "\n".join(lines)
        if cmd == "review":
            return "review requested" if self._app.review_now() else "no AI in this run ([ai] provider = none)"
        if cmd == "ai":
            a = self._app.ai_status()
            if a.maker == "none":
                return "no AI in this run ([ai] provider = none)"
            lines = [f"{a.maker}: {a.reviews} review(s) this session{' (reviewing now)' if a.reviewing else ''}, "
                     f"cost {a.cost_session:.4f} USD; today {a.cost_today:.4f} of {a.budget_per_day} USD"]
            if a.last is not None:
                when = datetime.fromtimestamp(a.last.time_ms / 1000).strftime("%H:%M:%S")
                lines.append(f"last review {when} [{a.last.trigger}]"
                             + (f" error: {a.last.error}" if a.last.error else ""))
                lines += [f"  {line}" for line in a.last.outcome.splitlines()]
            return "\n".join(lines)
        if cmd == "resume":
            if not self._app.risk_status().kill_switch:
                return "the kill switch is not active"
            self._app.resume()
            return "kill switch cleared; drawdown is measured from the current equity"
        if cmd == "sell":
            args, limit = self._split_price(args)
            if len(args) != 2:
                return "usage: sell COIN all|N%|QTY [@ PRICE]"
            symbol, amount = self._symbol(args[0]), args[1].lower()
            if amount == "all":
                o = await self._app.sell(symbol, fraction=Decimal(1), limit_price=limit)
            elif amount.endswith("%"):
                pct = _decimal(amount[:-1], "percentage")
                if pct > 100:
                    return "percentage must be at most 100"
                o = await self._app.sell(symbol, fraction=pct / 100, limit_price=limit)
            else:
                o = await self._app.sell(symbol, quantity=_decimal(amount, "quantity"), limit_price=limit)
            return format_order(o)
        if cmd == "cancel":
            if args == ["all"]:
                return f"cancelled {await self._app.cancel_all()} order(s)"
            if len(args) != 1:
                return "usage: cancel ID|all"
            return "cancelled " + format_order(await self._app.cancel(args[0]))
        if cmd == "orders":
            orders = self._app.open_orders()
            return "\n".join(format_order(o) for o in orders) if orders else "no open orders"
        if cmd in ("portfolio", "p"):
            return self._portfolio()
        if cmd == "report":
            return format_report(self._app.report())
        if cmd == "stop":
            self._app.stop("stopped by user")
            return "stopping..."
        return f"unknown command {cmd!r}; type 'help'"

    def _portfolio(self) -> str:
        q = self._app.quote_asset
        cash, equity, positions = self._app.portfolio()
        lines = [f"cash {cash:,.2f} {q}   equity {equity:,.2f} {q}"]
        for p in positions:
            pct = p.unrealized / (p.value - p.unrealized) * 100 if p.value - p.unrealized else Decimal(0)
            price = f"{p.price.normalize():,f}" if p.price is not None else "-"
            lines.append(f"  {p.symbol:<10} {p.quantity.normalize():>14,f}  entry {p.avg_entry:,.4f}  now {price}"
                         f"  value {p.value:,.2f}  {p.unrealized:+,.2f} ({pct:+.2f} %)")
            until = (datetime.fromtimestamp(p.hold_until_ms / 1000).strftime("%Y-%m-%d %H:%M")
                     if p.hold_until_ms is not None else "-")
            lines.append(f"  {'':<10} stop {_num(p.stop_loss)}{' (trailing)' if p.trailing else ''}"
                         f"  take-profit {_num(p.take_profit)}  max_hold until {until}")
        orders = self._app.open_orders()
        if orders:
            lines.append("open orders:")
            lines += [f"  {format_order(o)}" for o in orders]
        return "\n".join(lines)
