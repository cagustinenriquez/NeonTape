"""Terminal commands: manual trading while a run is going (M2).

Reads lines from stdin without blocking the event loop and drives the
TradingApp port. The full terminal dashboard comes in M5.
"""
import asyncio
import logging
import sys
from decimal import Decimal, InvalidOperation

from neontape.application.report import format_report
from neontape.domain.trading import Order, OrderRejected, OrderType
from neontape.ports.inbound import TradingApp

log = logging.getLogger(__name__)

HELP = """Commands (COIN can be BTC or BTCUSDT; amounts in USD):
  buy COIN USD [@ PRICE]          buy for USD at market, or a limit order at PRICE     e.g. buy BTC 100
  sell COIN all|N%|QTY [@ PRICE]  sell all, a share, or a coin quantity                 e.g. sell ETH 50%
  cancel ID|all                   cancel an open limit order
  orders                          list open orders
  portfolio  (or p)               cash, equity and positions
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


def format_order(o: Order) -> str:
    price = f" @ {o.limit_price.normalize():f}" if o.type == OrderType.LIMIT and o.limit_price else ""
    return (f"{o.id}  {o.side.value} {o.quantity.normalize():f} {o.symbol} {o.type.value}{price}"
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
            args, limit = self._split_price(args)
            if len(args) != 2:
                return "usage: buy COIN USD [@ PRICE]"
            o = await self._app.buy(self._symbol(args[0]), _decimal(args[1], "USD amount"), limit)
            return format_order(o)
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
        orders = self._app.open_orders()
        if orders:
            lines.append("open orders:")
            lines += [f"  {format_order(o)}" for o in orders]
        return "\n".join(lines)
