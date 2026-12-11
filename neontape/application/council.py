"""Council decision maker (DESIGN.md 5.8, D34): several decision makers
deliberate; a trade happens only if all of them propose it.

Round 1: every member answers the same snapshot at the same time. If they
disagree, round 2: every member sees the others' round-1 answers (unnamed, so
no model defers to a brand) and answers once more. The result is what all
final answers share. A failed member makes the review a hold (DESIGN.md 5.7).
"""
import asyncio
import dataclasses
import time
from decimal import Decimal

from neontape.domain.council import agreed, combine, describe
from neontape.domain.decision import AIUsage, Decision, DecisionResult, Snapshot
from neontape.ports.outbound import DecisionMaker


def _sum_usage(results: list[DecisionResult]) -> AIUsage:
    return AIUsage(sum(r.usage.input_tokens for r in results), sum(r.usage.output_tokens for r in results),
                   sum(r.usage.cache_read_tokens for r in results), sum(r.usage.cache_write_tokens for r in results))


class CouncilDecisionMaker:
    def __init__(self, members: list[DecisionMaker]):
        if len(members) < 2:
            raise ValueError("a council needs at least two members")
        self.members = members

    @property
    def name(self) -> str:
        return "council"

    async def aclose(self) -> None:
        for m in self.members:
            closer = getattr(m, "aclose", None)
            if closer is not None:
                await closer()

    async def _round(self, snapshots: list[Snapshot]) -> list[DecisionResult]:
        return list(await asyncio.gather(*(m.decide(s) for m, s in zip(self.members, snapshots))))

    async def decide(self, snapshot: Snapshot) -> DecisionResult:
        started = time.monotonic()
        calls: list[DecisionResult] = []
        log: list[str] = []

        def result(decision: Decision | None, error: str = "") -> DecisionResult:
            models = " + ".join(r.model for r in calls[:len(self.members)])
            return DecisionResult(decision, models, raw="\n".join(log), error=error, usage=_sum_usage(calls),
                                  cost_usd=sum((r.cost_usd for r in calls), Decimal(0)),
                                  latency_ms=int((time.monotonic() - started) * 1000))

        def record(round_no: int, results: list[DecisionResult]) -> str:
            calls.extend(results)
            errors = []
            for i, r in enumerate(results, 1):
                log.append(f"[member {i}, {r.model}, round {round_no}] "
                           + (describe(r.decision) if r.decision else "failed") + f"\n{r.raw}")
                if r.decision is None:
                    errors.append(f"member {i} ({r.model}): {r.error}")
            return "; ".join(errors)

        first = await self._round([snapshot] * len(self.members))
        if err := record(1, first):
            return result(None, "council holds, a member failed: " + err)
        answers = [r.decision for r in first if r.decision is not None]
        if not agreed(answers):
            second = await self._round([
                dataclasses.replace(snapshot, peer_answers=tuple(a for j, a in enumerate(answers) if j != i))
                for i in range(len(self.members))])
            if err := record(2, second):
                return result(None, "council holds, a member failed in round 2: " + err)
            answers = [r.decision for r in second if r.decision is not None]
        decision, dropped = combine(answers)
        rounds = 2 if len(calls) > len(self.members) else 1
        log.append(f"[council] after {rounds} round(s): {describe(decision)}"
                   + (f"; dropped (not every member agreed): {describe(Decision(tuple(dropped), ''))}"
                      if dropped else ""))
        problems = "; ".join(r.error for r in calls[-len(self.members):] if r.error)
        return result(decision, problems)
