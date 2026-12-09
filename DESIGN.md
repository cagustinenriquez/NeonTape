# NeonTape: Design

Status: **draft v0.1** (2026-12-09). This document describes what we have agreed to build. If code and this document disagree, fix one of them and record the decision in the decisions log (section 14).

---

## 1. Goal

A user says: *"I have X USD. Invest it in crypto for me."* NeonTape lets an AI make the trading decisions, using live Binance market data. Every trade is **simulated**: there is no real money and no real exchange account. Fills are simulated as realistically as possible (fees, spread, minimum order sizes), so the result shows honestly whether the AI would have made or lost money.

One user for now. The requirements will be refined step by step.

## 2. Scope

| In v1 | Later | Never (unless explicitly decided) |
|---|---|---|
| Paper account starting from X USD | Backtesting on historical data | Real orders, real money, Binance API keys |
| Live Binance prices (trades, best bid/ask, candles) | Model council (several AIs vote) | Leverage, margin, futures, shorting |
| One AI decision maker (Claude) | Order book depth for slippage | Strategy advice presented as financial advice |
| Simulated exchange: fees, spread, filters | More exchanges | |
| Risk rules enforced in code | More coins, on-demand symbols | |
| Auto or manual approval of trades | | |
| Reports: P&L after fees vs. baselines | | |
| Terminal UI and web dashboard (both optional) | | |

## 3. Glossary

- **Plan**: the user's input: starting USD, allowed coins, risk limits, approval mode, AI budget.
- **Account**: cash (USDT) and coin balances, open orders, trade history.
- **Order / Fill**: a request to buy or sell, and its simulated execution.
- **Decision**: the AI's output for one review: a list of actions (buy, sell, cancel, hold), each with a reason.
- **Trigger**: an event that wakes the AI for a review (section 5.1).
- **Round-trip cost**: the cost of buying and later selling: 2 × fee + spread + slippage, as a percentage.
- **Baseline**: a do-nothing strategy used for comparison: hold cash, or buy and hold.
- **Equity**: cash + the value of all coins at the current **bid** price (what you would actually get if you sold).

## 4. How it works

```
 Binance (public data only)
        │ trades, best bid/ask, candles
        ▼
 ┌──────────────┐ trigger ┌──────────────┐ actions ┌──────────────┐ approved ┌──────────────┐
 │ Market state │───────▶│ Decision     │───────▶│ Risk check   │────────▶│ Paper broker │
 │ prices,      │         │ maker (AI)   │         │ (code, not   │ (auto or │ fills, fees, │
 │ candles,     │         │ buy/sell/    │         │  AI)         │  manual) │ filters      │
 │ indicators   │         │ hold + why   │         └──────────────┘          └──────┬───────┘
 └──────┬───────┘         └──────▲───────┘                                          ▼
        │                        │ snapshot                                 ┌──────────────┐
        │                        └──────────────────────────────────────────│ Account +    │
        │ every price update: check stop-loss / take-profit / limit orders │ history      │
        └─────────────────────────────────────────────────────────────────▶│ (SQLite)     │
                                                                            └──────┬───────┘
                                                                                   ▼
                                                              Report / terminal UI / web UI
```

Two loops run at the same time:

1. **Fast loop (code, on every price update):** update market state, fill limit orders, enforce stop-loss and take-profit levels, check the kill switch, mark equity. No AI is involved, so it is instant and costs nothing.
2. **Slow loop (AI, on triggers):** build a snapshot, ask the AI for a decision, risk-check it, approve it (automatically or by the user), and send it to the paper broker.

## 5. The decision cycle

### 5.1 When the AI is asked (triggers)
The AI should trade "whenever it finds a trade that will earn money". Calling an LLM on every price tick is too slow and too expensive, so code-based triggers decide **when to look**, and the AI decides **whether there is an opportunity**:

