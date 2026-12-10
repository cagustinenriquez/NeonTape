"""SQLite repository (DESIGN.md 11). Decimals are stored as TEXT so they stay exact.

One database file holds one account. Writes are small and infrequent, so the
standard library's synchronous sqlite3 is used directly.
"""
import sqlite3
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from neontape.domain.account import Account, Position
from neontape.domain.decision import AIUsage, DecisionRecord
from neontape.domain.trading import Fill, Order, OrderStatus, OrderType, Origin, Side

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS balances (asset TEXT PRIMARY KEY, amount TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS positions (
    symbol TEXT PRIMARY KEY, base_asset TEXT NOT NULL, quantity TEXT NOT NULL,
    cost TEXT NOT NULL, opened_ms INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY, symbol TEXT NOT NULL, side TEXT NOT NULL, type TEXT NOT NULL,
    quantity TEXT NOT NULL, limit_price TEXT, created_ms INTEGER NOT NULL, origin TEXT NOT NULL,
    reason TEXT NOT NULL, status TEXT NOT NULL, closed_ms INTEGER);
CREATE TABLE IF NOT EXISTS fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL, symbol TEXT NOT NULL,
    side TEXT NOT NULL, price TEXT NOT NULL, quantity TEXT NOT NULL, fee TEXT NOT NULL,
    fee_asset TEXT NOT NULL, time_ms INTEGER NOT NULL, maker INTEGER NOT NULL, realized_pnl TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS equity_snapshots (time_ms INTEGER PRIMARY KEY, equity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, started_ms INTEGER NOT NULL, ended_ms INTEGER,
    start_equity TEXT NOT NULL, end_equity TEXT, summary TEXT NOT NULL, report TEXT);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, time_ms INTEGER NOT NULL, trigger TEXT NOT NULL,
    maker TEXT NOT NULL, model TEXT NOT NULL, snapshot_summary TEXT NOT NULL, response TEXT NOT NULL,
    outcome TEXT NOT NULL, error TEXT NOT NULL, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
    cache_read_tokens INTEGER NOT NULL, cache_write_tokens INTEGER NOT NULL, cost_usd TEXT NOT NULL,
    latency_ms INTEGER NOT NULL);
