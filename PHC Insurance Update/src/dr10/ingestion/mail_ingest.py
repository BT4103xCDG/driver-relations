"""INS-6: poll the DR mailbox, match each driver email to a case, store attachments, detect problems.

Matching order: (1) the [DR10-...] token in subject/body, (2) the sender address = the driver's email in FMS,
(3) a vehicle plate written in the subject/body. Documents that still cannot be matched are extracted anyway and get a
fourth chance by the plate inside the document (see ocr_extraction/main.py). Whatever cannot be matched lands in the
UNMATCHED queue for an officer.

What drivers actually send is handled before anything is read:
  - automatic replies (out-of-office, mail server notices) are recorded and ignored, so they never reach an officer
  - mail from one address beyond `max_emails_per_sender_per_day` waits in the mailbox for the next run (protects the queue and the LLM budget)
  - an attachment over `max_attachment_mb` is not read; the driver is asked for a smaller file
  - the same file twice for the same case is a duplicate; sent again after it was rejected, the driver is told why it still cannot be accepted
    (the same file for two different vehicles, such as a fleet policy schedule, is read for each)
  - an email with no attachment for a case still waiting for a document gets a short reply; an officer also reads it
  - a document for a vehicle with no case yet (an early renewal) opens the case the FMS query would open later
"""
from __future__ import annotations

import hashlib
import io
import re
from email.utils import parseaddr
from pathlib import Path
from typing import Any

import pandas as pd
from PIL import Image
from pypdf import PdfReader

from cdg_common import vehicle

from .. import states, tokens
from ..context import Context

BRONZE_DOCS = "dr10.inbound_docs"
COLUMNS = ["doc_key", "message_id", "att_idx", "kind", "from_addr", "received_ts", "subject", "body_snippet", "filename", "file_uri",
           "mime", "size", "sha256", "is_encrypted", "matched_case_id", "match_method", "status", "duplicate_of", "ingested_at", "extracted"]
NOISE_NAME = re.compile(r"signature|logo|image0|banner|footer|icon", re.I)


def _is_noise(filename: str, mime: str, data: bytes) -> bool:
    if not mime.startswith("image/"):
        return False
    try:
        with Image.open(io.BytesIO(data)) as img:
            w, h = img.size
    except Exception:
        return False
    return (NOISE_NAME.search(filename) is not None and len(data) < 60_000) or (w < 200 and h < 120)


AUTO_SUBJECT = re.compile(r"^\s*(automatic reply|auto(matic)?[- ]?reply|out of (the )?office|ooo\b|auto:|undeliverable|delivery status notification|mail delivery failed)", re.I)
AUTO_SENDER = re.compile(r"^(mailer-daemon|postmaster|no-?reply)@", re.I)
AWAITING_DOCUMENT = {states.NEW, states.REMINDED, states.RESUBMISSION_REQUESTED, states.ESCALATED}


def _is_auto_reply(msg) -> bool:
    headers = {k.lower(): str(v).lower() for k, v in (getattr(msg, "headers", None) or {}).items()}
    if headers.get("auto-submitted", "no") != "no" or "x-autoreply" in headers or "x-autorespond" in headers:
        return True
    return bool(AUTO_SUBJECT.search(msg.subject or "") or AUTO_SENDER.search(parseaddr(msg.from_addr or "")[1]))


def _is_encrypted_pdf(data: bytes) -> bool:
    try:
        reader = PdfReader(io.BytesIO(data))
        return bool(reader.is_encrypted and reader.decrypt("") == 0)
    except Exception:
        return False


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_")[:80]


def open_case_index(book) -> dict[str, list[dict]]:
    index: dict[str, list[dict]] = {}
    for case in book.all():
        if case["status"] in states.OPEN_STATES:
            index.setdefault(case["subject_key"], []).append(case)
    for cases in index.values():
        cases.sort(key=lambda c: c["created_at"])
    return index


