"""Web dashboard (DESIGN.md 12.2, D29): serves the page in front/ and its API from the trading process.

FastAPI and uvicorn run on the session's asyncio loop and listen on 127.0.0.1 only. Every
command goes through the TradingApp port, so the web page gets the same validation and risk
check as the terminal. Numbers go out as floats (display only) and come in as text -> Decimal.
"""
import asyncio
import contextlib
import dataclasses
import json
import logging
import socket
from datetime import timedelta
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from decimal import Decimal, InvalidOperation
from enum import Enum
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from neontape.domain.controls import Controls, ControlsRejected
from neontape.domain.plan import Activity, AIPreferences, Plan, RiskAppetite, Speed
from neontape.domain.report import SessionReport
from neontape.domain.risk import Level
from neontape.domain.trading import Order, OrderRejected
from neontape.ports.inbound import TradingApp

log = logging.getLogger(__name__)

HOST = "127.0.0.1"
LOCAL_NAMES = ("127.0.0.1", "localhost")
STATE_EVERY_SECONDS = 1.0
FINAL_GRACE_SECONDS = 5.0           # how long open pages get to receive the final report
SHUTDOWN_SECONDS = 2
MAX_BODY_BYTES = 10_000


class WebSetupError(Exception):
    pass


class BadRequest(ValueError):
    pass


# --- turning domain objects into JSON ------------------------------------------

def plain(value: Any) -> Any:
    """Dataclasses, enums and Decimals -> JSON-ready values (floats for display)."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, timedelta):
        return int(value.total_seconds())
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def order_json(o: Order) -> dict[str, Any]:
    out: dict[str, Any] = plain(o)
    return out


def report_json(r: SessionReport) -> dict[str, Any]:
    out: dict[str, Any] = plain(r)
    won, rule = r.verdict
    t = r.trades
    out.update(
        result=float(r.result), result_pct=float(r.result_pct), unrealized=float(r.unrealized),
        hours=float(r.hours), pct_per_hour=plain(r.pct_per_hour), pct_per_day=plain(r.pct_per_day),
        account_pct=float(r.account_pct), verdict={"won": won, "rule": rule},
        trades={**plain(t), "wins": len(t.wins), "win_rate_pct": plain(t.win_rate_pct),
                "avg_win": plain(t.avg_win), "avg_loss": plain(t.avg_loss),
                "best": plain(t.best), "worst": plain(t.worst)},
    )
    return out


def state_json(app: TradingApp, plan: Plan) -> dict[str, Any]:
    """Everything the page shows, in the shape front/app.js expects."""
    board = app.dashboard()
    cash, equity, positions = app.portfolio()
    report, ai, strategy, controls = app.report(), app.ai_status(), plan.strategy, app.controls()
    current = controls.current
    limits = {**plain(plan.risk), **{k: plain(getattr(current, k)) for k in RISK_LIMITS}}
    decisions = [{"time_ms": d.time_ms, "trigger": d.trigger, "outcome": d.outcome, "error": d.error,
                  "cost_usd": float(d.cost_usd), "latency_ms": d.latency_ms} for d in board.decisions]
    return {
        "status": {
            **plain(board.run),
            "coins": plain(board.coins),
            "strategy": {"style": strategy.style.value, "take_profit_guidance": plain(strategy.take_profit_guidance)},
            "risk": limits,
        },
        "account": {"cash": float(cash), "equity": float(equity), "positions": plain(positions)},
        "orders": [order_json(o) for o in app.open_orders()],
        "decisions": decisions,
        "fills": plain(board.fills),
        "risk": plain(app.risk_status()),
        "ai": {"maker": ai.maker, "model": report.ai.model if report.ai else "", "reviews": ai.reviews,
               "reviewing": ai.reviewing, "cost_today": float(ai.cost_today),
               "cost_session": float(ai.cost_session), "budget_per_day": float(ai.budget_per_day)},
        "report": report_json(report),
        "equity_line": plain(board.equity_line),
        "controls": plain(controls),
    }


# --- reading commands -----------------------------------------------------------

def _decimal(body: dict[str, Any], key: str, required: bool = True) -> Decimal | None:
    v = body.get(key)
    if v is None or v == "":
        if required:
            raise BadRequest(f"{key} is missing")
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise BadRequest(f"{key} must be a number")
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        raise BadRequest(f"{key} must be a number") from None
    if not d.is_finite() or d <= 0:
        raise BadRequest(f"{key} must be a number above 0")
    return d


RISK_LIMITS = ("max_trade_pct", "max_position_pct", "min_cash_reserve_pct", "max_stop_loss_pct",
               "max_orders_per_hour", "daily_loss_limit_pct", "max_drawdown_pct")


def _number(v: Any, key: str) -> Decimal:
    """Any finite number, read as text; the domain checks the bounds."""
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise BadRequest(f"{key} must be a number")
    try:
        d = Decimal(str(v).strip())
    except InvalidOperation:
        raise BadRequest(f"{key} must be a number") from None
    if not d.is_finite():
        raise BadRequest(f"{key} must be a number")
    return d


def _whole(v: Any, key: str) -> int:
    d = _number(v, key)
    if d != d.to_integral_value():
        raise BadRequest(f"{key} must be a whole number")
    return int(d)


def _coins(v: Any, key: str) -> tuple[str, ...]:
    if not isinstance(v, list) or not all(isinstance(s, str) for s in v):
        raise BadRequest(f"{key} must be a list of coins")
    return tuple(dict.fromkeys(s.strip().upper() for s in v if s.strip()))


def controls_from(body: dict[str, Any], current: Controls) -> Controls:
    """The values in the body over the current ones; what the body leaves out stays."""
    changes: dict[str, Any] = {}
    for key in ("max_trade_pct", "max_position_pct", "min_cash_reserve_pct", "max_stop_loss_pct",
                "daily_loss_limit_pct", "max_drawdown_pct", "price_move_pct", "max_cost_per_day_usd"):
        if key in body:
            changes[key] = _number(body[key], key)
    for key in ("max_orders_per_hour", "heartbeat_minutes", "min_seconds_between_reviews"):
        if key in body:
            changes[key] = _whole(body[key], key)
    for key in ("min_hold", "max_hold"):                    # seconds
        if key in body:
            changes[key] = timedelta(seconds=_whole(body[key], key))
    if "candle_close" in body:
        if not isinstance(body["candle_close"], str):
            raise BadRequest("candle_close must be text such as 1h")
        changes["candle_close"] = body["candle_close"]
    unknown = set(body) - set(changes) - {"preferences"}
    if unknown:
        raise BadRequest("unknown setting: " + ", ".join(sorted(unknown)))
    prefs = body.get("preferences")
    if prefs is not None:
        if not isinstance(prefs, dict):
            raise BadRequest("preferences must be an object")
        p = current.preferences
        try:
            appetite = RiskAppetite(prefs.get("risk_appetite", p.risk_appetite.value))
            activity = Activity(prefs.get("activity", p.activity.value))
            speed = Speed(prefs.get("speed", p.speed.value))
        except ValueError as e:
            raise BadRequest(str(e)) from None
        note = prefs.get("note", p.note)
        if not isinstance(note, str):
            raise BadRequest("note must be text")
        changes["preferences"] = AIPreferences(
            appetite, activity, speed,
            _coins(prefs["focus"], "focus") if "focus" in prefs else p.focus,
            _coins(prefs["avoid"], "avoid") if "avoid" in prefs else p.avoid,
            note.strip())
    return dataclasses.replace(current, **changes)


def _needed(body: dict[str, Any], key: str) -> Decimal:
    d = _decimal(body, key)
    assert d is not None
    return d


def _level(body: dict[str, Any], key: str) -> Level | None:
    d = _decimal(body, key, required=False)
    return Level(d, True) if d is not None else None


def _text(body: dict[str, Any], key: str) -> str:
    v = body.get(key)
    if not isinstance(v, str) or not v.isalnum() or len(v) > 40:
        raise BadRequest(f"{key} is missing or not valid")
    return v


def _symbol(body: dict[str, Any]) -> str:
    return _text(body, "symbol").upper()


class _Server(uvicorn.Server):
    """Leaves Ctrl+C to the trading app: it stops the run, and the run stops the server."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


