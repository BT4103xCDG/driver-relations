"""INS-9: the weekly follow-up that replaces the officers' tracking spreadsheet (FR6).

* a rejected document that is still unanswered gets the next reminder, weekly;
* any vehicle that is overdue, or within `call_task_days` of expiry, with no valid document, goes on the officer call list;
* a cover note whose 30 days are nearly up without the official certificate is escalated.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from cdg_common.buckets import days_to_expiry
from cdg_common.dates import parse_any

from .. import states
from ..calls import add_to_call_list
from ..context import Context
from ..validate_insurance.responses import send_resubmission


def run_weekly_followup(ctx: Context) -> dict[str, int]:
    today = ctx.run_date
    call_days = int(ctx.config.threshold("call_task_days", 7))
    every = int(ctx.config.threshold("resubmission_followup_days", 7))
    book = ctx.casebook()
    counts = {"followups": 0, "call_tasks": 0, "interim_reminders": 0, "interim_escalations": 0}
    for case in book.all():
        cid, status, attrs = case["case_id"], case["status"], case["attrs"]
        days = days_to_expiry(case["expiry_date"], today)
        urgent = days is not None and days <= call_days
        if status == states.RESUBMISSION_REQUESTED:
            due = parse_any(case["next_action_date"])
            if due is None or due <= today:
                sent = send_resubmission(ctx, case, f"follow:{cid}:{today}", attrs.get("reasons") or [], followup=True)
                if sent and book.record_event(cid, "FOLLOWUP_SENT", payload=sent, idem_key=f"follow:{cid}:{today}"):
                    book.update(cid, next_action_date=(today + timedelta(days=every)).isoformat())
                    counts["followups"] += 1
            if urgent and add_to_call_list(ctx, book, case, "NO_VALID_DOC_NEAR_EXPIRY", "no valid document and expiry is near"):
                counts["call_tasks"] += 1
        elif status == states.INTERIM_COVER:
            until = parse_any(attrs.get("interim_end"))
            if until is None:
                continue
            left = (until - today).days
            if left <= 3:
                if add_to_call_list(ctx, book, case, "COVER_NOTE_ENDING", "cover note about to lapse without the official certificate", suffix=":interim"):
                    counts["interim_escalations"] += 1
            elif left <= 10:
                reasons = ["NOT_A_RENEWAL"]
                sent = send_resubmission(ctx, case, f"interim:{cid}:{today}", reasons, followup=True)
                if sent and book.record_event(cid, "INTERIM_REMINDER_SENT", payload=sent, idem_key=f"interim:{cid}"):
                    counts["interim_reminders"] += 1
    book.flush()
    return counts


def compliance_gaps(ctx: Context, as_of=None) -> list[dict[str, Any]]:
    """Vehicles whose insurance has lapsed (per FMS) with no pending valid document and no escalation: must always be empty (near-zero tolerance)."""
    as_of = as_of or ctx.run_date
    book = ctx.casebook()
    open_cases = {c["subject_key"]: c for c in book.all() if c["status"] in states.OPEN_STATES}
    handled = {states.AUTO_VERIFIED, states.NEEDS_REVIEW, states.ESCALATED, states.INTERIM_COVER, states.DOC_RECEIVED, states.RESUBMISSION_REQUESTED}
    gaps = []
    report = ctx.fms.get_expiry_report(as_of.isoformat(), window_days=0)
    for row in report.itertuples():
        expiry = parse_any(row.INS_EXPIRY)
        if expiry is None or expiry >= as_of:
            continue
        case = open_cases.get(row.VEH_REGN)
        called = case is not None and _recently_called(ctx, case)
        if case is None or (case["status"] not in handled and not called):
            gaps.append({"VEH_REGN": row.VEH_REGN, "INS_EXPIRY": row.INS_EXPIRY, "case_status": case and case["status"]})
    return gaps


def _recently_called(ctx: Context, case: dict[str, Any]) -> bool:
    """An officer recorded a call within call_again_after_days: the case is being handled even though it is off the call list for now."""
    last = parse_any(case["attrs"].get("last_call_done"))
    return bool(last) and (ctx.run_date - last).days <= int(ctx.config.threshold("call_again_after_days", 2))

