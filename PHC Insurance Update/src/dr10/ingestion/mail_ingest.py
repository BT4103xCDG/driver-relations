"""INS-6: poll the DR mailbox, match each driver email to a case, store attachments, detect problems.

Matching order: (1) the [DR10-...] token in subject/body, (2) the sender address = the driver's email in FMS,
(3) a vehicle plate written in the subject/body. Documents that still cannot be matched are extracted anyway and get a
fourth chance by the plate inside the document (see ocr_extraction/main.py). Whatever cannot be matched lands in the
UNMATCHED queue for an officer.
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
    seen: dict[str, str] = {r.sha256: r.doc_key for r in existing.itertuples() if r.status != "DUPLICATE" and isinstance(r.sha256, str)}
    rows: list[dict[str, Any]] = []
    counts = dict(messages=0, documents=0, duplicates=0, noise=0, encrypted=0, unmatched=0, matched=0)
    processed: list[str] = []
    stored = set(existing["message_id"].dropna())                    # messages already ingested: a mailbox that hands one over again must not store it twice
    folder_root = Path(ctx.files_root or ctx.root) / "insurance_docs"

    for msg in ctx.mailbox.fetch_new():
        if msg.message_id in stored:
            processed.append(msg.message_id)
            continue
        counts["messages"] += 1
        case_id, method = match_case(ctx, book, index, msg.from_addr, msg.subject, msg.body)
        base = dict(message_id=msg.message_id, from_addr=parseaddr(msg.from_addr)[1].lower(), received_ts=msg.received_ts, subject=msg.subject,
                    body_snippet=" ".join(msg.body.split())[:240], ingested_at=ctx.clock.now_iso(), extracted=False)
        usable = 0
        for idx, att in enumerate(msg.attachments):
            doc_key = f"{msg.message_id}#{idx}"
            digest = hashlib.sha256(att.data).hexdigest()
            row = dict(base, doc_key=doc_key, att_idx=idx, kind="ATTACHMENT", filename=att.filename, mime=att.content_type, size=len(att.data),
                       sha256=digest, is_encrypted=False, file_uri=None, matched_case_id=case_id, match_method=method, duplicate_of=None)
            if _is_noise(att.filename, att.content_type, att.data):
                row.update(status="IGNORED_NOISE", extracted=True)
                counts["noise"] += 1
            elif digest in seen:
                row.update(status="DUPLICATE", duplicate_of=seen[digest], extracted=True)
                counts["duplicates"] += 1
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
                seen[digest] = doc_key
                counts["documents"] += 1
            rows.append(row)
        if usable == 0 and not msg.attachments:                  # a text-only reply: nothing to extract, an officer reads it
            rows.append(dict(base, doc_key=f"{msg.message_id}#msg", att_idx=-1, kind="MESSAGE", filename=None, file_uri=None, mime=None, size=0,
                             sha256=None, is_encrypted=False, matched_case_id=case_id, match_method=method,
                             status="MATCHED_NO_DOC" if case_id else "UNMATCHED", duplicate_of=None, extracted=True))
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