class WebDashboard:
    def __init__(self, app: TradingApp, plan: Plan, front: Path, port: int):
        if not (front / "index.html").is_file():
            raise WebSetupError(f"the dashboard page is missing: {front / 'index.html'}")
        self._app, self._plan, self._front, self._port = app, plan, front, port
        self._accepting = True
        self._final: str | None = None
        self._ended = asyncio.Event()
        self._clients = 0
        self._server: _Server | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self._port}"

    # --- lifecycle ------------------------------------------------------------
    async def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((HOST, self._port))
        except OSError as e:
            sock.close()
            raise WebSetupError(f"cannot open the dashboard on port {self._port}: {e.strerror}. "
                                f"Set [ui] web_port to a free port.") from None
        config = uvicorn.Config(self._build(), log_level="warning", access_log=False,
                                timeout_graceful_shutdown=SHUTDOWN_SECONDS, lifespan="off")
        self._server = _Server(config)
        self._task = asyncio.create_task(self._server.serve(sockets=[sock]), name="web")
        log.info("dashboard: %s", self.url)

    def stop_commands(self) -> None:
        """The run is ending: the page still updates, but no new commands."""
        self._accepting = False

    async def publish_final(self, report: SessionReport) -> None:
        """Send the final report to open pages and give them a moment to receive it."""
        self._final = json.dumps(report_json(report))
        self._ended.set()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + FINAL_GRACE_SECONDS
        while self._clients and loop.time() < deadline:
            await asyncio.sleep(0.2)

    async def close(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, SHUTDOWN_SECONDS + 3)
            except (TimeoutError, asyncio.CancelledError):
                self._task.cancel()
            except Exception as e:
                log.warning("dashboard server: %s", e)

    # --- the HTTP app ---------------------------------------------------------------
    def _build(self) -> FastAPI:
        api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        app = self._app

        @api.middleware("http")
        async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
            host = request.headers.get("host", "")
            if host.rsplit(":", 1)[0] not in LOCAL_NAMES:      # DNS rebinding: only local names
                return JSONResponse({"error": "use http://127.0.0.1 or http://localhost"}, 403)
            if request.method == "POST":
                kind = request.headers.get("content-type", "").split(";")[0].strip()
                if kind != "application/json":                  # forms from other pages can't send this
                    return JSONResponse({"error": "send JSON"}, 415)
                origin = request.headers.get("origin")
                if origin is not None and origin != f"http://{host}":
                    return JSONResponse({"error": "commands only from the dashboard page"}, 403)
            return await call_next(request)

        def command(path: str, handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]) -> None:
            async def endpoint(request: Request) -> Response:
                if not self._accepting:
                    return JSONResponse({"error": "the run is ending"}, 409)
                raw = await request.body()
                if len(raw) > MAX_BODY_BYTES:
                    return JSONResponse({"error": "request too large"}, 413)
                try:
                    body = json.loads(raw) if raw.strip() else {}
                    if not isinstance(body, dict):
                        raise BadRequest("send a JSON object")
                    return JSONResponse(await handler(body))
                except json.JSONDecodeError:
                    return JSONResponse({"error": "not valid JSON"}, 400)
                except (BadRequest, OrderRejected, ControlsRejected) as e:
                    return JSONResponse({"error": str(e)}, 400)
            api.add_api_route(path, endpoint, methods=["POST"])

        async def buy(b: dict[str, Any]) -> dict[str, Any]:
            o = await app.buy(_symbol(b), _needed(b, "quote_amount"), _decimal(b, "limit_price", False),
                              _level(b, "stop_loss_pct"), _level(b, "take_profit_pct"))
            return {"order": order_json(o)}

        async def sell(b: dict[str, Any]) -> dict[str, Any]:
            pct = _needed(b, "percent")
            if pct > 100:
                raise BadRequest("percent must be at most 100")
            o = await app.sell(_symbol(b), fraction=pct / 100, limit_price=_decimal(b, "limit_price", False))
            return {"order": order_json(o)}

        async def levels(b: dict[str, Any]) -> dict[str, Any]:
            sl, tp = _level(b, "stop_loss_pct"), _level(b, "take_profit_pct")
            if sl is None and tp is None:
                raise BadRequest("give a stop-loss or a take-profit")
            return {"position": plain(app.set_levels(_symbol(b), sl, tp))}

        async def cancel(b: dict[str, Any]) -> dict[str, Any]:
            return {"order": order_json(await app.cancel(_text(b, "order_id")))}

        async def cancel_all(b: dict[str, Any]) -> dict[str, Any]:
            return {"cancelled": await app.cancel_all()}

        async def review(b: dict[str, Any]) -> dict[str, Any]:
            return {"requested": app.review_now()}

        async def resume(b: dict[str, Any]) -> dict[str, Any]:
            if not app.risk_status().kill_switch:
                raise BadRequest("the kill switch is not on")
            app.resume()
            return {}

        async def controls(b: dict[str, Any]) -> dict[str, Any]:
            view = app.update_controls(controls_from(b, app.controls().current))
            return {"controls": plain(view)}

        async def controls_reset(b: dict[str, Any]) -> dict[str, Any]:
            return {"controls": plain(app.reset_controls())}

        async def choose_ai(b: dict[str, Any]) -> dict[str, Any]:
            choice = b.get("choice")
            if not isinstance(choice, str) or not 0 < len(choice) <= 100:
                raise BadRequest("choice is missing or not valid")
            return {"controls": plain(app.choose_ai(choice))}     # only offered keys are accepted

        async def stop(b: dict[str, Any]) -> dict[str, Any]:
            app.stop("stopped from the dashboard")
            return {}

        for path, handler in (("/api/buy", buy), ("/api/sell", sell), ("/api/levels", levels),
                              ("/api/cancel", cancel), ("/api/cancel-all", cancel_all), ("/api/review", review),
                              ("/api/resume", resume), ("/api/stop", stop), ("/api/controls", controls),
                              ("/api/controls/reset", controls_reset), ("/api/ai", choose_ai)):
            command(path, handler)

        @api.get("/api/stream")
        async def stream(request: Request) -> StreamingResponse:
            return StreamingResponse(self._events(request), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

        api.mount("/", StaticFiles(directory=self._front, html=True), name="front")
        return api

    async def _events(self, request: Request) -> AsyncIterator[str]:
        self._clients += 1
        try:
            while True:
                if self._final is not None:
                    yield f"event: final\ndata: {self._final}\n\n"
                    return
                try:
                    data = json.dumps(state_json(self._app, self._plan))
                except Exception:
                    log.exception("dashboard: building the state failed")
                else:
                    yield f"event: state\ndata: {data}\n\n"
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._ended.wait(), STATE_EVERY_SECONDS)
                if await request.is_disconnected():
                    return
        finally:
            self._clients -= 1
