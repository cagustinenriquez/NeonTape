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
- **Universe**: the list of coins the AI may trade in a run (section 4.1).
- **Style**: how long positions are meant to be held: scalp, day, swing or position (section 7.1).
- **Benchmark**: what the result is compared with to decide whether the run earned money (section 7.3).
- **Equity**: cash + the value of all coins at the current **bid** price minus the selling fee (what you would actually get if you sold).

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

### 4.1 Which coins: the universe

At the start of each run, and then every `refresh` interval, NeonTape builds the list of coins the AI may trade:

1. **Get candidates** from the chosen `source`:

   | Source | Ranks by | Needs a key | Notes |
   |---|---|---|---|
   | **binance_volume** (default) | 24h trading volume on Binance (`/api/v3/ticker/24hr`) | no | Every coin is guaranteed to be tradable on Binance and liquid, so simulated fills are realistic. |
   | **coinmarketcap** | market capitalization | yes: free key in the env var `CMC_API_KEY` | Favours large, established coins. |
   | **coingecko** | market capitalization | no; an optional demo key in `COINGECKO_API_KEY` raises the rate limit | An alternative to CoinMarketCap. |
   | **fixed** | your own list (`symbols`) | no | No automatic selection. |

2. **Keep only coins that can be traded:** coins with a `<COIN>USDT` pair in `TRADING` status on Binance. Coins from CoinMarketCap or CoinGecko that Binance doesn't list are skipped.
3. **Filter out unsuitable coins:** stablecoins (USDC, USD1, …), tokenized stocks (Binance `bStocks`, e.g. NVDAB), leveraged tokens (…UP, …DOWN), coins below `min_volume_usd` of daily **Binance** volume (for every source, because Binance is where fills are simulated), and anything in `exclude`. Stablecoins and stocks are recognised by the tags on Binance's public asset list, with a built-in stablecoin list as a fallback.
4. **Add everything in `include`**, even if it isn't in the top list. Then **keep the top `top_n`**. Coins you name yourself (`include`, or `symbols` for `fixed`) skip the filters; a warning is logged if one of them is a stablecoin or stock. If fewer than `top_n` coins pass, the run says so.

When the universe changes during a run, coins you still hold stay tracked until they are sold; the AI only stops buying them. API keys always come from environment variables, never from `plan.toml` (AGENTS.md, rule 8).

**Cost note:** every coin in the universe is included in each AI snapshot, so a larger universe makes every review more expensive. The default is `top_n = 10`.

## 5. The decision cycle

### 5.1 When the AI is asked (triggers)
The AI should trade "whenever it finds a trade that will earn money". Calling an LLM on every price tick is too slow and too expensive, so code-based triggers decide **when to look**, and the AI decides **whether there is an opportunity**:

| Trigger | Default |
|---|---|
| A candle closes on the review timeframe | set by the style (section 7.1), e.g. every 1h candle for swing |
| The price of a coin the account holds moved sharply since the last review (D28) | set by the style, e.g. ≥ 3 % for swing |
| A position was closed by its stop-loss or take-profit | always |
| A position reached its `max_hold` time (section 7.2) | always |
| Heartbeat: nothing happened for a while | set by the style, e.g. 4 h for swing |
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