"""


# Columns added after the first schema; existing databases get them on open.
MIGRATIONS = {
    "positions": [("stop_loss", "TEXT"), ("take_profit", "TEXT"), ("trail_pct", "TEXT"),
                  ("high_water", "TEXT"), ("hold_until_ms", "INTEGER")],
    "orders": [("stop_loss", "TEXT"), ("take_profit", "TEXT")],
}
ORDER_COLUMNS = ("id, symbol, side, type, quantity, limit_price, created_ms, origin, reason, status, closed_ms, "
                 "stop_loss, take_profit")
POSITION_COLUMNS = "symbol, base_asset, quantity, cost, opened_ms, stop_loss, take_profit, trail_pct, high_water, " \
                   "hold_until_ms"


def _d(v: object) -> Decimal | None:
    return None if v is None else Decimal(str(v))


def _s(v: Decimal | None) -> str | None:
    return None if v is None else str(v)


class SqliteRepository:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.executescript(SCHEMA)
        for table, columns in MIGRATIONS.items():
            have = {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns:
                if name not in have:
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def _meta(self, key: str) -> str | None:
        row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def load(self) -> tuple[Account, list[Order]] | None:
        quote = self._meta("quote_asset")
        if quote is None:
            return None
        account = Account(quote_asset=quote, starting_usd=Decimal(self._meta("starting_usd") or "0"),
                          created_ms=int(self._meta("created_ms") or 0))
        account.balances = {a: Decimal(v) for a, v in self._db.execute("SELECT asset, amount FROM balances")}
        account.positions = {
            r[0]: Position(r[0], r[1], Decimal(r[2]), Decimal(r[3]), int(r[4]), _d(r[5]), _d(r[6]), _d(r[7]),
                           _d(r[8]), None if r[9] is None else int(r[9]))
            for r in self._db.execute(f"SELECT {POSITION_COLUMNS} FROM positions")}
        orders = [self._order(r) for r in self._db.execute(
            f"SELECT {ORDER_COLUMNS} FROM orders WHERE status = ?", (OrderStatus.OPEN.value,))]
        return account, orders

    @staticmethod
    def _order(r: tuple[object, ...]) -> Order:
        return Order(id=str(r[0]), symbol=str(r[1]), side=Side(str(r[2])), type=OrderType(str(r[3])),
                     quantity=Decimal(str(r[4])), limit_price=None if r[5] is None else Decimal(str(r[5])),
                     created_ms=int(str(r[6])), origin=Origin(str(r[7])), reason=str(r[8]), status=OrderStatus(str(r[9])),
                     closed_ms=None if r[10] is None else int(str(r[10])),
                     stop_loss=_d(r[11]), take_profit=_d(r[12]))

    def create(self, account: Account) -> None:
        with self._db:
            self._db.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", [
                ("quote_asset", account.quote_asset), ("starting_usd", str(account.starting_usd)),
                ("created_ms", str(account.created_ms)), ("next_order", "1")])
            self._write_account(account)

    def next_order_id(self) -> str:
        with self._db:
            n = int(self._meta("next_order") or "1")
            self._db.execute("UPDATE meta SET value = ? WHERE key = 'next_order'", (str(n + 1),))
        return f"o{n}"

    def record(self, account: Account, orders: Sequence[Order], fills: Sequence[tuple[Fill, Decimal]]) -> None:
        with self._db:
            for o in orders:
                self._db.execute(
                    f"INSERT OR REPLACE INTO orders ({ORDER_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (o.id, o.symbol, o.side.value, o.type.value, str(o.quantity), _s(o.limit_price),
                     o.created_ms, o.origin.value, o.reason, o.status.value, o.closed_ms,
                     _s(o.stop_loss), _s(o.take_profit)))
            for f, pnl in fills:
                self._db.execute(
                    "INSERT INTO fills (order_id, symbol, side, price, quantity, fee, fee_asset, time_ms, maker, "
                    "realized_pnl) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (f.order_id, f.symbol, f.side.value, str(f.price), str(f.quantity), str(f.fee), f.fee_asset,
                     f.time_ms, int(f.maker), str(pnl)))
            self._write_account(account)

    def _write_account(self, account: Account) -> None:
        self._db.execute("DELETE FROM balances")
        self._db.executemany("INSERT INTO balances VALUES (?, ?)",
                             [(a, str(v)) for a, v in account.balances.items() if v != 0])
        self._db.execute("DELETE FROM positions")
        self._db.executemany(f"INSERT INTO positions ({POSITION_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             [(p.symbol, p.base_asset, str(p.quantity), str(p.cost), p.opened_ms,
                               _s(p.stop_loss), _s(p.take_profit), _s(p.trail_pct), _s(p.high_water),
                               p.hold_until_ms)
                              for p in account.positions.values()])

    def save_account(self, account: Account) -> None:
        with self._db:
            self._write_account(account)

    def get_state(self, key: str) -> str | None:
        return self._meta(f"state.{key}")

    def set_state(self, values: dict[str, str]) -> None:
        with self._db:
            self._db.executemany("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                                 [(f"state.{k}", v) for k, v in values.items()])

    def order_times_since(self, since_ms: int) -> list[int]:
        """Creation times of orders placed by the user or the AI (not engine exits)."""
        return [int(r[0]) for r in self._db.execute(
            "SELECT created_ms FROM orders WHERE created_ms >= ? AND origin != ?", (since_ms, Origin.SYSTEM.value))]

    def save_decision(self, r: DecisionRecord) -> None:
        u = r.usage
        with self._db:
            self._db.execute(
                "INSERT INTO decisions (time_ms, trigger, maker, model, snapshot_summary, response, outcome, error, "
                "input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, latency_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (r.time_ms, r.trigger, r.maker, r.model, r.snapshot_summary, r.response, r.outcome, r.error,
                 u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_write_tokens, str(r.cost_usd),
                 r.latency_ms))

    def recent_decisions(self, n: int) -> list[DecisionRecord]:
        rows = self._db.execute(
            "SELECT time_ms, trigger, maker, model, snapshot_summary, response, outcome, error, input_tokens, "
            "output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, latency_ms "
            "FROM decisions ORDER BY id DESC LIMIT ?", (n,)).fetchall()
        return [DecisionRecord(int(r[0]), r[1], r[2], r[3], r[4], r[5], r[6], r[7],
                               AIUsage(int(r[8]), int(r[9]), int(r[10]), int(r[11])), Decimal(r[12]), int(r[13]))
                for r in reversed(rows)]

    def save_equity(self, time_ms: int, equity: Decimal) -> None:
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO equity_snapshots VALUES (?, ?)", (time_ms, str(equity)))

    def start_session(self, time_ms: int, start_equity: Decimal, summary: str) -> int:
        with self._db:
            cur = self._db.execute("INSERT INTO sessions (started_ms, start_equity, summary) VALUES (?, ?, ?)",
                                   (time_ms, str(start_equity), summary))
        return int(cur.lastrowid or 0)

    def end_session(self, session_id: int, time_ms: int, end_equity: Decimal, report: str) -> None:
        with self._db:
            self._db.execute("UPDATE sessions SET ended_ms = ?, end_equity = ?, report = ? WHERE id = ?",
                             (time_ms, str(end_equity), report, session_id))
