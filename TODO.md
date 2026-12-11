# TODO

What's left after the MVP path (M2 → M3 → M4 → M5). [DESIGN.md](DESIGN.md) is the source of truth; this is a checklist.

## Now

- [ ] **Run Claude for real.** The Claude adapter has never called the real API. Sign in with `ant auth login` (or set `ANTHROPIC_API_KEY`), then do a short live run of about 2 reviews (estimated 0.10–0.30 USD):
  `neontape run --plan plan.example.toml --ai anthropic --duration 15m --db data/claude-test.db`
  Check: the startup check passes, the structured output is accepted, the decision log has tokens and cost, and caching shows `cache read` > 0 on the second review. Then remove the "not yet run against the real API" notes from DESIGN.md (M4 row, 13.1) and AGENTS.md.

## Other models via OpenRouter (done, D26, D27)

- Verified with a real key on 2026-12-09: a 15-minute live run with `deepseek/deepseek-v4.1-flash` made 2 reviews (2 buys, 1 hold) at about 0.001 USD each.

## Left out of the MVP (DESIGN.md 13.1)

- [ ] Manual approval of AI trades (rest of M4): proposals, approve/reject, `proposal_ttl_seconds`, stale-price check (DESIGN.md 5.5). A plan with `mode = "manual"` and an AI is refused at startup until then.
- [ ] Try the `ai_decides` exit method in a run (implemented with M3, D23, never exercised).
- [ ] Live terminal dashboard (rest of M5).
- [x] M6 web dashboard (D29): `--ui web`, page in `front/`, server in `adapters/ui/web.py`.
- [x] Controls panel on the dashboard (D31): live AI preferences, risk limits, timing and budget for the current run.
- [ ] A `controls` command in the terminal (the Controls panel is web-only for now).
- [ ] M7 backtesting (history download, replay feed, simulated clock). Use `rule_based` for long backtests; LLM only on data after its training cutoff.
- [x] M8 council of decision makers (D34).

## Tests and CI (deferred, D13)

- [ ] Add `tests/unit/` (core) and `tests/adapters/` (recorded data), offline by default; `@pytest.mark.live` opt-in.
- [ ] Good starting points: the ad-hoc check scripts used for M2–M5 (`check_m2.py` … `check_m5.py`, in the session scratchpad; they may be gone) cover fills and fees, risk rules and exits, the decision cycle with a scripted decision maker, and the report math.
- [ ] CI running `mypy neontape` and the tests.

## Open questions (DESIGN.md 15)

1. Starting amount (1000 USD).
2. Daily AI budget (5 USD). Estimated Opus 5.5 cost: about 0.05–0.10 USD per review, 1–3 USD a day for swing (not measured yet).
3. Universe defaults (only 8 coins pass 50 M USD/day; about 20 M gives 10).
4. Risk and style defaults (note: swing allows 2 orders per hour, user and AI together).
5. Kill switch: stop buying or sell everything.
6. End of a timed run: keep positions or sell everything.