### 5.8 Council (M8, D34)
With `provider = "council"` several decision makers deliberate on each review; by default **Claude Opus 5.5** and **DeepSeek V4.1 Flash** (via OpenRouter). A trade happens only if **all members agree**.
- **Round 1:** every member gets the same snapshot and answers on its own, at the same time.
- An action's key is its type and coin (or order id for a cancel); holds don't count. If every member's set of keys is the same, the council has agreed.
- **Round 2, only on disagreement:** every member gets the snapshot again plus the other members' round-1 answers (actions, reasons and journal, unnamed) and the rule that only actions every member proposes will be made. Each gives a final answer.
- **Result:** the actions every member proposes in its final answer. The first member (the chair) supplies each action's details; a buy spends the smallest amount proposed. Everything else is dropped and logged. Nothing agreed is a **hold**. The chair's journal is kept.
- A member that fails or refuses (5.7) makes the review a hold.
- The combined answer goes through the usual validation and risk check. Another member's answer is untrusted AI output, shown to a model as data only.
- One decision-log record per review: every member's answer in every round, the outcome, and the summed tokens and cost (all members). The daily AI budget covers the whole council.
- Configuration: `[ai] council = ["anthropic:claude-opus-5-5", "openrouter:deepseek/deepseek-v4.1-flash"]` (2 to 4 members, `provider:model`), the shared `effort`; or `--ai council`. Each member needs its own credentials.
- **Switching during a run (D35):** the Controls panel's *Who decides* row switches between the council and each of its models alone, at once, from the next review. The choices are built at startup; a model whose credentials don't work is left out (free checks, no tokens), and then the council isn't offered. Only the user switches, never the AI; each switch is listed in the report.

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

Where a style (section 7.1) sets a different value, for example a wider stop-loss for `position`, the style's value is used unless `[risk]` sets it explicitly.

### 7.1 Trading style: how long to hold

One setting, `[strategy] style`, fills in everything related to time. Any single value can still be overridden in `plan.toml`. Priority: **your explicit setting > the style's preset > the global default.**

| | **scalp** | **day** | **swing** (default) | **position** |
|---|---|---|---|---|
| Typical hold | minutes to 1 h | 1–24 h | 1–14 days | weeks to months |
| Review candle (`candle_close`) | 1m | 15m | 1h | 1d |
| Price-move trigger | 0.3 % | 1 % | 3 % | 7 % |
| Heartbeat | 15 min | 1 h | 4 h | 24 h |
| Take-profit guidance (for the AI) | +0.5–1 % | +1.5–3 % | +5–10 % | +20 % or more |
| Maximum stop-loss | 0.5 % | 1.5 % | 5 % | 12 % |
| `min_hold` | 0 | 30 min | 4 h | 3 days |
| `max_hold` | 1 h | 24 h | 14 days | 90 days |
| Exit method | fixed | fixed | trailing | ai_decides |
| Maximum new orders per hour | 12 | 6 | 2 | 1 |
| Fits a run of at least | 15m | 1h | 1 day | 1 week |

- **scalp** is included for experiments. Each round trip costs about 0.2 % in fees plus the spread, so the profit hurdle (section 5.4) blocks most scalp trades, and reviewing every minute uses the AI budget fastest.
- If `--duration` is shorter than the style's minimum run length, NeonTape **warns** but still runs. Open positions carry over to the next run (`on_end = "keep"`).
- The style and its guidance are part of every AI snapshot, so the AI knows the intended holding period.

### 7.2 Holding rules (enforced in code)

- **`min_hold`**: selling a position before it is this old is rejected by the risk check. A stop-loss and the kill switch still apply at any time. This prevents paying fees repeatedly by buying and selling the same coin.
- **`max_hold`**: when a position reaches this age, it triggers a review. The AI must either sell it or give a reason to keep it, and that reason is logged. Each keep extends the position by half of `max_hold`. If the AI can't be asked (budget used up, errors), the position is sold.
- **Exit method (`exit`)**:
  - **fixed**: sell at the take-profit or stop-loss price set at entry.
  - **trailing**: the stop-loss follows the price upward at the same distance it had at entry, and never moves down. A take-profit, if set, still applies.
  - **ai_decides**: there is no take-profit order; the AI decides when to sell at each review. The stop-loss is still enforced in code.

### 7.3 Goal: what "earning money" means

**The result of a run** is the change in equity after trading fees **and** AI cost. Coins still held count at the price they could be sold for (the bid, minus the fee for selling).

`[goal] benchmark` decides when the report calls the run a **win**. The benchmark is also given to the AI as its objective:

| Benchmark | A win when… |
|---|---|
| **beat_cash** | the result is above 0 %: you ended with more USD than you started with. |
| **beat_hold** (default) | the result is better than buying the same coins at the start (equal weights, entry fee included) and holding them. This is the real test of whether the AI adds value. |
| **target** | the result reaches `target_pct` (e.g. +5 %). When it does, NeonTape sells everything and ends the run, locking in the result. The kill switch is the limit on the downside. |

