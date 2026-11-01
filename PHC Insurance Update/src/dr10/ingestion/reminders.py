"""INS-5: reminders (FR4). Email steps from ref.reminder_calendar, urgent repeats for overdue / uninsured vehicles.

There is no SMS and no automated calling. A driver we cannot email, and any case still without a document at the `call_task`
step (or already overdue), lands on the officer's call list (status ESCALATED, next action CALL); the officer phones manually.
"""
from __future__ import annotations

from typing import Any

from cdg_common.adapters import EmailMessage
from cdg_common.buckets import days_to_expiry
from cdg_common.dates import parse_any

from .. import states
from ..context import Context

ELIGIBLE = {states.NEW, states.REMINDED, states.ESCALATED}


def usable_email(value: Any) -> str | None:
    return value if isinstance(value, str) and "@" in value else None


def _days_text(days: int | None) -> str:
    if days is None:
        return "has no insurance on record"
    if days < 0:
        return f"expired {-days} day{'s' if days != -1 else ''} ago"
    if days == 0:
        return "expires today"
    return f"expires in {days} day{'s' if days != 1 else ''}"


def _send(ctx: Context, case: dict, template_base: str, contact: dict, **extra: Any) -> dict[str, Any]:
    email = usable_email(contact.get("EMAIL"))
    if not email or "NO_EMAIL" in case["exception_codes"]:
        return {}
    values = dict(token=case["case_id"], veh=case["subject_key"], name=(case["attrs"].get("driver_name") or "driver").title(),
                  expiry=case["expiry_date"] or "n/a", days_text=_days_text(case["days_to_expiry"]), **extra)
    text = ctx.config.render(f"{template_base}_email", **values)
    return {"email": ctx.mailbox.send(EmailMessage("", ctx.config.get("sim.dr_address"), [email], text["subject"], text["body"], ctx.clock.now_iso(), in_reply_to=None))}


def _call_task(ctx: Context, book, case: dict, reason: str) -> bool:
    """Put the case on the officer call list (once)."""
    cid = case["case_id"]
    if not book.record_event(cid, "CALL_TASK_CREATED", reason=reason, idem_key=f"call:{cid}"):
        return False
    if case["status"] != states.ESCALATED:
        book.transition(cid, states.ESCALATED, reason=reason, next_action="CALL", next_action_date=ctx.run_date.isoformat())
    return True


def run_reminders(ctx: Context) -> dict[str, int]:
    today = ctx.run_date
    cfg = ctx.config
    steps = [s for s in cfg.reminder_steps("dr10") if s["action"] == "REMIND"]
    call_step = next((s for s in cfg.reminder_steps("dr10") if s["action"] == "CALL_TASK"), None)
    repeat_days = int(cfg.threshold("overdue_repeat_days", 7))
    book = ctx.casebook()
    counts = {"scheduled": 0, "overdue": 0, "no_insurance": 0, "call_tasks": 0}
    for case in book.all():
        if case["status"] not in ELIGIBLE:
            continue
        cid, codes = case["case_id"], case["exception_codes"]
        days = days_to_expiry(case["expiry_date"], today)
        case["days_to_expiry"] = days
        contact = ctx.fms.get_driver(case["subject_key"]) or {}
        last = parse_any(case["attrs"].get("last_reminder_date"))
        due_repeat = last is None or (today - last).days >= repeat_days
        kind, template, key = None, None, None
        if "NO_INSURANCE_ON_RECORD" in codes:
            if due_repeat:
                kind, template, key = "no_insurance", "no_insurance", f"rem:{cid}:none:{today}"
        elif days is not None and days < 0:
            if due_repeat:
                kind, template, key = "overdue", "overdue", f"rem:{cid}:overdue:{today}"
        else:
            due = [s for s in steps if days is not None and days <= s["offset_days"]]
            if due:
                current = min(due, key=lambda s: s["offset_days"])             # most advanced step that is due
                if not book.seen(f"rem:{cid}:{current['step']}"):
                    for earlier in due:
                        if earlier is not current:
                            book.record_event(cid, "REMINDER_SKIPPED", reason=f"{earlier['step']} superseded by {current['step']}",
                                              idem_key=f"rem:{cid}:{earlier['step']}")
                    kind, template, key = "scheduled", "reminder", f"rem:{cid}:{current['step']}"
        if kind is not None:
            with ctx.metrics.step(cid, "dr10", f"reminder_{kind}"):
                sent = _send(ctx, case, template, contact)
            if sent and book.record_event(cid, "REMINDER_SENT", payload={"kind": kind, **sent}, idem_key=key):
                counts[kind] += 1
                book.update(cid, last_reminder_date=today.isoformat(), days_to_expiry=days)
                if case["status"] == states.NEW:
                    book.transition(cid, states.REMINDED, reason=f"{kind} reminder sent")
            elif not sent:                                                    # no email address: a person must make contact
                book.record_event(cid, "REMINDER_FAILED", reason="no usable email in FMS", idem_key=key)
        urgent = kind in ("overdue", "no_insurance") or (call_step is not None and days is not None and days <= call_step["offset_days"])
        if urgent or (kind is not None and "NO_EMAIL" in codes):
            reason = {"overdue": "overdue", "no_insurance": "no insurance on record"}.get(kind or "", "no email on file" if "NO_EMAIL" in codes else
                                                                                         f"no document with {days} days left")
            counts["call_tasks"] += int(_call_task(ctx, book, case, reason))
    book.flush()
    ctx.metrics.flush()
    return counts
