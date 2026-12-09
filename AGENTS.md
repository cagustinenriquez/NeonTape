# AGENTS.md

Instructions for AI coding agents (Claude Code, Codex, and others) and for people working in this repository. Several agents may work here at the same time; follow these rules so your work fits with theirs.

## What this project is

NeonTape is a **paper-trading simulator**. A user starts with X USD (simulated), and an AI (Claude) decides crypto trades using **live public Binance market data**. Every trade is simulated with realistic fees, spread and exchange rules. No real money, no real exchange account.

**[DESIGN.md](DESIGN.md) is the source of truth** for what the system does and how it is structured. Read it before you change anything.

## Current state

- Design phase. The milestones and their status are in DESIGN.md, section 13.
- `neontape/`, `tests/`, `requirements.txt` and `server.py` contain an early draft of the market-data part, written before the design existed. It will be reworked in M0/M1. Don't build on it without checking it against DESIGN.md.
- `client.py`, `market.proto` and `_backup_pre_hex/` hold the original gRPC price feed, which is shelved (decision D3).

## Hard rules

1. **Paper trading only.** Never add code that places real orders, calls authenticated Binance endpoints (`/api/v3/order`, `/sapi/...`), or reads a Binance API key or secret. Use only public market-data endpoints.
2. **Money is `Decimal`.** Never use `float` for prices, quantities, balances or fees in `domain/` or `application/`. Convert to float only at the edges (UI display, wire formats).
3. **Imports point inward.** `domain` imports nothing outside `domain`. `application` imports `domain` and `ports`. Adapters import the core. Only `main.py` (the composition root) imports adapters. The core must never import `websockets`, `anthropic`, `fastapi`, `httpx`, `sqlite3`, `grpc`, etc.
4. **Every fill pays fees.** The simulator never allows free trades. Tests may set the fee to 0 only when that is what they are testing.
5. **Time comes from the `Clock` port.** Never call `time.time()`, `datetime.now()` or `asyncio.sleep()` directly in the core; backtests depend on this.
6. **The AI's output is untrusted.** Validate it (schema, symbols, amounts) and send it through the risk check. The AI must never be able to change risk limits, configuration or approval mode.
7. **Tests never call real services.** The default test run must pass offline: no Binance, no Anthropic. Anthropic calls cost real money. Use recorded data and the `scripted` decision maker. Mark live tests with `@pytest.mark.live`; they are opt-in.
8. **No secrets in the repository.** Anthropic credentials come from `ant auth login` or the `ANTHROPIC_API_KEY` environment variable. `.env` files are ignored by git and never committed.
9. **Log every AI decision** with its trigger, response, risk outcome, tokens and cost (DESIGN.md, section 8).

## How to work here

- **Design before code.** Implement only what DESIGN.md describes. If a task needs behaviour or an interface that isn't there, propose the change, ask the user, and then update DESIGN.md (including the decisions log) before you code it.
- **Changing a port is a design change.** Other agents' code depends on the Protocols in `ports/`. Record port changes in the DESIGN.md decisions log.
- **Stay in your lane.** Work on one milestone or module at a time. Don't refactor, reformat or rename files outside your task.
- **Claim your work.** When you start a milestone, set its status in DESIGN.md section 13 to `in progress (<who>)`; set it to `done` when it is finished and tested.
- **Tests come with code.** New core logic gets unit tests in `tests/unit/`. Adapters get tests with recorded or fake data in `tests/adapters/`.
- **Finish cleanly.** Before you hand back, run the tests and the type checker (commands below) and report the result honestly, failures included.
- **Version control:** the project is moving to git (M0). After that, use one branch per task and never commit directly to `main`.

## Commands

M0 will create these; until then they may not work yet.

```bash
# setup
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"            # add ",web" for the web dashboard
ant auth login                     # or: export ANTHROPIC_API_KEY=...  (needed only for the Claude decision maker)

# check
pytest                             # offline unit and adapter tests
pytest -m live                     # opt-in: hits Binance / Anthropic
mypy neontape

# run
python -m neontape run --plan plan.toml                 # live Binance data, UI chosen in plan.toml
python -m neontape run --plan plan.toml --mock          # fake prices, no internet
python -m neontape run --plan plan.toml --ui web        # web dashboard on localhost:8080
python -m neontape run --plan plan.toml --duration 1h   # 15m | 30m | 1h | 6h | 8h | until-stopped (default)
```

## Code style

- Python 3.12+ (developed on 3.14), asyncio, type hints everywhere; the code must pass mypy.
- Domain objects are `@dataclass(frozen=True, slots=True)` where that makes sense.
- Ports are `typing.Protocol` classes in `neontape/ports/`.
- Use small modules with one responsibility. Docstrings explain *why*, not what the code obviously does.
- Configuration goes in `plan.toml` (read with `tomllib`). No magic numbers in code; risk and fee defaults live in config.
- Use the `logging` module, not `print`, except in UI adapters.

## Calling Claude (DecisionMaker adapter)

- Use the official `anthropic` Python SDK (`AsyncAnthropic`) only; no raw HTTP and no compatibility shims.
- Default model: `claude-opus-5-5`; model and effort come from `plan.toml`. Don't change the default model without the user's approval.
- Use structured output (`output_config.format`) for the decision JSON. Check `stop_reason` before you read the content; a refusal or invalid output counts as **hold**.
- Use prompt caching for the stable system prompt, and record `usage` from every response to compute cost.