Every report shows all three comparisons. The benchmark only decides which one counts as the verdict.

## 8. Accounting and reports

- Equity over time, realized and unrealized P&L, **trading fees paid**, and **AI cost** (tokens × price, tracked per call).
- **Net result = P&L after trading fees − AI cost.** If this ever ran with real money, the AI cost would be a real cost too.
- **Pace** (D33): the net result spread evenly over the run, in % per hour and % per day, for runs of at least 1 hour. It compares runs of different lengths; it is not a forecast.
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
| `CoinListProvider` | outbound | Ranked candidate coins for the universe (section 4.1) |
| `Broker` | outbound | Place and cancel orders → fills |
| `DecisionMaker` | outbound | `decide(snapshot) -> DecisionResult` (the decision, or none on failure; usage and cost) |
| `Repository` | outbound | Save and load account, orders, fills, decisions, equity snapshots |
| `Clock` | outbound | Current time and sleeping (real or simulated, for backtests) |

### 9.3 Adapters
| Port | Adapters |
|---|---|
| `MarketDataFeed` | `binance_ws` (streams `@trade`, `@bookTicker`, `@kline_1m`), `binance_rest` (history), `mock`, `replay` *(M7)* |
| `ExchangeRulesProvider` | `binance_rest` (`exchangeInfo`), `static` (tests) |
| `CoinListProvider` | `binance_volume` (24h ticker), `coinmarketcap`, `coingecko`, `fixed` |
| `Broker` | `paper` (section 6). *A real broker is out of scope.* |
| `DecisionMaker` | `claude` (Anthropic SDK, structured output), `openrouter` (any model on OpenRouter, D26), `rule_based` (simple strategy for testing the pipeline), `scripted` (tests), `council` (M8: several makers deliberate, 5.8; it lives in `application/council.py` because it only combines other `DecisionMaker`s) |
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
endpoint = "binance"             # "binance_us" if Binance.com is blocked where you are

[universe]                       # which coins the AI may trade (section 4.1)
source         = "binance_volume"  # binance_volume | coinmarketcap | coingecko | fixed
top_n          = 10
min_volume_usd = "50000000"      # minimum 24h trading volume
include        = []              # always trade these, e.g. ["SOLUSDT"]
exclude        = []              # never trade these
refresh        = "24h"
# symbols      = ["BTCUSDT", "ETHUSDT"]   # only for source = "fixed"

[strategy]                       # section 7.1
style = "swing"                  # scalp | day | swing | position
# Optional overrides; anything left out comes from the style:
# min_hold = "4h"
# max_hold = "14d"
# exit     = "trailing"          # fixed | trailing | ai_decides

[goal]                           # section 7.3
benchmark = "beat_hold"          # beat_cash | beat_hold | target
# target_pct = "5"               # only for benchmark = "target"

[fees]
rate         = "0.001"           # 0.1 % per side
slippage_bps = "2"

[ai]
provider = "openrouter"          # D27; or "anthropic" with model "claude-opus-5-5"
model    = "deepseek/deepseek-v4.1-flash"
effort   = "medium"
max_cost_per_day_usd        = "5"
min_seconds_between_reviews = 120

[triggers]                       # defaults come from the style; set a value here to override it
# candle_close      = "1h"
# price_move_pct    = "3"
# heartbeat_minutes = 240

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
- `--ui web`: a dashboard page at `http://127.0.0.1:8080`, with live updates through server-sent events (section 12.2).
- `--ui none`: logs only.
- Until the dashboard exists (M5), the terminal UI is a set of typed commands while the run goes on: `buy COIN USD [@ PRICE]`, `sell COIN all|N%|QTY [@ PRICE]`, `cancel ID|all`, `orders`, `portfolio`, `report`, `stop`, `help`.
- Several UIs can run at the same time; all of them use the `TradingApp` port.

### 12.1 Run duration (`--duration`)

