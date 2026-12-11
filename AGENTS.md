# AGENTS.md

Instructions for AI coding agents (Claude Code, Codex, and others) and for people working in this repository. Several agents may work here at the same time; follow these rules so your work fits with theirs.

## What this project is

NeonTape is a **paper-trading simulator**. A user starts with X USD (simulated), and an AI (Claude) decides crypto trades using **live public Binance market data**. Every trade is simulated with realistic fees, spread and exchange rules. No real money, no real exchange account.

**[DESIGN.md](DESIGN.md) is the source of truth** for what the system does and how it is structured. Read it before you change anything.

## Current state

- The MVP path is implemented: M0, M1, M1b, M2, M3, M4 (auto approval) and M5 (end-of-run report) are done. The Claude adapter has not yet been run against the real API. `neontape run` checks the plan, picks the coins (DESIGN.md 4.1), streams live prices (or mock prices with `--mock`), opens the paper account (`--db`, default `data/account.db`), accepts typed buy and sell commands (with stop-loss and take-profit) through the risk check, enforces the exits and the kill switch, lets the AI trade (`--ai anthropic|openrouter|council|rule_based|none`, `--model`), and ends with a session report (trades, fees, drawdown, AI cost, verdict). Next: the items left out of the MVP (DESIGN.md 13.1).
- Market data code: `domain/market.py` (types), `ports/outbound.py` (`MarketDataFeed`, `ExchangeRulesProvider`, `CoinListProvider`, `Clock`), `application/market_state.py` and `market_data.py`, `adapters/market/binance.py`, `coin_lists.py` and `mock.py`.
- Universe, style and goal: `domain/universe.py` (filters), `domain/strategy.py` (style presets), `domain/plan.py`, `application/universe.py`, `config.py`.
- Paper trading: `domain/trading.py` (orders, fills, fees, filters), `domain/account.py`, `domain/report.py`, `application/trading.py`, `application/app.py` (session, `TradingApp` port), `application/report.py` (`SessionTracker`, `format_report`), `adapters/broker/paper.py`, `adapters/storage/sqlite.py`, `adapters/ui/terminal.py`.
- Risk: `domain/risk.py` (the rules as pure functions, exit levels, trailing stop), `application/risk.py` (`RiskManager`: peak equity, daily limit, kill switch, order rate); `TradingService` runs the checks and the engine exits.
- AI: `domain/decision.py` (snapshot, actions, parsing, cost), `domain/indicators.py`, `application/snapshot.py`, `application/decisions.py` (`DecisionCycle`: triggers, budget, validation, execution, decision log), `adapters/ai/prompt.py` (shared prompt and schema), `adapters/ai/claude.py`, `adapters/ai/openrouter.py`, `adapters/ai/rule_based.py`.
- Web dashboard (M6, D29): the page is `front/` (Vue, included; no build step), the server is `adapters/ui/web.py` (FastAPI + uvicorn, 127.0.0.1 only, API in DESIGN.md 12.2); `TradingApp.dashboard()` and `domain/dashboard.py` give it what the terminal didn't need.
- Controls panel (D31): `domain/controls.py` (adjustable settings, bounds that must match `config.py`), `Plan.preferences` (`AIPreferences`), `TradingApp.controls/update_controls/reset_controls`; running parts get the new plan through `set_plan` or their settings attribute.
- Council (M8, D34): `domain/council.py` (agreement rules), `application/council.py` (`CouncilDecisionMaker`: round 1, round 2 on disagreement, trade only what all members propose); `Snapshot.peer_answers` carries the other answers into round 2. `--ai council`, members in `[ai] council`. The Controls panel switches between the council and one model (D35, `TradingApp.choose_ai`).
- Milestone status: DESIGN.md, section 13.
- There is no test suite yet; the user deferred tests and CI (D13). The type checker (mypy, strict) is the required check for now.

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
- **Tests:** deferred for now (D13); don't add a test suite or CI unless the user asks. When tests are added, core logic gets unit tests in `tests/unit/` and adapters get tests with recorded or fake data in `tests/adapters/`.
- **Finish cleanly.** Before you hand back, run `mypy neontape` (and the tests, once they exist) and report the result honestly, failures included.
- **Git:** one branch per task (e.g. `m1-market-data`); never commit directly to `main`.

## Commands

```bash
# setup
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev,web]"        # ",web" adds FastAPI and uvicorn for the web dashboard
cp plan.example.toml plan.toml     # plan.toml is git-ignored; edit it freely
export OPENROUTER_API_KEY=...      # the default AI (OpenRouter); for Claude instead: ant auth login or ANTHROPIC_API_KEY

# check
mypy neontape                      # strict; must pass
# pytest / pytest -m live          # later, when tests are added (D13)

# run
neontape run                                            # same as python -m neontape run --plan plan.toml
python -m neontape run --plan plan.toml                 # live Binance data, UI chosen in plan.toml
python -m neontape run --plan plan.toml --mock          # fake prices, no internet
python -m neontape run --plan plan.toml --db data/test.db   # a separate paper account
python -m neontape run --plan plan.toml --ui web        # web dashboard on http://127.0.0.1:8080 (page in front/)
python -m neontape run --plan plan.toml --duration 1h   # 15m | 30m | 1h | 6h | 8h | until-stopped (default)
scripts/overnight.sh [8h] [options]                     # unattended: keeps the PC awake, logs to data/logs/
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
- The default decision maker is OpenRouter with `deepseek/deepseek-v4.1-flash` (D27). With `provider = "anthropic"` the default model is `claude-opus-5-5`. Model and effort come from `plan.toml`. Don't change the defaults without the user's approval.
- Use structured output (`output_config.format`) for the decision JSON. Check `stop_reason` before you read the content; a refusal or invalid output counts as **hold**.
- Use prompt caching for the stable system prompt, and record `usage` from every response to compute cost.

## Calling other models (OpenRouter adapter, D26)

- `adapters/ai/openrouter.py` calls OpenRouter's chat-completions HTTP API with `httpx`. The key comes only from `OPENROUTER_API_KEY`.
- Keep the prompt, snapshot text and answer schema in `adapters/ai/prompt.py`, shared with Claude, so every model gets the same input.
- Request structured output when the model supports it (from OpenRouter's public model list); always parse and validate the answer; anything else counts as hold. Cost is `usage.cost` from each response.
- Don't route Claude through OpenRouter by default: the direct adapter has prompt caching and exact cost.
