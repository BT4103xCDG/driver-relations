"""INS-8: the email to the driver when a document is rejected (I8). Drivers without an email address get a manual call task instead."""
from __future__ import annotations

from typing import Any

from cdg_common.adapters import EmailMessage

from ..context import Context
from ..ingestion.reminders import usable_email
from .checks import PRECEDENCE


def driver_reason_text(ctx: Context, reasons: list[str], veh: str, expiry: str | None) -> str:
    """The reasons the driver must act on (hard ones, in precedence order), in plain language."""
    catalog = ctx.config.reasons()
    parts = []
    for code in sorted(reasons, key=lambda r: PRECEDENCE.index(r) if r in PRECEDENCE else 99):
        entry = catalog.get(code)
        if entry and entry.get("severity") == "hard" and entry.get("driver_message"):
            parts.append("- " + entry["driver_message"].format(veh=veh, expiry=expiry or "n/a"))
    return "\n".join(parts) or "- The document could not be accepted. Please send a clear copy of your current certificate of insurance."


def send_template(ctx: Context, case: dict[str, Any], template: str, **values: Any) -> dict[str, str]:
    """Email the case's driver from a config.yml template ({} when there is no usable email)."""
    veh = case["subject_key"]
    email = usable_email((ctx.fms.get_driver(veh) or {}).get("EMAIL"))
    if not email or "NO_EMAIL" in case["exception_codes"]:
        return {}
    text = ctx.config.render(template, token=case["case_id"], veh=veh, name=(case["attrs"].get("driver_name") or "driver").title(), **values)
    return {"email": ctx.mailbox.send(EmailMessage("", ctx.config.get("sim.dr_address"), [email], text["subject"], text["body"], ctx.clock.now_iso()))}


def draft_resubmission(ctx: Context, case: dict[str, Any], reasons: list[str], followup: bool = False) -> dict[str, str]:
    """The email asking the driver for a new document, ready to send or to edit: to ('' when FMS has no usable email), subject, body."""
    veh = case["subject_key"]
    email = usable_email((ctx.fms.get_driver(veh) or {}).get("EMAIL"))
    values = dict(token=case["case_id"], veh=veh, name=(case["attrs"].get("driver_name") or "driver").title(), expiry=case["expiry_date"] or "n/a",
                  reason_text=driver_reason_text(ctx, reasons, veh, case["expiry_date"]))
    template = "encrypted_email" if reasons[:1] == ["ENCRYPTED_DOC"] else ("followup_email" if followup else "resubmission_email")
    text = ctx.config.render(template, **values)
    return {"to": "" if not email or "NO_EMAIL" in case["exception_codes"] else email, "subject": text["subject"], "body": text["body"]}


def send_resubmission(ctx: Context, case: dict[str, Any], doc_key: str, reasons: list[str], followup: bool = False,
                      message: dict[str, str] | None = None) -> dict[str, str]:
    """Email the driver: the templated email, or `message` (to, subject, body) as an officer edited it. Returns what was sent
    ({} when there is no usable address: the officer call list covers those drivers)."""
    draft = {**draft_resubmission(ctx, case, reasons, followup), **(message or {})}
    to = usable_email(draft["to"])
    if not to:
        return {}
    return {"email": ctx.mailbox.send(EmailMessage("", ctx.config.get("sim.dr_address"), [to], draft["subject"], draft["body"], ctx.clock.now_iso()))}
