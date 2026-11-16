"""What the officer sees about a case: which list it is on, its status, its insurance today, and the one thing to do next.

    list         exactly one of:
                   In progress  the insurance is still running and no renewal is approved yet (a case opens when the vehicle reaches
                                FMS's 60-day expiry list; until the first reminder 30 days before expiry it is "Not due yet")
                   Expired      the insurance has run out (or there is none on record), no renewal has been approved and the vehicle
                                is still with the driver in FMS (approve a waiting renewal, call, or remove it from FMS)
                   Closed       resolved: Renewed (approved, FMS updated) or Removed from FMS (expired, taken off the driver by an
                                officer; if the driver later sends a renewal the case is back on Expired to approve it)
                   Replaced     an older policy cycle that a newer case took over (in no list; found by search)
    status       where the renewal is: Not due yet, Reminder to send, Reminder sent, Waiting for document, Checking document,
                 Needs officer review, Ready to approve, Asked to resend, Temporary cover, Renewed, Removed from FMS, Replaced
    insurance    "Expires 30 Nov (14 days)", "Expired 17 Oct (30 days ago)", "Cover note until 29 Oct", "No insurance on record", "Renewed to ..."
    next action  one: deciding a waiting document first, then a call, then FMS removal (Expired only), then reminder problems, then waiting
    also         anything else that is true at the same time, shown in the case detail only

Pure functions: a case, its events and its pending reminder drafts in; text out. Labels come from config.yml (wording, reason_catalog).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from cdg_common.buckets import days_to_expiry
from cdg_common.config import Config
from cdg_common.dates import parse_any

from .. import states
from ..validate_insurance.checks import PRECEDENCE

LISTS = ("In progress", "Expired", "Closed")
FIRST_REMINDER_DAYS = 30                          # before this many days to expiry an open case is "Not due yet"
DOCUMENT_WAITING = {states.NEEDS_REVIEW, states.AUTO_VERIFIED, states.DOC_RECEIVED}
CALL_TEXT = {                                     # older events stored only a sentence: read the reason code back from it
    "overdue": "OVERDUE", "no insurance on record": "NO_INSURANCE", "no email on file": "NO_EMAIL",
    "no valid document and expiry is near": "NO_VALID_DOC_NEAR_EXPIRY", "cover note about to lapse": "COVER_NOTE_ENDING",
    "driver still logged into the driver app": "LOGGED_IN", "no document with": "NO_DOC_NEAR_EXPIRY",
}


@dataclass
class CaseStatus:
    list: str
    status: str
    insurance: str
    next_action: str
    also: list[str] = field(default_factory=list)
    stage_code: str = ""
    on_call_list: bool = False
    removable: bool = False                       # Expired and due for removal from FMS (the officer does it by hand)


def _day(iso: Any) -> str:
    when = parse_any(str(iso)[:10]) if iso else None
    return f"{when.day} {when:%b}" if when else "?"


def _ordered(codes: list[str]) -> list[str]:
    return sorted(codes, key=lambda c: PRECEDENCE.index(c) if c in PRECEDENCE else len(PRECEDENCE))


def _rows(events: pd.DataFrame | list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if events is None:
        return []
    rows = events.to_dict("records") if isinstance(events, pd.DataFrame) else list(events)
    return sorted(rows, key=lambda r: (str(r.get("ts")), str(r.get("event_id"))))


def stage_code(case: dict[str, Any], events: list[dict[str, Any]]) -> str:
    """The case's status, or for a case on the call list (ESCALATED) the status it had before."""
    status = case["status"]
    if status != states.ESCALATED:
        return status
    before = case["attrs"].get("before_call") or next((e["from_status"] for e in reversed(events) if e.get("to_status") == states.ESCALATED
                                                       and e.get("from_status") not in (None, states.ESCALATED)), None)
    return before or states.REMINDED


