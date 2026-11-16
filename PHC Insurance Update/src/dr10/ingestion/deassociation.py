"""Day 0: once a vehicle's insurance has expired, it is due to be de-associated from its driver in FMS (the vehicle can no longer be driven).

Nothing is removed automatically. The daily run only marks the cases (queue column FMS = `due for removal`); an officer removes them, one
at a time or in bulk like bulk approve (actions.main.deassociate). A cover note the driver has sent (awaiting approval or approved, not sent
back) keeps the vehicle off that list until the cover note lapses too: a vehicle is due only when both the insurance and the cover note have
expired. A driver still logged into the Driver App blocks the removal: the case then goes on the officer call list, and the team phones the
driver to log out. Either way the case, the driver's name and contact stay known to DR-10, so reminders and calls continue; an approved
renewal re-associates the vehicle (FMS does that with the insurance update).
"""
from __future__ import annotations

from .. import states
from ..context import Context

DUE, HELD, PENDING_LOGOUT, DEASSOCIATED = "DUE", "HELD", "PENDING_LOGOUT", "DEASSOCIATED"
COVER_STATES = {states.AUTO_VERIFIED, states.NEEDS_REVIEW, states.INTERIM_COVER}      # a cover note that was not sent back to the driver
CALLABLE = {states.NEW, states.REMINDED, states.RESUBMISSION_REQUESTED, states.ESCALATED}      # cases waiting on an approval keep their status


def cover_note_until(case: dict) -> str | None:
    """End of the cover note on file for this case, if it still counts."""
    until = case["attrs"].get("interim_end") or case["attrs"].get("proposed_end")
    return until if case["status"] in COVER_STATES and case["attrs"].get("interim") and until else None


def mark_day0(ctx: Context) -> dict[str, int]:
    """Mark the open cases whose vehicle is due for removal (insurance expired, no cover note running) or kept by a cover note."""
    today = ctx.run_date.isoformat()
    book = ctx.casebook()
    counts = {"due": 0, "held_cover_note": 0}
    for case in book.all():
        if case["status"] not in states.OPEN_STATES:
            continue
        veh, cid, attrs = case["subject_key"], case["case_id"], case["attrs"]
        if (ctx.fms.get_assignment(veh) or {}).get("status") != "ASSOCIATED":
            continue                                                       # already removed, or waiting for the driver to log out
        expiry = (ctx.fms.get_policy(veh) or {}).get("INS_EXPIRY")
        if expiry and expiry > today:
            continue                                                       # still insured (no insurance on record at all is due as well)
        until = cover_note_until(case)
        if until and until >= today:
            if attrs.get("fms_assignment") != HELD or attrs.get("cover_until") != until:
                book.record_event(cid, "DEASSOCIATION_HELD", reason=f"insurance expired, but a cover note runs until {until}")
                book.update(cid, fms_assignment=HELD, cover_until=until)
                counts["held_cover_note"] += 1
        elif attrs.get("fms_assignment") != DUE:
            book.record_event(cid, "DEASSOCIATION_DUE", reason=(f"insurance expired {expiry}" if expiry else "no insurance on record")
                              + (f", cover note lapsed {until}" if until else ""))
            book.update(cid, fms_assignment=DUE)
            counts["due"] += 1
    book.flush()
    return counts