def match_case(ctx: Context, book, index: dict[str, list[dict]], from_addr: str, subject: str, body: str) -> tuple[str | None, str | None]:
    """Returns (case_id, method) or (None, None)."""
    tok = tokens.parse_token(subject) or tokens.parse_token(body)
    if tok:
        case_id, veh = tok
        existing = book.get(case_id)
        if existing and existing["status"] in states.OPEN_STATES:
            return case_id, "token"
        if index.get(veh):
            return index[veh][-1]["case_id"], "token_vehicle"
    address = parseaddr(from_addr or "")[1].lower()
    if address:
        candidates = [c for veh in ctx.fms.vehicles_for_email(address) for c in index.get(veh, [])]
        if len(candidates) == 1:
            return candidates[0]["case_id"], "sender"
    plates = [p for p in vehicle.find_plates(f"{subject}\n{body}") if p in index]
    if len(plates) == 1:
        return index[plates[0]][-1]["case_id"], "body_plate"
    return None, None


def ingest_mail(ctx: Context) -> dict[str, int]:
    book = ctx.casebook()
    index = open_case_index(book)
    existing = ctx.store.read(BRONZE_DOCS, default=pd.DataFrame(columns=COLUMNS))
    seen: dict[tuple[str, str | None], str] = {                    # (file hash, case) -> first document: a duplicate is per case
        (r.sha256, r.matched_case_id if isinstance(r.matched_case_id, str) else None): r.doc_key
        for r in existing.itertuples() if r.status != "DUPLICATE" and isinstance(r.sha256, str)}
    rows: list[dict[str, Any]] = []
    counts = dict(messages=0, documents=0, duplicates=0, noise=0, encrypted=0, unmatched=0, matched=0)
    processed: list[str] = []
    stored = set(existing["message_id"].dropna())                    # messages already ingested: a mailbox that hands one over again must not store it twice
    folder_root = Path(ctx.files_root or ctx.root) / "insurance_docs"

    from ..validate_insurance.responses import driver_reason_text, send_template
    from .cases import open_early_renewal_case
    routes = ctx.store.read("dr10.routes", default=pd.DataFrame(columns=["doc_key", "route", "reasons"]))
    rejected = {r.doc_key: str(r.reasons or "").split(",") for r in routes.itertuples() if r.route == states.RESUBMISSION_REQUESTED}
    per_sender: dict[str, int] = {}
    sender_cap = int(ctx.config.threshold("max_emails_per_sender_per_day", 30))
    limit_mb = float(ctx.config.threshold("max_attachment_mb", 20))
    counts.update(auto_replies=0, deferred=0, too_large=0, replies=0, early_renewals=0)

    def reply(case_id: str, template: str, idem: str, **values) -> None:
        if book.record_event(case_id, "AUTO_REPLY_SENT", reason=template, idem_key=idem):
            sent = send_template(ctx, book.get(case_id), template, **values)
            counts["replies"] += int(bool(sent))

    for msg in ctx.mailbox.fetch_new():
        if msg.message_id in stored:
            processed.append(msg.message_id)
            continue
        sender = parseaddr(msg.from_addr or "")[1].lower()
        per_sender[sender] = per_sender.get(sender, 0) + 1
        if per_sender[sender] > sender_cap:                          # not marked processed: it is read at the next run
            counts["deferred"] += 1
            continue
        counts["messages"] += 1
        base = dict(message_id=msg.message_id, from_addr=sender, received_ts=msg.received_ts, subject=msg.subject,
                    body_snippet=" ".join(msg.body.split())[:240], ingested_at=ctx.clock.now_iso(), extracted=False)
        if _is_auto_reply(msg):
            rows.append(dict(base, doc_key=f"{msg.message_id}#msg", att_idx=-1, kind="MESSAGE", filename=None, file_uri=None, mime=None, size=0, sha256=None,
                             is_encrypted=False, matched_case_id=None, match_method=None, status="IGNORED_AUTO_REPLY", duplicate_of=None, extracted=True))
            counts["auto_replies"] += 1
            processed.append(msg.message_id)
            continue
        case_id, method = match_case(ctx, book, index, msg.from_addr, msg.subject, msg.body)
        if case_id is None and msg.attachments:                      # an early renewal: the vehicle has no case yet
            address = parseaddr(msg.from_addr or "")[1].lower()
            vehicles = ctx.fms.vehicles_for_email(address) if address else []
            plates = [p for p in vehicle.find_plates(f"{msg.subject}\n{msg.body}") if ctx.fms.get_policy(p)]
            candidates = vehicles if len(vehicles) == 1 else plates if len(plates) == 1 else []
            if candidates and (opened := open_early_renewal_case(ctx, book, candidates[0])):
                case_id, method = opened, "early_renewal"
                index.setdefault(candidates[0], []).append(book.get(opened))
                counts["early_renewals"] += 1
        usable = 0
        for idx, att in enumerate(msg.attachments):
            doc_key = f"{msg.message_id}#{idx}"
            digest = hashlib.sha256(att.data).hexdigest()
            row = dict(base, doc_key=doc_key, att_idx=idx, kind="ATTACHMENT", filename=att.filename, mime=att.content_type, size=len(att.data),
                       sha256=digest, is_encrypted=False, file_uri=None, matched_case_id=case_id, match_method=method, duplicate_of=None)
            earlier = seen.get((digest, case_id))
            if _is_noise(att.filename, att.content_type, att.data):
                row.update(status="IGNORED_NOISE", extracted=True)
                counts["noise"] += 1
            elif len(att.data) > limit_mb * 1024 * 1024:
                row.update(status="TOO_LARGE", extracted=True)
                counts["too_large"] += 1
                if case_id:
                    reply(case_id, "too_large_email", f"toolarge:{doc_key}", limit_mb=f"{limit_mb:g}")
            elif earlier:                                                # the same file again for the same case
                row.update(status="DUPLICATE", duplicate_of=earlier, extracted=True)
                counts["duplicates"] += 1
                if case_id and earlier in rejected and book.get(case_id)["status"] in states.OPEN_STATES:
                    case = book.get(case_id)
                    reply(case_id, "already_rejected_email", f"dupreply:{doc_key}",
                          reason_text=driver_reason_text(ctx, rejected[earlier], case["subject_key"], case["expiry_date"]))
            else:
                usable += 1
                folder = folder_root / msg.received_ts[:10]
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / f"{_safe(msg.message_id)}_{idx}_{_safe(att.filename)}"
                path.write_bytes(att.data)
                row.update(file_uri=str(path), status="NEW")
                if att.content_type == "application/pdf" or att.filename.lower().endswith(".pdf"):
                    row["is_encrypted"] = _is_encrypted_pdf(att.data)
                    counts["encrypted"] += int(row["is_encrypted"])
                seen[(digest, case_id)] = doc_key
                counts["documents"] += 1
            rows.append(row)
        if usable == 0 and not msg.attachments:                  # a text-only reply: nothing to extract, an officer reads it
            rows.append(dict(base, doc_key=f"{msg.message_id}#msg", att_idx=-1, kind="MESSAGE", filename=None, file_uri=None, mime=None, size=0,
                             sha256=None, is_encrypted=False, matched_case_id=case_id, match_method=method,
                             status="MATCHED_NO_DOC" if case_id else "UNMATCHED", duplicate_of=None, extracted=True))
            if case_id and book.get(case_id)["status"] in AWAITING_DOCUMENT:
                reply(case_id, "no_attachment_email", f"noattach:{msg.message_id}")
        if case_id and usable:
            book.transition(case_id, states.DOC_RECEIVED, reason=f"email {msg.message_id} ({method})", event_type="DOC_RECEIVED",
                            idem_key=f"msg:{msg.message_id}")
            counts["matched"] += 1
        elif usable:
            counts["unmatched"] += 1
        processed.append(msg.message_id)

    book.flush()
    if rows:
        frame = pd.DataFrame(rows)
        for col in COLUMNS:
            if col not in frame.columns:
                frame[col] = None
        ctx.store.append(BRONZE_DOCS, frame[COLUMNS])
    ctx.mailbox.mark_processed(processed)
    return counts
