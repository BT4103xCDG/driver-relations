"""Day 0: on the insurance expiry date FMS de-associates the vehicle from its driver, so the vehicle can no longer be driven.

A driver still logged into the Driver App blocks the de-association: the case then goes on the officer call list, and the team phones the
driver to log out. Either way the case, the driver's name and contact stay known to DR-10, so reminders and calls continue; an approved
renewal re-associates the vehicle (FMS does that with the insurance update).
"""
from __future__ import annotations

from .. import states
from ..context import Context

DEASSOCIATED, PENDING_LOGOUT = "DEASSOCIATED", "PENDING_LOGOUT"
CALLABLE = {states.NEW, states.REMINDED, states.RESUBMISSION_REQUESTED, states.ESCALATED}      # cases waiting on an approval keep their status


def apply_day0(ctx: Context) -> dict[str, int]:
    """Let FMS run its Day-0 job, then record on each open case what happened to its vehicle."""
    ctx.fms.run_day0_deassociation(ctx.run_date.isoformat())
    book = ctx.casebook()
    counts = {"deassociated": 0, "pending_logout": 0}
    for case in book.all():
        if case["status"] not in states.OPEN_STATES:
            continue
        cid = case["case_id"]
        assignment = ctx.fms.get_assignment(case["subject_key"]) or {}
        status = assignment.get("status")
        if status == DEASSOCIATED and book.record_event(cid, "VEHICLE_DEASSOCIATED", reason="insurance expired: vehicle de-associated from the driver in FMS",
                                                        idem_key=f"deassoc:{cid}"):
            book.update(cid, fms_assignment=DEASSOCIATED, deassociated_at=assignment.get("deassociated_at"))
            counts["deassociated"] += 1
        elif status == PENDING_LOGOUT and book.record_event(cid, "DEASSOCIATION_BLOCKED", reason="driver still logged into the Driver App",
                                                            idem_key=f"deassoc-blocked:{cid}"):
            book.update(cid, fms_assignment=PENDING_LOGOUT)
            if case["status"] in CALLABLE:
                book.transition(cid, states.ESCALATED, reason="driver still logged into the Driver App: call them to log out",
                                next_action="CALL", next_action_date=ctx.run_date.isoformat())
            counts["pending_logout"] += 1
    book.flush()
    return counts
