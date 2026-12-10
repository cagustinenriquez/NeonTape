# OMP.md: instructions for the next agent

You are continuing work on **NeonTape**, a paper-trading simulator: an AI trades crypto with virtual USD on live public Binance data, paying realistic fees. No real money, no real exchange account.

## Read first, in this order

1. [AGENTS.md](AGENTS.md): hard rules and how to work here. They are binding. The ones most easily broken:
   - paper trading only;
   - money is `Decimal`;
   - imports point inward (hexagonal);
   - time comes from the `Clock` port;
   - AI output is untrusted;
   - never commit secrets.
2. [DESIGN.md](DESIGN.md): the source of truth. Section 13 has milestone status, 13.1 the MVP, 14 the decisions log (D1–D25), 15 the open questions.
3. [TODO.md](TODO.md): what's left, in priority order.

## Where things stand

- The MVP path is implemented: M2 paper trading, M3 risk, M4 AI decisions in auto mode, M5 end-of-run report.
- All MVP pull requests (up to #8, M5) are merged.
- The Claude adapter (`neontape/adapters/ai/claude.py`) has **never called the real API**.
- Use `--ai rule_based` (free) or `--ai none` to run without paying.
- `mypy neontape` (strict) passes and is the required check. There is no test suite yet (D13).

## Working rules (agreed with the user)

- **Design before code.** For anything DESIGN.md doesn't describe, propose it, wait for the user's OK, record it in DESIGN.md (decisions log, next is D26), then code. A question like "can we use X?" is not a go-ahead.
- **Changing a port is a design change.** The Protocols in `neontape/ports/` count as ports; record the change in the decisions log.
- **One branch per task**, never commit to `main`. Commits use the repo-local git identity (already configured). End commit messages with a `Co-Authored-By` line for your model.
- **Ask before pushing** and before opening a pull request. **Never merge pull requests:** the user merges them.
- **Ask before anything that costs money:** live Claude or OpenRouter calls. Estimate the cost first.
- Run `mypy neontape` before handing back and report results honestly, failures included.
- When a milestone is done, update DESIGN.md section 13, the decisions log and the "Current state" section of AGENTS.md.
- The user is short on budget: be brief, don't re-derive what the docs already say, and prefer small focused changes.

## Next tasks (see TODO.md for details)

1. **First real Claude run:** only after the user signs in (`ant auth login` or `ANTHROPIC_API_KEY`) and approves the cost (about 0.10–0.30 USD). Then remove the "not yet run against the real API" notes from DESIGN.md and AGENTS.md.
2. **OpenRouter decision maker:** the design is proposed in TODO.md but **not approved**. Get the user's OK first. Check OpenRouter's current API: request format, structured-output support, the `/api/v1/models` pricing fields and the per-call cost fields. It was unreachable from the previous environment, so don't write it from memory.
3. **Post-MVP items** from DESIGN.md 13.1: manual approval, the `ai_decides` exit in a run, the terminal dashboard, then M6–M8.
4. **Tests and CI:** only when the user asks (D13).

## Useful commands

```bash
. .venv/bin/activate && pip install -e ".[dev]"
mypy neontape
neontape run --plan plan.example.toml --mock --ai rule_based --db data/test.db     # free, offline prices
neontape run --plan plan.example.toml --ai rule_based --db data/test.db            # free, live Binance prices
# In the run: help, buy BTC 100 sl 3% tp 8%, sell BTC all, levels, p, risk, ai, review, report, stop
```
