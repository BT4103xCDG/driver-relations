"""INS-9: what an officer can do with a case, and what happens in FMS when they approve (FR5, I7, I9).

Every action is recorded in the case audit trail under the officer's id. The ONLY code path that writes to FMS is
`approve`, and the FMS adapter itself refuses writes without an approval id that exists in that audit trail.
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from cdg_common.adapters import EmailMessage
from cdg_common.cases import ConcurrentCaseUpdate
from cdg_common.storage import StoreBusy

from .. import states
from ..context import Context
from ..ingestion.reminders import usable_email
from ..validate_insurance.responses import send_resubmission

CORRECTIONS = "dr10.officer_corrections"
APPROVABLE = {states.AUTO_VERIFIED, states.NEEDS_REVIEW}
EDITABLE = {"start": "proposed_start", "end": "proposed_end", "insurer": "insurer", "policy_no": "policy_no", "policy_holder": "policy_holder"}


class ActionError(Exception):
    pass


def _notify(ctx: Context, case: dict[str, Any], template: str, **values: Any) -> dict[str, str]:
    """Email built from the ref template `<template>_email` (drivers without an email are phoned by the officer)."""
    driver = ctx.fms.get_driver(case["subject_key"]) or {}
    email = usable_email(driver.get("EMAIL")) if "NO_EMAIL" not in case["exception_codes"] else None
    if not email:
        return {}
    base = dict(token=case["case_id"], veh=case["subject_key"], name=(case["attrs"].get("driver_name") or "driver").title(), **values)
    text = ctx.config.render(f"{template}_email", **base)
    return {"email": ctx.mailbox.send(EmailMessage("", ctx.config.get("sim.dr_address"), [email], text["subject"], text["body"], ctx.clock.now_iso()))}


def approve(ctx: Context, case_id: str, officer: str, edits: dict[str, Any] | None = None, review_seconds: float | None = None,
            bulk: bool = False) -> dict[str, Any]:
    """Approve a case: record the approval, write the (possibly edited) insurance period to FMS with the document attached,
    acknowledge the driver, and close the case (or keep it open as INTERIM_COVER for a cover note).

    It spans three systems (the case book, FMS, the mailbox), so it runs in steps that are each saved before the next starts:
      1. the approval and what it will write (attrs.pending_approval)   2. FMS, then the case status that matches FMS
      3. the driver's email and closing the case, and pending_approval is cleared.
    If it stops part-way, approving again (or the daily run's `reconcile`) finishes the same approval: FMS gets the same values again,
    and nothing is approved or emailed twice."""
    book = ctx.casebook()
    case = book.get(case_id)
    if case is None:
        raise ActionError(f"unknown case {case_id}")
    if case["status"] not in APPROVABLE:
        raise ActionError(f"{case_id} is {case['status']}. Only AUTO_VERIFIED or NEEDS_REVIEW cases can be approved.")
    a = case["attrs"]
    values = {f: a.get(attr) for f, attr in EDITABLE.items()}
    corrections = []
    for field, new in (edits or {}).items():
        if field not in EDITABLE:
            raise ActionError(f"field {field!r} cannot be edited")
        if new != values[field]:
            corrections.append(dict(case_id=case_id, doc_key=a.get("doc_key"), field=field, extracted=values[field], corrected=new,
                                    officer=officer, ts=ctx.clock.now_iso()))
            values[field] = new
    if not values["end"] or not values["start"]:
        raise ActionError(f"{case_id}: a start and an end date are required before approval (edit them in)")
    interim = bool(a.get("interim"))
    pending = a.get("pending_approval") or {}
    if pending.get("doc_key") == a.get("doc_key") and pending.get("values") == values and book.is_approved(pending.get("approval_id")):
        approval_id = pending["approval_id"]                                  # an approval that stopped part-way: finish it, do not approve twice
    else:
        approval_id = book.approve(case_id, officer, reason="bulk approval" if bulk else "approved", payload={"edits": corrections, "interim": interim})
        book.update(case_id, pending_approval=dict(approval_id=approval_id, doc_key=a.get("doc_key"), values=values, officer=officer,
                                                   edits=edits or None, bulk=bulk, interim=interim))
    book.flush()                                                              # the FMS adapter checks the audit trail
    veh = case["subject_key"]
    ctx.fms.update_insurance(veh, values["start"], values["end"], values["insurer"], values["policy_no"], approval_id,
                             doc_type="COVER_LETTER" if interim else "COI", interim=interim, policy_holder=values["policy_holder"])
    evidence = a.get("doc_key") and case.get("evidence_uri")
    if evidence and Path(evidence).exists():
        ctx.fms.attach_evidence(veh, f"{veh}_{values['end']}{Path(evidence).suffix}", Path(evidence).read_bytes(), approval_id)
    if corrections:
        ctx.store.upsert(CORRECTIONS, pd.DataFrame(corrections), keys=["case_id", "doc_key", "field"])
    book = ctx.casebook()
    assignment = (ctx.fms.get_assignment(veh) or {}).get("status")
    reassociated = a.get("fms_assignment") == "DEASSOCIATED" and assignment == "ASSOCIATED"
    if assignment and a.get("fms_assignment"):
        book.update(case_id, fms_assignment=assignment)
    if interim:
        book.transition(case_id, states.INTERIM_COVER, actor=officer, reason=f"cover note accepted until {values['end']}", event_type="INTERIM_APPROVED",
                        fms_update_status="INTERIM", fms_update_dt=ctx.clock.now_iso(), interim_end=values["end"], approval_id=approval_id,
                        next_action="AWAIT_OFFICIAL_COI", next_action_date=(ctx.run_date + timedelta(days=int(ctx.config.threshold("cover_note_days", 30)) - 10)).isoformat())
    else:
        book.transition(case_id, states.FMS_UPDATED, actor=officer, reason="FMS updated", event_type="FMS_UPDATED", fms_update_status="UPDATED",
                        fms_update_dt=ctx.clock.now_iso(), approval_id=approval_id)
    book.flush()                                                              # FMS and the case now agree
    seconds = float(ctx.config.threshold("bulk_approve_seconds_per_case" if bulk else "review_seconds_per_case", 45)) if review_seconds is None else review_seconds
    sent = _finish_approval(ctx, case_id, officer, seconds, bulk)
    return {"case_id": case_id, "approval_id": approval_id, "interim": interim, "start": values["start"], "end": values["end"], "notified": sent,
            "corrections": len(corrections), "reassociated": reassociated}


def _finish_approval(ctx: Context, case_id: str, officer: str, officer_seconds: float | None, bulk: bool) -> dict[str, str]:
    """Step 3 of `approve`: email the driver (once per approval), record the officer's time, close the case unless it is a cover note."""
    book = ctx.casebook()
    case = book.get(case_id)
    pending = case["attrs"].get("pending_approval") or {}
    approval_id, values, interim = pending.get("approval_id"), pending.get("values") or {}, bool(pending.get("interim"))
    if officer_seconds is None:
        officer_seconds = float(ctx.config.threshold("bulk_approve_seconds_per_case" if bulk else "review_seconds_per_case", 45))
    sent: dict[str, str] = {}
    if not book.seen(f"ack:{case_id}:{approval_id}"):
        sent = _notify(ctx, case, "interim", until=values.get("end")) if interim else _notify(ctx, case, "ack", start=values.get("start"), end=values.get("end"))
        book.record_event(case_id, "INTERIM_SENT" if interim else "ACK_SENT", payload=sent, idem_key=f"ack:{case_id}:{approval_id}")
        if not interim:
            book.update(case_id, ack_sent_at=ctx.clock.now_iso())
        ctx.metrics.record(case_id, "dr10", "officer_bulk_approve" if bulk else "officer_review", seconds=0, officer_seconds=officer_seconds, actor=officer)
    if not interim and case["status"] == states.FMS_UPDATED:
        book.transition(case_id, states.CLOSED, actor=officer, reason="acknowledged", next_action=None, next_action_date=None)
    book.update(case_id, pending_approval=None)
    book.flush()
    ctx.metrics.flush()
    return sent


def reconcile(ctx: Context) -> dict[str, int]:
    """Finish approvals that stopped part-way (the app closed, the compute restarted, a write failed). Run first by the daily job.
    An approval recorded before FMS was written is completed under the same approval id; one that already updated FMS gets its email
    and is closed. Nothing is approved, written or emailed twice."""
    counts = {"finished": 0, "failed": 0}
    for case in ctx.casebook().all():
        pending = case["attrs"].get("pending_approval")
        if not pending:
            continue
        try:
            if case["status"] in APPROVABLE:
                approve(ctx, case["case_id"], pending["officer"], edits=pending.get("edits"), bulk=bool(pending.get("bulk")))
            else:
                _finish_approval(ctx, case["case_id"], pending["officer"], None, bool(pending.get("bulk")))
            counts["finished"] += 1
        except Exception:                                                     # noqa: BLE001  (one stuck case must not stop the daily run)
            counts["failed"] += 1
    return counts


def bulk_approve(ctx: Context, case_ids: list[str], officer: str) -> dict[str, Any]:
    """Approve many AUTO_VERIFIED cases in one action (about 4 officer-seconds each instead of a full review)."""
    done, failed = [], []
    for case_id in case_ids:
        case = ctx.casebook().get(case_id)
        if case is None or case["status"] != states.AUTO_VERIFIED:
            failed.append((case_id, "only AUTO_VERIFIED cases can be bulk-approved"))
            continue
        if case["attrs"].get("interim"):
            failed.append((case_id, "cover notes are approved one at a time (they only extend FMS temporarily)"))
            continue
        try:
            done.append(approve(ctx, case_id, officer, bulk=True))
        except (ActionError, ConcurrentCaseUpdate, StoreBusy) as err:              # one case changed meanwhile must not stop the rest
            failed.append((case_id, str(err)))
    return {"approved": len(done), "failed": failed}


def deassociate(ctx: Context, case_ids: list[str], officer: str) -> dict[str, Any]:
    """Day 0: remove vehicles whose insurance expired from their driver in FMS, one or many in one action (like bulk approve).
    Each removal is an officer approval in the audit trail. A driver still logged into the Driver App blocks it: the case goes on the call list."""
    from ..ingestion.deassociation import CALLABLE, DEASSOCIATED, DUE, PENDING_LOGOUT
    removed, logged_in, failed = [], [], []
    for case_id in case_ids:
        book = ctx.casebook()
        case = book.get(case_id)
        if case is None or case["attrs"].get("fms_assignment") not in (DUE, PENDING_LOGOUT):
            failed.append((case_id, "only vehicles due for removal (insurance expired, no cover note) can be de-associated"))
            continue
        veh = case["subject_key"]
        approval_id = book.approve(case_id, officer, reason="de-associate from FMS: insurance expired", payload={"action": "DEASSOCIATE"})
        book.flush()                                                              # the FMS adapter checks the audit trail
        status = ctx.fms.deassociate(veh, approval_id)
        book = ctx.casebook()
        if status == DEASSOCIATED:
            book.record_event(case_id, "VEHICLE_DEASSOCIATED", actor=officer, reason="insurance expired: vehicle de-associated from the driver in FMS",
                              approval_id=approval_id)
            book.update(case_id, fms_assignment=DEASSOCIATED, deassociated_at=(ctx.fms.get_assignment(veh) or {}).get("deassociated_at"))
            removed.append(case_id)
        else:
            if case["attrs"].get("fms_assignment") != PENDING_LOGOUT:
                book.record_event(case_id, "DEASSOCIATION_BLOCKED", actor=officer, reason="driver still logged into the Driver App", approval_id=approval_id)
                if case["status"] in CALLABLE:
                    book.transition(case_id, states.ESCALATED, actor=officer, reason="driver still logged into the Driver App: call them to log out",
                                    next_action="CALL", next_action_date=ctx.run_date.isoformat(), call_reason="LOGGED_IN", before_call=case["status"])
            book.update(case_id, fms_assignment=PENDING_LOGOUT)
            logged_in.append(case_id)
        book.flush()
    return {"deassociated": len(removed), "logged_in": len(logged_in), "failed": failed}


def request_resubmission(ctx: Context, case_id: str, officer: str, reasons: list[str], note: str = "",
                         message: dict[str, str] | None = None) -> dict[str, Any]:
    """Send the document back: the case waits for the driver, who is emailed the reasons (the templated email, or `message` with the
    to / subject / body the officer edited in the app)."""
    book = ctx.casebook()
    case = book.get(case_id)
    if case is None or case["status"] not in (states.NEEDS_REVIEW, states.AUTO_VERIFIED, states.INTERIM_COVER, states.ESCALATED):
        raise ActionError(f"{case_id} cannot be sent back from {case and case['status']}")
    hard = [r for r in reasons if (ctx.config.reasons().get(r) or {}).get("severity") == "hard"]
    if not hard:
        raise ActionError("choose at least one reason the driver can act on (hard reason)")
    followup_days = int(ctx.config.threshold("resubmission_followup_days", 7))
    book.transition(case_id, states.RESUBMISSION_REQUESTED, actor=officer, reason=note or ",".join(hard), event_type="OFFICER_REJECTED",
                    reasons=hard, next_action="AWAIT_DRIVER", next_action_date=(ctx.run_date + timedelta(days=followup_days)).isoformat())
    sent = send_resubmission(ctx, book.get(case_id), f"officer:{case_id}:{ctx.clock.now_iso()}", hard, message=message)
    book.record_event(case_id, "RESUBMISSION_SENT", actor=officer, reason=",".join(hard), payload=sent)
    ctx.metrics.record(case_id, "dr10", "officer_review", seconds=0, officer_seconds=float(ctx.config.threshold("review_seconds_per_case", 45)), actor=officer)
    book.flush()
    ctx.metrics.flush()
    return {"case_id": case_id, "notified": sent}


def escalate(ctx: Context, case_id: str, officer: str, note: str = "") -> None:
    book = ctx.casebook()
    case = book.get(case_id)
    book.transition(case_id, states.ESCALATED, actor=officer, reason=note or "escalated by officer", event_type="OFFICER_ESCALATED",
                    next_action="CALL", next_action_date=ctx.run_date.isoformat(), call_reason="OFFICER", call_note=note or None,
                    before_call=case["attrs"].get("before_call") if case["status"] == states.ESCALATED else case["status"])
    book.record_event(case_id, "CALL_TASK_CREATED", actor=officer, reason=note or "escalated by officer", payload={"call_reason": "OFFICER"},
                      idem_key=f"call:{case_id}:officer:{ctx.clock.now_iso()}")
    book.flush()