| Trigger | Default |
|---|---|
| A candle closes on the review timeframe | every 15m candle |
| The price moved sharply since the last review | ≥ 1.0 % |
| A position was closed by its stop-loss or take-profit | always |
| Heartbeat: nothing happened for a while | 60 min |
| The user asks for a review now (UI) | — |

Limits: at least `min_seconds_between_reviews` between two reviews, and a **daily AI budget in USD**. When the budget is used up, the AI is not called again that day. The fast loop keeps protecting open positions.

### 5.2 What the AI sees (snapshot)
- The trigger reason and the current time.
- For each allowed coin: last price, bid/ask and spread, recent candles (compact table), and indicators computed **in code**: returns over 1h/4h/24h, volatility, SMA 20/50, RSI 14, volume compared with its average.
- The portfolio: cash, positions with average entry price and unrealized P&L, open orders, active stop-loss and take-profit levels.
- Costs and rules: fee rate, round-trip cost per coin, minimum order size, and the risk limits (read-only, so its proposals fit inside them).
- Memory: the last N decisions and how they turned out, plus a short **journal** the AI writes for its next review.

### 5.3 What the AI can do
The AI answers with one **structured output** (JSON validated against a schema):

```
actions: [
  { type: "buy" | "sell", symbol, order_type: "market" | "limit",
    quote_amount_usd | quantity, limit_price?, stop_loss, take_profit,
    expected_move_pct, confidence, reason },
  { type: "cancel", order_id, reason },
  { type: "hold", reason }
]
journal: "notes for my next review"
```

v1 makes **one API call per review**; there is no tool loop. Later the AI may get tools to ask for more data.

### 5.4 The profit hurdle ("only trade if it earns after fees")
For every buy, the risk check requires:
- a `take_profit` whose distance from the entry price is ≥ `min_profit_to_cost_ratio` × the round-trip cost (default 2×);
- a `stop_loss` (when `require_stop_loss` is on), no further away than `max_stop_loss_pct`.

A trade that can't clear its own costs is rejected before it happens, and the rejection is logged with its reason.

### 5.5 Approval modes (switchable while running)
- **auto**: approved actions go straight to the paper broker.
- **manual**: actions become **proposals** in the UI, and the user approves or rejects each one. A proposal expires after `proposal_ttl_seconds`. When the user approves, the risk check runs again with current prices. If the price has moved more than the allowed amount since the proposal, it is marked stale and not executed.

### 5.6 Exits enforced by the engine
Stop-loss and take-profit levels are stored with the position and executed by the **fast loop**, without waiting for the AI. The AI can move them in a later review, but only within the risk rules.

### 5.7 AI errors
If the AI response is invalid, refused (`stop_reason == "refusal"`), times out or fails, the cycle counts as **hold**, the error is logged, and the next trigger tries again. The AI's output is untrusted input: its schema, symbols and amounts are validated before the risk check.

## 6. Simulated exchange (paper broker)

- **Market orders** fill at the best **ask** (buy) or best **bid** (sell) from Binance's `bookTicker` stream, worsened by `slippage_bps`. v1 assumes the top of the book is deep enough; depth-based slippage comes later.
- **Limit orders** fill at the limit price only when the market **trades through** it (not when it just touches it), which is a conservative assumption.
- **Fees:** `fee_rate` per side (default 0.1 %, Binance spot regular user; maker and taker are the same). As on Binance, the fee is taken from the asset you receive: a buy pays it in the coin, a sell pays it in USDT.
- **Exchange filters**, loaded from Binance `GET /api/v3/exchangeInfo`: quantity is rounded **down** to `stepSize`, price to `tickSize`, and orders below `minQty` or `minNotional` are rejected.
- **Currency:** the account's "USD" is modeled as **USDT at 1:1**.
- Spot only, long only. You can't sell what you don't hold.

## 7. Risk rules (enforced in code; the AI can't change them)