```
python -m neontape run --plan plan.toml --duration 15m
                                         --duration 30m | 1h | 6h | 8h
                                         --duration until-stopped     # default
```

- Accepts `until-stopped` or any length written as a number plus `m`, `h` or `d` (for example `15m`, `1h`, `8h`, `90m`, `7d`). The values above are the common ones.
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

### 12.2 Web dashboard (M6, D29)

- **Page:** the static files in `front/` (Vue 3, included in the folder; nothing is loaded from the internet). Install the server with `pip install -e ".[dev,web]"`; start it with `--ui web` or `[ui] web = true` (port `[ui] web_port`, default 8080).
- **Server:** `adapters/ui/web.py` runs FastAPI and uvicorn inside the trading process, on the session's asyncio loop. It listens on **127.0.0.1 only**, accepts only `Host` headers for localhost (against DNS rebinding), and takes commands only as `application/json` from the same origin (against other web pages posting to it). There is no login: anyone who can open the port on this computer can trade the paper account.
- **Live state:** `GET /api/stream` (server-sent events) sends a `state` event about once a second with everything the page shows: the run (times, feed status, coins with their last hour of prices, spread, whether they can be bought), the account and positions, open orders, this session's fills and its last 20 AI reviews, the risk status, the AI status, the report so far, and the last 5 minutes of equity. When the run ends it sends a `final` event with the report, and the server stays up 5 more seconds so open pages receive it.
- **Commands** (`POST`, JSON body; errors answer `400 {"error": "..."}`). Each goes through the `TradingApp` port, so the same validation and risk check apply as for the terminal:

  | Path | Body | Does |
  |---|---|---|
  | `/api/buy` | `symbol`, `quote_amount`, `limit_price`?, `stop_loss_pct`?, `take_profit_pct`? | buy; levels in % from the entry, defaults as in the terminal |
  | `/api/sell` | `symbol`, `percent` (0–100], `limit_price`? | sell part or all of a position |
  | `/api/levels` | `symbol`, `stop_loss_pct`?, `take_profit_pct`? | move a position's levels (% from the current bid) |
  | `/api/cancel`, `/api/cancel-all` | `order_id` / none | cancel orders |
  | `/api/review`, `/api/resume`, `/api/stop` | none | ask the AI, clear the kill switch, end the run |

- **Coin names:** the page shows each coin's full name ("Bitcoin") with its ticker (`BTC`) beside it (D30). Commands, the terminal, the report and the AI keep using tickers.
- **Numbers** go out as JSON numbers (floats, for display only). Numbers coming in are read as text and converted to `Decimal`; anything not a finite positive number is refused before it reaches the port.

### 12.3 Controls (live settings, D31)

The dashboard has a **Controls** panel: sliders and fields that change part of the plan while the run goes on. It is not the "manual" approval mode of section 5.5; that one is about approving trades.

- **Who:** only the user, through the `TradingApp` port. The AI has no action that changes settings (AGENTS.md rule 6), and the risk rules stay enforced in code.
- **What can be changed:**

  | Group | Settings | Takes effect |
  |---|---|---|
  | AI behaviour | risk appetite (very cautious, cautious, balanced, bold, very bold), activity (rarely, normal, actively), speed (patient, normal, fast), coins to focus on, coins to avoid, a note of at most 500 characters | at the next review: sent to the AI as the user's preferences; buys of avoided coins are rejected in code |
  | Risk limits | `max_trade_pct`, `max_position_pct`, `min_cash_reserve_pct`, `max_stop_loss_pct`, `max_orders_per_hour`, `daily_loss_limit_pct`, `max_drawdown_pct` | at the next order and the next risk check |
  | Timing | `candle_close`, `price_move_pct`, `heartbeat_minutes`, `min_seconds_between_reviews`, `min_hold`, `max_hold` | at the next trigger or review; a new `max_hold` applies to positions opened afterwards |
  | AI budget | `max_cost_per_day_usd` | immediately |

