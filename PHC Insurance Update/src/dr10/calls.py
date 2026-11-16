"""The officer call list: putting a case on it (with a reason code), and recording the call that takes it off again.

A case on the call list has status ESCALATED. `before_call` keeps the status it had, so the app can still show its stage, and a recorded
call (`record_call`) returns it there. After a call the case may go back on the list, once it is still urgent `call_again_after_days` later.

Reason codes (labels in config.yml -> wording.call_reasons): OVERDUE, NO_INSURANCE, NO_EMAIL, NO_DOC_NEAR_EXPIRY, NO_VALID_DOC_NEAR_EXPIRY,
COVER_NOTE_ENDING, LOGGED_IN, OFFICER.
"""
from __future__ import annotations

from typing import Any

from cdg_common.dates import parse_any

from . import states
from .context import Context

REASONS = ("OVERDUE", "NO_INSURANCE", "NO_EMAIL", "NO_DOC_NEAR_EXPIRY", "NO_VALID_DOC_NEAR_EXPIRY", "COVER_NOTE_ENDING", "LOGGED_IN", "OFFICER")


def call_key(ctx: Context, case: dict[str, Any], reason: str, suffix: str = "") -> str | None:
    """The idempotency key of a call task for this case and reason (one per reason and round of calls), or None while a recorded call is
    too recent to call again."""
    attrs = case["attrs"]
    last = parse_any(attrs.get("last_call_done"))
    if last and (ctx.run_date - last).days < int(ctx.config.threshold("call_again_after_days", 2)):
        return None
    rounds = int(attrs.get("call_round") or 0)
    return f"call:{case['case_id']}:{reason}{suffix}" + (f":r{rounds}" if rounds else "")


def add_to_call_list(ctx: Context, book, case: dict[str, Any], reason: str, text: str = "", actor: str = "bot", suffix: str = "") -> bool:
    """Put the case on the call list for `reason`. A case already on the list only gets the newer reason. Returns False when nothing
    changed: already on the list for this reason, or a call was just recorded."""
    current = book.get(case["case_id"])
    cid, status = current["case_id"], current["status"]
    if status == states.ESCALATED:
        if current["attrs"].get("call_reason") == reason:
            return False
        book.update(cid, call_reason=reason)
        return True
    key = call_key(ctx, current, reason, suffix)
    if key is None or not book.record_event(cid, "CALL_TASK_CREATED", actor=actor, reason=text or reason, payload={"call_reason": reason}, idem_key=key):
        return False
    fields = dict(call_reason=reason, next_action="CALL", next_action_date=ctx.run_date.isoformat())
    if status != states.ESCALATED and states.MACHINE.allows(status, states.ESCALATED):
        book.transition(cid, states.ESCALATED, actor=actor, reason=text or reason, before_call=status, **fields)
    else:
        book.update(cid, **fields)
    return True


def record_call(ctx: Context, case_id: str, officer: str, outcome: str, note: str = "") -> dict[str, Any]:
    """The officer called the driver. An outcome marked `done` in config.yml (wording.call_outcomes) takes the case off the call list and
    back to the stage it was in; the others keep it there for another try."""
    from .actions.main import ActionError
    outcomes = ctx.config.get("wording.call_outcomes", {}) or {}
    if outcome not in outcomes:
        raise ActionError(f"unknown call outcome {outcome!r}")
    book = ctx.casebook()
    case = book.get(case_id)
    if case is None or case["status"] != states.ESCALATED:
        raise ActionError(f"{case_id} is not on the call list")
    label = outcomes[outcome]["label"]
    book.record_event(case_id, "CALL_DONE", actor=officer, reason=label + (f": {note}" if note else ""), payload={"outcome": outcome, "note": note})
    done = bool(outcomes[outcome].get("done"))
    if done:
        back = case["attrs"].get("before_call") or states.REMINDED
        back = back if states.MACHINE.allows(states.ESCALATED, back) else states.REMINDED
        book.transition(case_id, back, actor=officer, reason=f"call recorded: {label}", next_action=None, next_action_date=None, call_reason=None,
                        call_round=int(case["attrs"].get("call_round") or 0) + 1, last_call_done=ctx.run_date.isoformat())
    book.flush()
    return {"case_id": case_id, "outcome": label, "off_call_list": done}