| Rule | Default |
|---|---|
| Maximum size of one order | 10 % of equity |
| Maximum exposure to one coin | 40 % of equity |
| Minimum cash reserve | 10 % of equity |
| Stop-loss required on every buy | yes, at most 5 % below the entry price |
| Profit hurdle (section 5.4) | take-profit ≥ 2 × round-trip cost |
| Maximum new orders per hour | 6 |
| Daily loss limit: stop buying for the rest of the day | −3 % of the day's starting equity |
| **Kill switch**: maximum drawdown from peak equity | −20 %: stop buying (or close all positions, if configured); the user must resume manually |

## 8. Accounting and reports

- Equity over time, realized and unrealized P&L, **trading fees paid**, and **AI cost** (tokens × price, tracked per call).
- **Net result = P&L after trading fees − AI cost.** If this ever ran with real money, the AI cost would be a real cost too.
- Baselines from the same start time: **hold cash** (0 %), **buy and hold BTC** (entry fee included), and **equal-weight hold** of the allowed coins.
- Trade stats: number of trades, win rate, average win and loss, fees as a share of gross profit, maximum drawdown.
- Each decision log entry stores: the trigger, a snapshot summary, the AI's full response, the risk-check outcome, the approval, the fills, tokens used, cost and latency.

## 9. Architecture: hexagonal (ports and adapters)

**Runtime:** one Python process (asyncio). The original gRPC price feed is shelved and may come back as an adapter if components need to run as separate processes.