- **Checks:** the same bounds as `plan.toml` (section 10), including the rules across settings (`max_trade_pct` ≤ `max_position_pct`, `min_hold` < `max_hold`). Values may be looser or stricter than the plan. A rejected change changes nothing.
- **Applying:** the panel sends all values at once with **Apply**, after showing what changes. **Reset to plan** restores the values the run started with. Changes last for this run only; `plan.toml` is never written.
- **Record:** every applied change is logged and listed in the session report ("Settings changed"), so results under mixed settings can be read correctly.
- **API:** `POST /api/controls` (any of the settings above; the rest stay) , `POST /api/controls/reset` and `POST /api/ai {"choice": key}` (who decides, D35); the `state` event carries the current values, the plan's values and the list of changes.
- The terminal has no controls command yet.

## 13. Milestones

| # | Milestone | Done when | Status |
|---|---|---|---|
| M0 | Foundations | `pyproject.toml`, package layout, plan loading and validation, `neontape run` command, git (tests deferred, D13) | done |
| M1 | Market data | Live Binance trades, quotes and 1m candles in `MarketState`, `exchangeInfo` filters, mock feed, candle backfill after reconnects; `--duration` ends the run (the session report comes in M2) | done |
| M1b | Universe, style and goal | `[universe]` with all four sources, `[strategy]` presets and overrides, `[goal]` in the plan; the run streams the universe's coins and refreshes it | done |
| M2 | Paper trading core | Account, orders, paper broker with fees, spread and filters, SQLite; manual buy and sell from the terminal; `--duration` and clean shutdown with a session report (section 12.1) | done |
| M3 | Risk | All rules in section 7, including `min_hold`, `max_hold` and the three exit methods (7.2), stop-loss and take-profit, kill switch | done |
| M4 | AI decisions | Triggers, snapshot, Claude adapter, cost tracking, auto and manual approval | done for the MVP: auto approval (manual approval follows the MVP, 13.1); the Claude adapter has not yet been run against the real API |
| M5 | Reports and terminal UI | Metrics and baselines from section 8, the three benchmarks and the verdict (7.3), terminal dashboard | done for the MVP: end-of-run report (the terminal dashboard follows the MVP) |
| M6 | Web dashboard | Web UI with the same functions as the terminal | done (D29) |
| M7 | Backtesting | Download historical candles, replay feed, simulated clock | todo |
| M8 | Council | Several AI decision makers whose votes are combined (5.8) | done (D34) |

### 13.1 MVP

**MVP = run it, and the AI trades your virtual USD on live prices, with fees and risk limits; at the end, a report says whether it made money.**

Path: **M2 → M3 (core rules) → M4 (auto mode) → M5 (end-of-run report only)**. Status: all four are implemented; a run with the real Claude API is still needed to verify the MVP end to end.

