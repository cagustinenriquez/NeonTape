"""How a council's answers are combined (DESIGN.md 5.8, D34): an action is made
only if every member proposes it."""
import dataclasses

from neontape.domain.decision import Action, ActionType, Decision

ActionKey = tuple[ActionType, str]


def action_key(a: Action) -> ActionKey:
    """Members agree on what to do and where, not on every number."""
    return a.type, (a.order_id or "") if a.type == ActionType.CANCEL else (a.symbol or "")


def keys(d: Decision) -> set[ActionKey]:
    return {action_key(a) for a in d.actions if a.type != ActionType.HOLD}


def agreed(decisions: list[Decision]) -> bool:
    first = keys(decisions[0])
    return all(keys(d) == first for d in decisions[1:])


def combine(decisions: list[Decision]) -> tuple[Decision, list[Action]]:
    """The actions every member proposes, with the chair's (first member's)
    details and the smallest buy amount; returns the combined decision and the
    proposed actions that were dropped."""
    chair, others = decisions[0], decisions[1:]
    shared = set.intersection(*(keys(d) for d in decisions))
    kept: list[Action] = []
    dropped: list[Action] = []
    seen: set[ActionKey] = set()
    for a in chair.actions:
        k = action_key(a)
        if a.type == ActionType.HOLD:
            continue
        if k not in shared or k in seen:
            dropped.append(a)
            continue
        seen.add(k)
        if a.type == ActionType.BUY:
            amounts = [x.quote_amount for d in decisions for x in d.actions
                       if action_key(x) == k and x.quote_amount is not None]
            if amounts:
                a = dataclasses.replace(a, quote_amount=min(amounts))
        kept.append(a)
    listed = {action_key(a) for a in dropped}
    for d in others:
        for a in d.actions:
            if a.type != ActionType.HOLD and action_key(a) not in shared and action_key(a) not in listed:
                listed.add(action_key(a))
                dropped.append(a)
    if not kept:
        reason = "the council did not agree on any trade" if keys(chair) or any(keys(d) for d in others) \
            else "every member chose to hold"
        kept = [Action(ActionType.HOLD, reason)]
    return Decision(tuple(kept), chair.journal), dropped


def describe(d: Decision) -> str:
    """One line per action, for the log."""
    parts = []
    for a in d.actions:
        what = a.type.value + (f" {a.symbol}" if a.symbol else "") + (f" {a.order_id}" if a.order_id else "")
        if a.quote_amount is not None:
            what += f" {a.quote_amount:f}"
        if a.sell_pct is not None:
            what += f" {a.sell_pct:f} %"
        parts.append(what)
    return ", ".join(parts) or "hold"


__all__ = ["ActionKey", "action_key", "agreed", "combine", "describe", "keys"]
