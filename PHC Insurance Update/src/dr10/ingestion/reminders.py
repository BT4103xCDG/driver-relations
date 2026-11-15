"""INS-5: reminders (FR4). Draft email steps for active insurance expiring in 30, 14, or 7 days.

There is no SMS and no automated calling. A driver we cannot email, and any case still without a document at the `call_task`
step (or already overdue), lands on the officer's call list (status ESCALATED, next action CALL); the officer phones manually.
Daily reminder runs create drafts only; officers send them from the review app.
"""
from __future__ import annotations

import json
from datetime import date
from typing import Any

import pandas as pd

from cdg_common.adapters import EmailMessage
from cdg_common.buckets import days_to_expiry

from .. import states
from ..context import Context

ELIGIBLE = {states.NEW, states.REMINDED, states.ESCALATED}
REMINDER_OFFSETS = (30, 14, 7)
SETTINGS_TABLE = "ops.reminder_settings"
SETTINGS_COLUMNS = ["workflow", "automatic_enabled", "updated_at", "updated_by"]


def usable_email(value: Any) -> str | None:
    value = value.strip() if isinstance(value, str) else ""
    return value if "@" in value else None


def _value(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text and text.lower() not in {"nan", "none", "null"} else None


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value:
        return json.loads(value)
    return {}


def _draft_issues(draft: dict[str, Any]) -> list[str]:
    issues = []
    if not usable_email(draft.get("email_to")):
        issues.append("Driver email address")
    if not _value(draft.get("driver_name")):
        issues.append("Driver name")
    if not _value(draft.get("vehicle")):
        issues.append("VEH_REGN")
    if not _value(draft.get("expiry")):
        issues.append("Insurance expiry date")
    return issues


def _is_scheduled_draft(draft: dict[str, Any]) -> bool:
    return draft.get("kind") == "scheduled" and draft.get("offset_days") in REMINDER_OFFSETS


def ensure_automation_setting(ctx: Context) -> None:
    """Create the default-off setting when the workflow is first set up."""
    settings = ctx.store.read(SETTINGS_TABLE)
    if settings is not None and not settings.empty and (settings["workflow"] == "dr10").any():
        return
    initial = pd.DataFrame([{
        "workflow": "dr10", "automatic_enabled": False,
        "updated_at": ctx.clock.now_iso(), "updated_by": "system",
    }], columns=SETTINGS_COLUMNS)
    if settings is not None and not settings.empty:
        initial = pd.concat([settings, initial], ignore_index=True)
    ctx.store.write(SETTINGS_TABLE, initial)


def automatic_reminders_enabled(ctx: Context) -> bool:
    settings = ctx.store.read(SETTINGS_TABLE)
    if settings is None or settings.empty:
        return False
    row = settings[settings["workflow"] == "dr10"]
    if row.empty:
        return False
    value = row.iloc[-1]["automatic_enabled"]
    if isinstance(value, str):
        if value.lower() not in {"true", "false"}:
            raise ValueError(f"Invalid automatic reminder setting: {value}")
        return value.lower() == "true"
    if value not in (True, False, 0, 1):
        raise ValueError(f"Invalid automatic reminder setting: {value}")
    return bool(value)


def set_automatic_reminders(ctx: Context, enabled: bool, officer: str) -> bool:
    """Persist the app-level setting and return its previous value."""
    previous = automatic_reminders_enabled(ctx)
    ensure_automation_setting(ctx)
    settings = ctx.store.read(SETTINGS_TABLE)
    other_workflows = settings[settings["workflow"] != "dr10"] if settings is not None else pd.DataFrame(columns=SETTINGS_COLUMNS)
    updated = pd.DataFrame([{
        "workflow": "dr10", "automatic_enabled": enabled,
        "updated_at": ctx.clock.now_iso(), "updated_by": officer,
    }], columns=SETTINGS_COLUMNS)
    ctx.store.write(SETTINGS_TABLE, pd.concat([other_workflows, updated], ignore_index=True))
    return previous


def is_pending_rollover(draft: dict[str, Any], run_date: date) -> bool:
    created_at = draft.get("created_at")
    return isinstance(created_at, str) and created_at[:10] < run_date.isoformat()


def can_send_reminder(draft: dict[str, Any], case: dict[str, Any] | None, run_date: date) -> bool:
    if not _is_scheduled_draft(draft) or draft["issues"] or case is None or case["status"] not in ELIGIBLE:
        return False
    days = days_to_expiry(case.get("expiry_date"), run_date)
    if days is None or not 0 <= days <= max(REMINDER_OFFSETS):
        return False
    due_offsets = [offset for offset in REMINDER_OFFSETS if days <= offset]
    return bool(due_offsets) and draft["offset_days"] == min(due_offsets)


def pending_reminder_drafts(events) -> list[dict[str, Any]]:
    """Return supported scheduled reminder drafts that have not been sent or superseded."""
    pending: dict[str, dict[str, Any]] = {}
    if events.empty:
        return []
    for row in events.itertuples():
        payload = _mapping(row.payload)
        draft_id = payload.get("draft_id")
        if not draft_id:
            continue
        if row.event_type == "REMINDER_DRAFTED":
            pending[draft_id] = {**payload, "case_id": row.case_id, "created_at": row.ts}
        elif row.event_type == "REMINDER_DRAFT_UPDATED" and draft_id in pending:
            pending[draft_id].update(payload)
        elif row.event_type in {"REMINDER_SENT", "REMINDER_DRAFT_SUPERSEDED"}:
            pending.pop(draft_id, None)
    scheduled = [draft for draft in pending.values() if _is_scheduled_draft(draft)]
    for draft in scheduled:
        draft["issues"] = _draft_issues(draft)
    return sorted(scheduled, key=lambda draft: draft["created_at"])


def _days_text(days: int | None) -> str:
    if days is None:
        return "has no insurance on record"
    if days < 0:
        return f"expired {-days} day{'s' if days != -1 else ''} ago"
    if days == 0:
        return "expires today"
    return f"expires in {days} day{'s' if days != 1 else ''}"


def _draft(ctx: Context, case: dict, template_base: str, contact: dict, draft_id: str,
           kind: str, offset_days: int | None = None) -> dict[str, Any]:
    email = usable_email(contact.get("EMAIL"))
    name = _value(case["attrs"].get("driver_name")) or _value(contact.get("DRV_NM"))
    vehicle = _value(case.get("subject_key"))
    expiry = _value(case.get("expiry_date"))
    values = dict(token=case["case_id"], veh=vehicle or "unknown vehicle", name=(name or "driver").title(),
                  expiry=expiry or "n/a", days_text=_days_text(case["days_to_expiry"]))
    text = ctx.config.render(f"{template_base}_email", **values)
    payload = {
        "draft_id": draft_id, "kind": kind, "offset_days": offset_days,
        "email_to": email or "", "driver_name": name or "", "vehicle": vehicle or "", "expiry": expiry or "",
        "subject": text["subject"], "body": text["body"],
    }
    payload["issues"] = _draft_issues(payload)
    return payload


def update_reminder_draft(ctx: Context, officer: str, draft_id: str, edits: dict[str, str]) -> dict[str, Any]:
    """Save officer edits to a pending reminder draft and recalculate its identification issues."""
    editable = {"email_to", "driver_name", "vehicle", "expiry", "subject", "body"}
    unknown = set(edits) - editable
    if unknown:
        raise ValueError(f"Unsupported reminder fields: {', '.join(sorted(unknown))}")
    if any(not isinstance(value, str) for value in edits.values()):
        raise ValueError("Reminder edits must be text.")

    book = ctx.casebook()
    draft = next((item for item in pending_reminder_drafts(book.events_frame()) if item["draft_id"] == draft_id), None)
    if draft is None:
        raise ValueError("This reminder is no longer pending.")
    updated = {**draft, **{key: value.strip() for key, value in edits.items()}}
    updated["issues"] = _draft_issues(updated)
    payload = {key: updated[key] for key in (*editable, "issues") if key in updated}
    payload["draft_id"] = draft_id
    book.record_event(draft["case_id"], "REMINDER_DRAFT_UPDATED", actor=officer, payload=payload)
    book.flush()
    return updated


def send_reminder(ctx: Context, officer: str, draft_id: str) -> dict[str, Any]:
    """Send one pending reminder draft after checking its recorded fields and current case status."""
    book = ctx.casebook()
    draft = next((item for item in pending_reminder_drafts(book.events_frame()) if item["draft_id"] == draft_id), None)
    if draft is None:
        raise ValueError("This reminder is no longer pending.")
    if draft["issues"]:
        raise ValueError("Cannot send this reminder: " + ", ".join(draft["issues"]) + " must be identified.")
    case = book.get(draft["case_id"])
    if case is None or case["status"] not in ELIGIBLE:
        raise ValueError("This case is no longer eligible for a reminder.")
    if not can_send_reminder(draft, case, ctx.run_date):
        raise ValueError("This reminder is no longer due for an identifiable, unexpired insurance policy.")
    email = usable_email(draft.get("email_to"))
    if not email:
        raise ValueError("Cannot send this reminder: the driver's email address is missing or invalid.")

    message_id = ctx.mailbox.send(EmailMessage(
        "", ctx.config.get("sim.dr_address"), [email], draft["subject"], draft["body"],
        ctx.clock.now_iso(), in_reply_to=None,
    ))
    payload = {
        "draft_id": draft_id, "kind": draft["kind"], "email_to": email, "message_id": message_id,
        "driver_name": draft.get("driver_name", ""), "vehicle": draft.get("vehicle", ""),
        "expiry": draft.get("expiry", ""),
    }
    if draft.get("offset_days") is not None:
        payload["offset_days"] = draft["offset_days"]
    book.record_event(case["case_id"], "REMINDER_SENT", actor=officer, payload=payload, idem_key=f"sent:{draft_id}")
    book.update(case["case_id"], days_to_expiry=days_to_expiry(case["expiry_date"], ctx.run_date))
    if case["status"] == states.NEW:
        book.transition(case["case_id"], states.REMINDED, actor=officer, reason=f"{draft['kind']} reminder sent")
    book.flush()
    return {"email": message_id, "email_to": email}


def send_all_reminders(ctx: Context, officer: str, draft_ids: set[str] | None = None) -> dict[str, Any]:
    """Send only issue-free drafts whose cases are still eligible. One reminder that cannot be sent (the mail server refuses it, say)
    never stops the others: it is listed in `failed`, logged on its case (REMINDER_SEND_FAILED) and stays pending, so it is tried again."""
    book = ctx.casebook()
    drafts = pending_reminder_drafts(book.events_frame())
    if draft_ids is not None:
        drafts = [draft for draft in drafts if draft["draft_id"] in draft_ids]
    result = {"sent": 0, "skipped_issues": 0, "skipped_ineligible": 0, "failed": []}
    for draft in drafts:
        if draft["issues"]:
            result["skipped_issues"] += 1
            continue
        if not can_send_reminder(draft, book.get(draft["case_id"]), ctx.run_date):
            result["skipped_ineligible"] += 1
            continue
        try:
            send_reminder(ctx, officer, draft["draft_id"])
        except ValueError as err:
            if "no longer eligible" in str(err):
                result["skipped_ineligible"] += 1
            else:
                _send_failed(ctx, officer, draft, str(err), result)
        except Exception as err:                                             # noqa: BLE001  (a mailbox / connector error: keep going)
            _send_failed(ctx, officer, draft, f"{type(err).__name__}: {err}", result)
        else:
            result["sent"] += 1
    return result


def _send_failed(ctx: Context, officer: str, draft: dict[str, Any], error: str, result: dict[str, Any]) -> None:
    result["failed"].append((draft["draft_id"], error))
    book = ctx.casebook()
    book.record_event(draft["case_id"], "REMINDER_SEND_FAILED", actor=officer, reason=error[:300], payload={"draft_id": draft["draft_id"]})
    book.flush()


def _call_task(ctx: Context, book, case: dict, reason: str) -> bool:
    """Put the case on the officer call list (once)."""
    cid = case["case_id"]
    if not book.record_event(cid, "CALL_TASK_CREATED", reason=reason, idem_key=f"call:{cid}"):
        return False
    if case["status"] != states.ESCALATED:
        book.transition(cid, states.ESCALATED, reason=reason, next_action="CALL", next_action_date=ctx.run_date.isoformat())
    return True


def run_reminders(ctx: Context) -> dict[str, int]:
    """Draft D-30/D-14/D-7 reminders for identifiable insurance and create call tasks."""
    today = ctx.run_date
    cfg = ctx.config
    steps = [
        step for step in cfg.reminder_steps("dr10")
        if step["action"] == "REMIND" and step["offset_days"] in REMINDER_OFFSETS
    ]
    call_step = next((s for s in cfg.reminder_steps("dr10") if s["action"] == "CALL_TASK"), None)
    book = ctx.casebook()
    counts = {"scheduled": 0, "overdue": 0, "no_insurance": 0, "call_tasks": 0}
    pending = {draft["draft_id"]: draft for draft in pending_reminder_drafts(book.events_frame())}
    for case in book.all():
        if case["status"] not in ELIGIBLE:
            continue
        cid, codes = case["case_id"], case["exception_codes"]
        days = days_to_expiry(case["expiry_date"], today)
        case["days_to_expiry"] = days
        contact = ctx.fms.get_driver(case["subject_key"]) or {}
        due = [step for step in steps if days is not None and 0 <= days <= step["offset_days"]]
        current = min(due, key=lambda step: step["offset_days"]) if due else None
        kind, template, key = None, None, None
        if current is not None and not book.seen(f"rem:{cid}:{current['step']}"):
            for earlier in due:
                if earlier is not current:
                    book.record_event(cid, "REMINDER_SKIPPED", reason=f"{earlier['step']} superseded by {current['step']}",
                                      idem_key=f"rem:{cid}:{earlier['step']}")
            kind, template, key = "scheduled", "reminder", f"rem:{cid}:{current['step']}"

        case_pending = [draft for draft in pending.values() if draft["case_id"] == cid]
        if days is None or days < 0 or days > max(REMINDER_OFFSETS):
            for old in case_pending:
                book.record_event(cid, "REMINDER_DRAFT_SUPERSEDED", reason="insurance is no longer within a reminder window",
                                  payload={"draft_id": old["draft_id"]}, idem_key=f"superseded:{old['draft_id']}")
                pending.pop(old["draft_id"], None)
            case_pending = []
        if kind is not None:
            offset_days = current["offset_days"]
            draft_id = key
            with ctx.metrics.step(cid, "dr10", f"reminder_{kind}"):
                for old in case_pending:
                    if old.get("offset_days") != offset_days:
                        book.record_event(cid, "REMINDER_DRAFT_SUPERSEDED", reason="a newer reminder draft replaced it",
                                          payload={"draft_id": old["draft_id"]}, idem_key=f"superseded:{old['draft_id']}")
                        pending.pop(old["draft_id"], None)
                draft = _draft(ctx, case, template, contact, draft_id, kind, offset_days)
                if book.record_event(cid, "REMINDER_DRAFTED", payload=draft, idem_key=key):
                    pending[draft_id] = {**draft, "case_id": cid}
                    counts[kind] += 1
        urgent = (
            "NO_INSURANCE_ON_RECORD" in codes
            or (days is not None and days < 0)
            or (call_step is not None and days is not None and days <= call_step["offset_days"])
        )
        if urgent or (kind == "scheduled" and "NO_EMAIL" in codes):
            reason = (
                "overdue" if days is not None and days < 0 else
                "no insurance on record" if "NO_INSURANCE_ON_RECORD" in codes else
                "no email on file" if "NO_EMAIL" in codes else f"no document with {days} days left"
            )
            counts["call_tasks"] += int(_call_task(ctx, book, case, reason))
    book.flush()
    ctx.metrics.flush()
    if automatic_reminders_enabled(ctx):                                    # a failed send is reported, never stops the daily run
        result = send_all_reminders(ctx, "system")
        counts.update(auto_sent=result["sent"], auto_failed=len(result["failed"]))
    return counts
