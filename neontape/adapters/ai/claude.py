"""Claude decision maker (DESIGN.md 5.3, 9.3): one Messages API call per review.

- The official `anthropic` SDK (AsyncAnthropic); credentials come from
  `ant auth login` or ANTHROPIC_API_KEY, never from the plan (AGENTS.md rule 8).
- Structured output (`output_config.format`) for the decision JSON. The
  stop_reason is checked before the content is read; a refusal, a cut-off or
  an API error counts as hold (DESIGN.md 5.7).
- The instructions and the plan's rules are a stable system prompt, cached;
  only the snapshot changes between reviews.
"""
import json
import time
from decimal import Decimal
from typing import Literal, cast

import anthropic

from neontape.adapters.ai.prompt import INSTRUCTIONS, SCHEMA, plan_rules, render_snapshot
from neontape.domain.decision import AIUsage, DecisionResult, InvalidDecision, ModelPrice, Snapshot, parse_decision

MAX_TOKENS = 16000
TIMEOUT_SECONDS = 180

class ClaudeDecisionMaker:
    def __init__(self, model: str, effort: str, price: ModelPrice):
        self._model = model
        self._effort = cast(Literal["low", "medium", "high", "xhigh", "max"], effort)
        self._price = price
        self._client = anthropic.AsyncAnthropic(timeout=TIMEOUT_SECONDS, max_retries=2)

    @property
    def name(self) -> str:
        return "claude"

    async def check(self) -> str:
        """Before the run: confirm the credentials and the model name with a free
        Models API call (no tokens). Returns the model's display name."""
        m = await self._client.models.retrieve(self._model)
        return m.display_name

    async def decide(self, snapshot: Snapshot) -> DecisionResult:
        rules = plan_rules(snapshot.strategy, snapshot.goal, snapshot.risk, snapshot.fee_rate,
                           snapshot.review_interval)
        started = time.monotonic()
        try:
            resp = await self._client.messages.create(
                model=self._model,
                max_tokens=MAX_TOKENS,
                system=[{"type": "text", "text": INSTRUCTIONS},
                        {"type": "text", "text": rules, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": render_snapshot(snapshot)}],
                output_config={"effort": self._effort, "format": {"type": "json_schema", "schema": SCHEMA}},
            )
        except Exception as e:      # the port must not raise: a failed call is a hold (DESIGN.md 5.7)
            return DecisionResult(None, self._model, error=f"{type(e).__name__}: {e}",
                                  latency_ms=int((time.monotonic() - started) * 1000))
        latency = int((time.monotonic() - started) * 1000)
        u = resp.usage
        usage = AIUsage(u.input_tokens, u.output_tokens, u.cache_read_input_tokens or 0,
                        u.cache_creation_input_tokens or 0)
        cost = self._price.cost(usage)
        text = "".join(b.text for b in resp.content if b.type == "text")

        def failed(error: str) -> DecisionResult:
            return DecisionResult(None, resp.model, raw=text, error=error, usage=usage, cost_usd=cost,
                                  latency_ms=latency)

        if resp.stop_reason == "refusal":
            d = resp.stop_details
            return failed(f"refused ({d.category if d else 'no details'})")
        if resp.stop_reason != "end_turn":
            return failed(f"unexpected stop_reason {resp.stop_reason}")
        try:
            decision, problems = parse_decision(json.loads(text, parse_float=Decimal))
        except (json.JSONDecodeError, InvalidDecision) as e:
            return failed(f"invalid answer: {e}")
        return DecisionResult(decision, resp.model, raw=text, error="; ".join(problems), usage=usage,
                              cost_usd=cost, latency_ms=latency)