Left out of the MVP and added right after it:
- manual approval of AI trades (needs a UI; the MVP runs in `auto` mode),
- the `ai_decides` exit method (implemented with M3, D23, but not yet tried in a run),
- the live terminal dashboard (the status log is enough), the web UI, backtesting and the council.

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
| D16 | 2026-12-09 | Four trading styles (scalp, day, swing, position) set the time-related defaults; **swing** is the default (section 7.1). |
| D17 | 2026-12-09 | Holding rules `min_hold` and `max_hold` and three exit methods (fixed, trailing, ai_decides) are enforced in code (section 7.2). |
| D18 | 2026-12-09 | Earnings means the result after trading fees and AI cost. There are three benchmarks (beat_cash, beat_hold, target); `beat_hold` is the default verdict (section 7.3). |
| D19 | 2026-12-09 | The coins to trade come from a universe that is refreshed during the run. The default source is Binance 24h volume (no API key); CoinMarketCap, CoinGecko and a fixed list are options. `market.symbols` moves to `[universe] symbols` (section 4.1). |
| D20 | 2026-12-09 | Universe details from M1b. Stablecoins and tokenized stocks are excluded using the tags on Binance's public asset list (an unofficial endpoint: used best effort, with a built-in stablecoin list as fallback). The volume filter always uses Binance volume. Coins the user names skip the filters, with a warning. The CoinGecko key is optional. `ExchangeRulesProvider` gained `quote_volumes_24h` and `asset_tags`. The `Clock` port now exists (`SystemClock`). Durations accept days (`7d`). |
| D21 | 2026-12-09 | MVP defined (section 13.1). Defaults kept for M2: 1000 USD start, 50 M USD minimum daily volume, open positions kept at the end of a timed run. |
| D22 | 2026-12-09 | M2 details. The account lives in one SQLite file (`--db`, default `data/account.db`); `starting_usd` only applies when it is created. A limit order that is already past the market fills at once at the market price, never worse than its limit, and is sized at that price. Positions whose remainder is below the exchange's step size are closed; the dust stays in the balance. Ports added: `Broker` (`submit`, `cancel`, `on_market_event`), `Repository`, and the inbound `TradingApp`. Session reports are stored as text with the session. |
| D23 | 2026-12-09 | M3 details. Every buy from the user or the AI needs a stop-loss and a take-profit, also with the `trailing` and `ai_decides` exits, because the profit hurdle (5.4) is checked against the take-profit; with `ai_decides` it is not placed as an exit. Typed buys without levels get the style's maximum stop-loss and the low end of its take-profit guidance (swing: −5 % / +5 %); `buy BTC 100 sl 3% tp 8%` overrides them, and a level can be a price or a % from the expected fill price. Levels are rounded to the tick size. A trailing stop keeps the % distance it had at entry. `levels COIN sl … tp …` moves them, measured from the current bid and checked like a new buy. Engine exits (stop-loss, take-profit, `max_hold`, kill switch, end of run) cancel the coin's open sell orders, sell at market and skip the risk check; they don't count toward the order rate. Until M4, a position that reaches `max_hold` is sold. Equity-based rules (daily loss limit, kill switch) are checked every 5 s rather than on every price update. The daily loss limit blocks buys only; selling is still allowed. The risk state (peak equity, day start, kill switch) is stored in the account file, so a restart doesn't clear a tripped kill switch; `resume` clears it and measures the drawdown from the current equity. Ports changed: `Repository` gained `save_account`, `get_state`, `set_state` and `order_times_since`; `TradingApp.buy` takes optional `stop_loss` and `take_profit`, and `TradingApp` gained `set_levels`, `risk_status` and `resume`. |
| D24 | 2026-12-09 | M4 details. **Decision makers:** `claude` (paid), `rule_based` (free, simple uptrend rule, to exercise the pipeline) and `none` (manual only); chosen with `[ai] provider` or `--ai`. A run with Claude first checks the sign-in and model with a free Models API call. **Approval:** auto only; a plan with `mode = "manual"` and an AI is refused at startup until manual approval exists. **Snapshot:** live prices and book from the stream; 60 hourly candles (returns, volatility) and 60 review candles (SMA 20/50, RSI 14, volume ratio; the last 24 shown) are fetched from Binance history at each review, so `MarketDataFeed.recent_candles` gained an `interval` argument. Also the last 5 decisions with their outcomes and a journal of at most 2000 characters. **Actions:** buy, sell (`sell_pct`), cancel (only the AI's own orders), `set_levels`, `keep` (only for positions past `max_hold`; extends by half of `max_hold`) and hold; stop-loss and take-profit are absolute prices; at most 10 actions per review. The AI may buy only coins in the current universe. A position past `max_hold` that the AI neither sells nor keeps, or when the AI is unavailable or out of budget, is sold. **Triggers:** start of the run, review-candle close, price move since the last review, an engine exit (stop-loss, take-profit, kill switch), `max_hold`, heartbeat, and the user's `review` command; triggers wait for `min_seconds_between_reviews`. **Cost:** prices per model are built in (Opus 5.5: 4 / 20 / 0.20 / 5 USD per million tokens for input, output, cache read, cache write) or given in `[ai]`; the cost is counted per UTC day against the budget, which is checked before each call, and subtracted from the result. **Ports changed:** `DecisionMaker` (`name`, `decide`); `Repository` gained `save_decision` and `recent_decisions` (table `decisions`); `TradingApp` gained `review_now` and `ai_status`. |
| D25 | 2026-12-09 | M5 details (end-of-run report, section 8). The verdict and the comparisons stay at the top; below them come equity, trades and the AI. **Equity:** observed every 5 s during the session; the report shows a one-line chart (about one sample per minute), the low and the peak, and the maximum drawdown (the largest fall from a running peak within the session; the kill switch keeps its own all-time peak). **Trades:** a closed trade is a filled sell order (the paper broker fills whole orders); it is a win when its realized P&L, after both fees, is above 0. Shown: filled buys and sells, volume, win rate, average win and loss, best and worst, realized and unrealized P&L, engine exits by kind (stop-loss, trailing stop, take-profit, max_hold, kill switch, target, end of run), risk-check rejections and risk events, and a line per coin. **Fees vs. gross:** gross result = the change in equity before trading fees and AI cost; fees = paid + the selling fees still due on coins held (equity already deducts them); the share is shown when the gross result is positive. **AI:** reviews, failed reviews, actions executed / rejected (by validation or the risk check) / held, tokens and cost per review. The report is printed at the end of a run, stored with the session, and shown any time with `report`. `SessionReport` gained these fields and `Decision` gained `dropped` (malformed actions). |
| D26 | 2026-12-09 | Other models through **OpenRouter** (`[ai] provider = "openrouter"` or `--ai openrouter`, `model` = any OpenRouter model ID such as `openai/gpt-5`; `--model` overrides the model for any provider). The key comes only from the `OPENROUTER_API_KEY` environment variable. Every model gets the same instructions, plan rules, snapshot and answer schema as Claude (shared in `adapters/ai/prompt.py`). The adapter calls OpenRouter's chat-completions HTTP API with `httpx` (no new dependency). Before the run it reads OpenRouter's public model list: the model must exist; models that support structured outputs get the JSON schema (strict) and `provider.require_parameters`, others are asked for the JSON in the prompt; `reasoning.effort` is sent when the model accepts the configured effort. The answer is always parsed and validated; HTTP errors, `content_filter`, a cut-off (`length`) or invalid JSON count as hold. The cost of each call is OpenRouter's `usage.cost`, counted against the same daily budget. A wrong key is not detected before the run (no documented key check); it shows as failed reviews. Claude keeps the direct Anthropic SDK adapter. The `DecisionMaker` port is unchanged. |
| D27 | 2026-12-09 | The default decision maker is **OpenRouter with `deepseek/deepseek-v4.1-flash`** (the user's choice: the cheapest of the options, about 0.002 USD per review, estimated), replacing the default of D10. Each provider has its own default model (Claude: `claude-opus-5-5`), used when `[ai] model` is left out or when `--ai` switches to a provider the plan's model doesn't fit. |
| D28 | 2026-12-11 | The **price-move trigger** (5.1) counts only coins the account holds. In an 8-hour run, 44 of 52 reviews came from one volatile coin nobody held (EDENUSDT moving ±3 %), and the AI rejected it every time; those reviews can delay useful ones through `min_seconds_between_reviews`. Coins not held are still reviewed at every review-candle close. Considered: a threshold scaled to each coin's volatility, and one move trigger per coin per candle. |
| D29 | 2026-12-11 | M6 details (web dashboard, section 12.2). The page is the user's `front/` folder; the server is FastAPI and uvicorn in the trading process (optional extra `web`), bound to 127.0.0.1, with the API in 12.2. **Port changed:** `TradingApp` gained `dashboard()`, which returns what the terminal port did not have (domain type `Dashboard` in `domain/dashboard.py`): the run status (times, feed), the coins (last price, bid, ask, spread, the last 60 one-minute closes, buyable or sell-only), this session's fills and its recent AI reviews, and the last 5 minutes of equity. `DecisionCycle` keeps its last 20 reviews in memory for it. |
| D30 | 2026-12-11 | **Full coin names on the dashboard** (the user's request: easier to read than tickers). The names come from Binance's public asset list (`assetName`), the same unofficial list used for the stablecoin and stock tags (D20); the adapter fetches it once for both, at most every 10 minutes. **Port changed:** `ExchangeRulesProvider` gained `asset_names()`, best effort (`{}` when the list can't be loaded; the ticker is shown instead). `CoinTicker` gained `name`. Display only: orders, commands, the terminal, the report and the AI keep using symbols. |
| D31 | 2026-12-11 | **Controls panel** (section 12.3), the user's request: change AI behaviour, risk limits, timing and the AI budget during a run. The user chose all four groups, changes for this run only (never written to `plan.toml`), and limits that may be loosened as far as `plan.toml` itself allows. **Domain:** `Plan` gained `preferences` (`AIPreferences`: risk appetite, activity, focus, avoid, note; neutral by default, set only from the panel for now); `domain/controls.py` holds `Controls` (the adjustable values), their checks and the description of a change. Its bounds must match `config.py`. **Ports changed:** `TradingApp` gained `controls()`, `update_controls()` and `reset_controls()`. `Snapshot` gained `preferences`, shown to the AI as the user's preferences. `SessionReport` gained `setting_changes`. Running parts (risk manager, trading service, decision cycle, snapshot builder) receive the new plan when a change is applied. Name chosen to avoid confusion with manual approval (5.5). |
| D32 | 2026-12-11 | Risk appetite in the Controls panel has **five steps**: very cautious, cautious, balanced, bold, very bold (the user asked for two more). Each step other than balanced adds one sentence to the AI's instructions; none of them changes a risk limit. |
| D33 | 2026-12-11 | **Speed** (the user's aim: as much profit as possible in as little time). Two parts. **Pace in the report:** the result spread evenly over the run, in % per hour and % per day (simple, not compounded), shown for runs of at least 1 hour, so runs of different lengths can be compared; it is not a forecast. **Speed preference** in the Controls panel: patient, normal (default), fast. Fast tells the AI that time matters (prefer setups that can reach their take-profit within hours, sell positions that aren't moving) and reminds it that every round trip pays fees; patient tells it not to trade just to be active. No risk limit changes; to sell sooner the user lowers `min_hold`. `AIPreferences` gained `speed`; `SessionReport` gained `hours`, `pct_per_hour` and `pct_per_day`. |
| D34 | 2026-12-11 | **Council** (M8, section 5.8), the user's request: Claude Opus 5.5 and DeepSeek V4.1 Flash deliberate. The user chose **all members must agree** (any disagreement left after round 2 means no trade) and a **second round only on disagreement** (cheaper). It is a `DecisionMaker` built from other `DecisionMaker`s, so the port is unchanged. **Snapshot gained `peer_answers`** (the other members' round-1 decisions, shown in round 2). Cost: an Opus review with about 46k input tokens is about 0.15-0.25 USD, so a council review is about 100 times a DeepSeek review; the daily budget still caps it. |
| D35 | 2026-12-11 | **Switch between one AI and the council during a run** (the user's request), in the Controls panel. The choices are the council and each member alone (plus the plan's model if it isn't a member), built at startup when their credentials work. **Port changed:** `TradingApp` gained `choose_ai(key)`; `ControlsView` gained `ai_choice` and `ai_choices` (`AIChoice`); `DecisionCycle` gained `set_maker`. Web: `POST /api/ai {"choice": key}`. |

## 15. Open questions

1. Default starting amount (currently 1000 USD)?
2. Daily AI budget (currently 5 USD)? Swing reviews about once an hour; scalp can use the budget in a few hours.
3. Universe defaults: Binance volume ranking, top 10, at least 50 M USD of daily volume? (On 2026-12-09 only 8 coins passed at 50 M; about 20 M would give 10.)
4. Are the risk defaults in section 7 and the style presets in section 7.1 acceptable?
5. Kill switch: only stop buying, or also sell everything?
6. When a time-limited run ends: keep open positions for the next run (current default), or sell everything so each run has a clean, final result?
