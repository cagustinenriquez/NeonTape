"""OpenRouter decision maker (D26): any model on OpenRouter, one chat-completions
call per review, with the same prompt and answer schema as Claude.

- The key comes from the OPENROUTER_API_KEY environment variable, never the plan.
- Models that support structured outputs get the JSON schema (strict), and the
  request is only routed to providers that honour it (`require_parameters`).
  Other models are asked for the JSON in the prompt. Either way the answer is
  parsed and validated as untrusted input; a bad answer counts as hold.
- The cost of each call is the `usage.cost` OpenRouter reports (USD credits).
"""
import json
import time
from decimal import Decimal
from typing import Any

import httpx

from neontape.adapters.ai.prompt import INSTRUCTIONS, SCHEMA, plan_rules, render_snapshot
from neontape.domain.decision import AIUsage, DecisionResult, InvalidDecision, Snapshot, parse_decision

BASE_URL = "https://openrouter.ai/api/v1"
MAX_TOKENS = 16000
TIMEOUT_SECONDS = 180

JSON_IN_PROMPT = ("\nAnswer with one JSON object only, no other text, matching this JSON schema "
                  "(fields that don't apply are null):\n" + json.dumps(SCHEMA, sort_keys=True))


class OpenRouterError(Exception):
    pass


def _strip_fences(text: str) -> str:
    """Models answering without structured output sometimes wrap the JSON in ```."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        t = t.rsplit("```", 1)[0]
    return t.strip()


class OpenRouterDecisionMaker:
    def __init__(self, model: str, effort: str, api_key: str, transport: httpx.AsyncBaseTransport | None = None):
        self._model = model
        self._effort = effort
        self._client = httpx.AsyncClient(base_url=BASE_URL, timeout=TIMEOUT_SECONDS, transport=transport,
                                         headers={"Authorization": f"Bearer {api_key}"})
        self._structured = False
        self._reasoning: dict[str, Any] | None = None

    @property
    def name(self) -> str:
        return "openrouter"

    async def check(self) -> str:
        """Before the run: the model must exist; learn whether it supports
        structured outputs and which reasoning efforts it accepts."""
        resp = await self._client.get("/models")
        resp.raise_for_status()
        info = next((m for m in resp.json().get("data", []) if m.get("id") == self._model), None)
        if info is None:
            raise OpenRouterError(f"OpenRouter has no model {self._model!r} (see https://openrouter.ai/models)")
        params = info.get("supported_parameters") or []
        self._structured = "structured_outputs" in params or "response_format" in params
        r = info.get("reasoning")
        if "reasoning" in params and isinstance(r, dict):
            efforts = r.get("supported_efforts")
            if efforts is None or self._effort in efforts:
                self._reasoning = {"effort": self._effort, "exclude": True}
        notes = ["structured output" if self._structured else "JSON in the prompt (no structured output)"]
        if self._reasoning:
            notes.append(f"reasoning effort {self._effort}")
        return f"{info.get('name', self._model)} via OpenRouter ({', '.join(notes)})"

    async def aclose(self) -> None:
        await self._client.aclose()

    def _body(self, snapshot: Snapshot) -> dict[str, Any]:
        rules = plan_rules(snapshot.strategy, snapshot.goal, snapshot.risk, snapshot.fee_rate,
                           snapshot.review_interval)
        system = INSTRUCTIONS + "\n" + rules + ("" if self._structured else JSON_IN_PROMPT)
        body: dict[str, Any] = {
            "model": self._model,
            "max_tokens": MAX_TOKENS,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": render_snapshot(snapshot)}],
        }
        if self._structured:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "decision", "strict": True, "schema": SCHEMA}}
            body["provider"] = {"require_parameters": True}
        if self._reasoning:
            body["reasoning"] = self._reasoning
        return body

    async def decide(self, snapshot: Snapshot) -> DecisionResult:
        started = time.monotonic()
        try:
            resp = await self._client.post("/chat/completions", json=self._body(snapshot))
            data = resp.json()
        except Exception as e:      # the port must not raise: a failed call is a hold (DESIGN.md 5.7)
            return DecisionResult(None, self._model, error=f"{type(e).__name__}: {e}",
                                  latency_ms=int((time.monotonic() - started) * 1000))
        latency = int((time.monotonic() - started) * 1000)
        u = data.get("usage") or {}
        prompt_details = u.get("prompt_tokens_details") or {}
        cached = int(prompt_details.get("cached_tokens") or 0)
        written = int(prompt_details.get("cache_write_tokens") or 0)
        usage = AIUsage(max(0, int(u.get("prompt_tokens") or 0) - cached - written),
                        int(u.get("completion_tokens") or 0), cached, written)
        cost = Decimal(str(u.get("cost") or 0))
        model = str(data.get("model") or self._model)

        def failed(error: str, raw: str = "") -> DecisionResult:
            return DecisionResult(None, model, raw=raw, error=error, usage=usage, cost_usd=cost, latency_ms=latency)

        if resp.status_code != 200 or "error" in data:
            err = data.get("error") or {}
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            return failed(f"HTTP {resp.status_code}: {msg}")
        choices = data.get("choices") or []
        if not choices:
            return failed("no answer in the response")
        choice = choices[0]
        text = str((choice.get("message") or {}).get("content") or "")
        finish = choice.get("finish_reason")
        if finish == "content_filter":
            return failed("refused (content filter)", text)
        if finish != "stop":
            return failed(f"unexpected finish_reason {finish}", text)
        try:
            decision, problems = parse_decision(json.loads(_strip_fences(text), parse_float=Decimal))
        except (json.JSONDecodeError, InvalidDecision) as e:
            return failed(f"invalid answer: {e}", text)
        return DecisionResult(decision, model, raw=text, error="; ".join(problems), usage=usage, cost_usd=cost,
                              latency_ms=latency)