def call_reason(case: dict[str, Any], events: list[dict[str, Any]]) -> tuple[str, str]:
    """(reason code, officer's note) of the case's place on the call list."""
    attrs = case["attrs"]
    if attrs.get("call_reason"):
        return attrs["call_reason"], attrs.get("call_note") or ""
    if attrs.get("fms_assignment") == "PENDING_LOGOUT":
        return "LOGGED_IN", ""
    for e in reversed(events):
        if e.get("event_type") == "OFFICER_ESCALATED":
            return "OFFICER", "" if e.get("reason") == "escalated by officer" else (e.get("reason") or "")
        if e.get("event_type") in ("CALL_TASK_CREATED", "DEASSOCIATION_BLOCKED") or e.get("to_status") == states.ESCALATED:
            text = (e.get("reason") or "").lower()
            for start, code in CALL_TEXT.items():
                if text.startswith(start):
                    return code, ""
    return "OFFICER", ""


def describe(case: dict[str, Any], events: pd.DataFrame | list[dict[str, Any]] | None, drafts: list[dict[str, Any]], run_date: date,
             cfg: Config) -> CaseStatus:
    rows = _rows(events)
    words = cfg.get("wording", {}) or {}
    call_labels = words.get("call_reasons", {})
    labels = {code: entry.get("label") or code for code, entry in cfg.reasons().items()}
    attrs, codes = case["attrs"], case.get("exception_codes") or []
    stage = stage_code(case, rows)
    days = days_to_expiry(case.get("expiry_date"), run_date)
    fms = attrs.get("fms_assignment")
    on_call = case["status"] == states.ESCALATED
    interim_until = parse_any(attrs.get("interim_end"))
    sent = [r["ts"] for r in rows if r.get("event_type") == "REMINDER_SENT"]
    failed = [r["ts"] for r in rows if r.get("event_type") == "REMINDER_SEND_FAILED"]
    reminder_failed = bool(failed) and max(failed) > max(sent, default="")
    blocked = sorted({i.lower() for d in drafts for i in d.get("issues") or []})

    # ---- insurance today and the list ----
    if stage in (states.FMS_UPDATED, states.CLOSED):
        insurance = f"Renewed to {_day(attrs.get('proposed_end'))}" if attrs.get("proposed_end") else "Renewed"
        lst = "Closed"
    elif stage == states.SUPERSEDED:
        insurance, lst = "", "Replaced"
    else:
        covered_by_note = stage == states.INTERIM_COVER and interim_until and interim_until >= run_date
        if covered_by_note:
            insurance = f"Cover note until {_day(attrs.get('interim_end'))}"
        elif days is None:
            insurance = "No insurance on record"
        elif days < 0:
            insurance = f"Expired {_day(case.get('expiry_date'))} ({-days} day{'s' if days != -1 else ''} ago)"
        else:
            insurance = f"Expires {_day(case.get('expiry_date'))} ({'today' if days == 0 else f'{days} day' + ('s' if days != 1 else '')})"
        expired = not covered_by_note and (days is None or days < 0)
        removed = expired and fms == "DEASSOCIATED" and stage not in DOCUMENT_WAITING
        lst = "Closed" if removed else "Expired" if expired else "In progress"

    # ---- status ----
    status = {states.DOC_RECEIVED: "Checking document", states.AUTO_VERIFIED: "Ready to approve", states.NEEDS_REVIEW: "Needs officer review",
              states.RESUBMISSION_REQUESTED: "Asked to resend", states.INTERIM_COVER: "Temporary cover", states.FMS_UPDATED: "Renewed",
              states.CLOSED: "Renewed", states.SUPERSEDED: "Replaced"}.get(stage)
    if lst == "Closed" and stage not in (states.FMS_UPDATED, states.CLOSED):
        status = "Removed from FMS"
    if lst == "Expired":                                                 # the driver is assumed called by now: renewed, or removed
        status = {states.AUTO_VERIFIED: "Renewal to approve", states.NEEDS_REVIEW: "Renewal to review", states.DOC_RECEIVED: "Checking document"}.get(
            stage, "Removal blocked: driver logged in" if fms == "PENDING_LOGOUT" else "Not renewed")
    if status is None:                                                    # NEW / REMINDED: no document yet
        not_due = lst == "In progress" and days is not None and days > FIRST_REMINDER_DAYS
        status = "Reminder sent" if sent else "Reminder to send" if drafts else "Not due yet" if not_due else "Waiting for document"

    # ---- the one next action ----
    picked = _ordered(attrs.get("reasons") or [])
    removable = lst == "Expired" and fms in ("DUE", "PENDING_LOGOUT")
    late = " (expired while waiting for an officer)" if lst == "Expired" else ""
    if lst == "Expired" and stage not in DOCUMENT_WAITING:
        action = "Call driver to log out of the Driver App" if fms == "PENDING_LOGOUT" else "Remove from FMS"
    elif stage == states.NEEDS_REVIEW:
        action = "Review document" + late + ": " + ("; ".join(labels.get(c, c).lower() for c in picked[:2]) or "check the details")
    elif stage == states.AUTO_VERIFIED:
        action = ("Approve cover note (temporary cover)" if attrs.get("interim") else "Approve renewal") + late
    elif stage == states.DOC_RECEIVED:
        action = "None: document being checked"
    elif on_call:
        code, note = call_reason(case, rows)
        text = call_labels.get(code, code.lower().replace("_", " ")).format(days=days if days is not None else "?", until=_day(attrs.get("interim_end")))
        action = f"Call driver: {text}" + (f" ({note})" if note else "")
    elif attrs.get("pending_approval"):
        action = "None: the approval finishes on the next daily run"
    elif reminder_failed:
        action = "Check the driver's email: reminder failed to send"
    elif blocked:
        action = f"Add the driver's {', '.join(blocked)} to send the reminder"
    elif stage == states.RESUBMISSION_REQUESTED:
        asked = [r["ts"] for r in rows if r.get("event_type") in ("RESUBMISSION_SENT", "OFFICER_REJECTED", "FOLLOWUP_SENT")]
        action = f"Wait for new document (asked {_day(max(asked))})" if asked else "Wait for new document"
    elif stage == states.INTERIM_COVER:
        action = f"Wait for certificate (cover note until {_day(attrs.get('interim_end'))})"
    elif status == "Reminder sent":
        action = f"Wait for document (reminder sent {_day(max(sent))})"
    elif status == "Reminder to send":
        action = "Send reminder (Reminders tab)"
    elif status == "Removed from FMS":
        action = "None: if the driver sends a renewal, approving it puts the vehicle back"
    elif status == "Not due yet":
        first = parse_any(case.get("expiry_date")) - pd.Timedelta(days=FIRST_REMINDER_DAYS)
        action = f"None: first reminder on {first.day} {first:%b}"
    else:
        action = "None"

    # ---- everything else that is true now (case detail only) ----
    also = []
    if on_call and lst != "Expired" and not action.startswith("Call driver"):
        also.append("On the call list: " + call_labels.get(call_reason(case, rows)[0], "call the driver").format(
            days=days if days is not None else "?", until=_day(attrs.get("interim_end"))))
    if removable and not action.startswith(("Remove", "Call driver to log out")):
        also.append("To remove from FMS once the waiting document is decided (no valid insurance)")
    if fms == "DEASSOCIATED" and status != "Removed from FMS":
        also.append(f"Removed from FMS on {_day(attrs.get('deassociated_at'))}")
    if fms == "HELD":
        also.append(f"Kept in FMS while the cover note runs (until {_day(attrs.get('cover_until'))})")
    if blocked and not action.startswith("Add the driver's"):
        also.append(f"Reminder blocked: {', '.join(blocked)} missing")
    if "DATA_ERROR" in codes:
        also.append("Vehicle number in FMS looks invalid")
    if "RENTAL_ENDED" in codes:
        also.append("Rental has ended")
    return CaseStatus(lst, status, insurance, action, also, stage, on_call, removable)