### 9.1 Core (no I/O, no frameworks)
- **domain/**: `Trade`, `Quote` (bid/ask), `Candle`, `Order`, `Fill`, `Position`, `Account`, `FeeModel`, `ExchangeRules` (filters), `RiskPolicy`, `Decision` / `Action`, `Plan`. Money is `Decimal`.
- **application/**: use cases: `DecisionCycle` (trigger → snapshot → decide → risk → approve → execute), `TriggerPolicy`, `MarketState` (latest prices, candles, indicators), `ExitWatcher` (stops, targets, limit fills), `ApprovalService`, `ReportService`, and an in-process `EventBus` (`PriceUpdated`, `OrderFilled`, `DecisionMade`, `ProposalCreated`, `KillSwitchTripped`…) that the UIs subscribe to.

### 9.2 Ports
| Port | Direction | Purpose |
|---|---|---|
| `TradingApp` | inbound | What UIs and tests call: status, portfolio, report, proposals, approve or reject, set mode, review now, pause or resume |
| `MarketDataFeed` | outbound | Live trades, quotes and candles; historical candles for warm-up |
| `ExchangeRulesProvider` | outbound | Tick size, step size, minimum notional per symbol |
| `Broker` | outbound | Place and cancel orders → fills |
| `DecisionMaker` | outbound | `decide(snapshot) -> Decision` (+ usage and cost) |
| `Repository` | outbound | Save and load account, orders, fills, decisions, equity snapshots |
| `Clock` | outbound | Current time and sleeping (real or simulated, for backtests) |

### 9.3 Adapters
| Port | Adapters |
|---|---|
| `MarketDataFeed` | `binance_ws` (streams `@trade`, `@bookTicker`, `@kline_1m`), `binance_rest` (history), `mock`, `replay` *(M7)* |
| `ExchangeRulesProvider` | `binance_rest` (`exchangeInfo`), `static` (tests) |
| `Broker` | `paper` (section 6). *A real broker is out of scope.* |
| `DecisionMaker` | `claude` (Anthropic SDK, structured output), `rule_based` (simple strategy for testing the pipeline), `scripted` (tests), `council` *(M8)* |
| `Repository` | `sqlite`, `memory` |
| `Clock` | `system`, `simulated` |
| UI (drives `TradingApp`) | `terminal` (rich), `web` (FastAPI + server-sent events). Both optional. |

### 9.4 Import rule
Imports always point inward: `domain` ← `application`/`ports` ← `adapters` ← `main` (the composition root). The core never imports `websockets`, `anthropic`, `fastapi`, `sqlite3`, etc. Only `main` decides which adapters to use.

### 9.5 Planned layout
```
neontape/
  domain/         # pure model and rules
  application/    # use cases, event bus
  ports/          # Protocols: inbound.py, outbound.py
  adapters/
    market/       # binance_ws, binance_rest, mock, replay
    broker/       # paper
    ai/           # claude, rule_based, scripted
    storage/      # sqlite, memory
    clock/        # system, simulated
    ui/           # terminal, web
  config.py       # load and validate plan.toml
  main.py         # composition root + CLI
tests/
  unit/           # core: no network, no API keys
  adapters/       # adapter tests with recorded data
plan.example.toml
```

## 10. Configuration (`plan.toml`)

```toml
[account]
starting_usd = "1000"            # money values are strings → Decimal
quote_asset  = "USDT"            # USD is modeled as USDT 1:1

[market]
symbols  = ["BTCUSDT", "ETHUSDT"]
endpoint = "binance"             # "binance_us" if Binance.com is blocked where you are

[fees]
rate         = "0.001"           # 0.1 % per side
slippage_bps = "2"

[ai]
provider = "anthropic"
model    = "claude-opus-5-5"
effort   = "medium"
max_cost_per_day_usd        = "5"
min_seconds_between_reviews = 120

[triggers]
candle_close      = "15m"
price_move_pct    = "1.0"
heartbeat_minutes = 60

[approval]
mode                 = "auto"    # "auto" | "manual"; can be switched while running
proposal_ttl_seconds = 120

[risk]
max_trade_pct            = "10"
max_position_pct         = "40"
min_cash_reserve_pct     = "10"
require_stop_loss        = true
max_stop_loss_pct        = "5"
min_profit_to_cost_ratio = "2"
max_orders_per_hour      = 6
daily_loss_limit_pct     = "3"
max_drawdown_pct         = "20"
on_kill_switch           = "stop_buying"   # or "close_all"

[run]
duration = "until-stopped"       # or "15m", "30m", "1h", "6h", "8h", any Nm / Nh
on_end   = "keep"                # "keep" positions for the next run, or "close_all"

[ui]
terminal = true
web      = false
web_port = 8080
```

## 11. Persistence (SQLite)

Tables: `plan` (snapshot of the configuration at start), `balances`, `orders`, `fills`, `positions` (with stop and target levels), `decisions` (trigger, snapshot summary, AI response, risk outcome, model, tokens, cost, latency), `proposals`, `equity_snapshots` (every minute), `events`. Decimals are stored as TEXT. After a restart, the account, open orders and positions are restored and the program continues where it left off.

## 12. User interfaces (both optional)

- `--ui terminal`: live dashboard (equity, positions, latest decisions, pending proposals) and commands such as approve, reject, mode, review, pause and report.
- `--ui web`: the same as a web page at `localhost:8080`, with live updates through server-sent events.
- `--ui none`: logs only.
- Several UIs can run at the same time; all of them use the `TradingApp` port.

### 12.1 Run duration (`--duration`)

```
python -m neontape run --plan plan.toml --duration 15m
                                         --duration 30m | 1h | 6h | 8h
                                         --duration until-stopped     # default
```

- Accepts `until-stopped` or any length written as a number plus `m` or `h` (for example `15m`, `1h`, `8h`, `90m`). The values above are the common ones.
- The default comes from `[run] duration` in `plan.toml`; the flag overrides it.
- **until-stopped** runs until you stop it with Ctrl+C, the `stop` command in the terminal UI, or the Stop button in the web UI.
- The UIs show the time remaining.
- **When the time is up, or you stop it**, the run ends cleanly:
  1. No new AI reviews start; a review already running finishes, but its actions are not executed.
  2. Open orders are cancelled.
  3. Open positions are **kept** by default (`on_end = "keep"`), so the next run continues with them. With `on_end = "close_all"` they are sold at market, fees included.
  4. A **session report** is printed and saved: results for this run (P&L after fees, AI cost, and the same comparison with baselines over the same period) plus the account's totals since it started.
  5. The state is saved to SQLite, so the next run continues the same account.
- The time limit uses the `Clock` port, so the same flag works in backtests, where `--duration 8h` means 8 hours of simulated time.

## 13. Milestones

| # | Milestone | Done when | Status |
|---|---|---|---|
| M0 | Foundations | `pyproject.toml`, package layout, plan loading and validation, `neontape run` command, git (tests deferred, D13) | done |
| M1 | Market data | Live Binance trades, quotes and 1m candles in `MarketState`, `exchangeInfo` filters, mock feed, candle backfill after reconnects; `--duration` ends the run (the session report comes in M2) | done |
| M2 | Paper trading core | Account, orders, paper broker with fees, spread and filters, SQLite; manual buy and sell from the terminal; `--duration` and clean shutdown with a session report (section 12.1) | todo |
| M3 | Risk | All rules in section 7, stop-loss and take-profit, kill switch | todo |
| M4 | AI decisions | Triggers, snapshot, Claude adapter, cost tracking, auto and manual approval | todo |
| M5 | Reports and terminal UI | Metrics and baselines from section 8, terminal dashboard | todo |
| M6 | Web dashboard | Web UI with the same functions as the terminal | todo |
| M7 | Backtesting | Download historical candles, replay feed, simulated clock | todo |
| M8 | Council | Several AI decision makers whose votes are combined | todo |

Backtesting note: with an LLM, every simulated review is a real, paid API call. The model may also remember what prices did in the past (look-ahead bias). Backtest the LLM only on data from after its training cutoff, and use `rule_based` for long backtests.

## 14. Decisions log

| # | Date | Decision |
|---|---|---|
| D1 | 2026-12-09 | Paper trading only. No real orders and no Binance API keys. |
| D2 | 2026-12-09 | Hexagonal architecture (ports and adapters). |
| D3 | 2026-12-09 | One process for v1; the gRPC feed is shelved and may return as an adapter. |
| D4 | 2026-12-09 | One AI decision maker (Claude) for now; a council later, behind the same `DecisionMaker` port. |
| D5 | 2026-12-09 | Approval mode is `auto` or `manual` and can be switched while running. |
| D6 | 2026-12-09 | AI reviews are event-driven (section 5.1), with a daily cost budget. |
| D7 | 2026-12-09 | Terminal UI and web dashboard, both optional. |
| D8 | 2026-12-09 | Money is `Decimal` everywhere in the core. |
| D9 | 2026-12-09 | USD is modeled as USDT 1:1. |
| D10 | 2026-12-09 | The default model is `claude-opus-5-5`; model and effort are configurable. |
| D11 | 2026-12-09 | A run can be time-limited with `--duration` (15m, 30m, 1h, 6h, 8h, …) or run until stopped (default); every run ends with a clean shutdown and a session report (section 12.1). |
| D12 | 2026-12-09 | The early code draft and the original gRPC feed are deleted. They remain in git history (commit `9e77e3f`). |
| D13 | 2026-12-09 | Automated tests and CI are deferred; they will be added later. Until then `mypy --strict` is the required check. |
| D14 | 2026-12-09 | Binance.com is reachable from where NeonTape runs (tested REST and WebSocket), so the default endpoint stays `binance`. Its BTC spread was 1 cent, compared with about $12 on Binance.US. |
| D15 | 2026-12-09 | The core receives only 1m candles (one `kline_1m` stream per symbol). Longer timeframes, such as the 15m review candle, are built from them in code. After a reconnect, missed candles are backfilled from REST so there are no gaps. |

## 15. Open questions

1. Default starting amount and coin list (currently 1000 USD, BTC and ETH)?
2. Daily AI budget (currently 5 USD)? At Opus 5.5 prices a review costs roughly a few cents, so reviews every 15 minutes add up over a day.
3. Review timeframe: 15m candles to start?
4. Are the risk defaults in section 7 acceptable?
5. Kill switch: only stop buying, or also sell everything?
6. When a time-limited run ends: keep open positions for the next run (current default), or sell everything so each run has a clean, final result?
