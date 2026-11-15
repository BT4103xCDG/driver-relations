"""INS-6, the extraction step: OCR -> markdown file -> LLM -> JSON fields, for every ingested document not read yet -> dr10.extractions.

    extract_pending   the batch step (called by the pipeline)
    extract_document  one file -> Extraction; only insurance documents reach the LLM (a keyword check sorts COI / cover letter / other first)
Supporting files: ocr.py (text layer or RapidOCR), markdown.py, classify.py, llm_fields.py (the prompt), fields.py, patterns.py.
"""
from __future__ import annotations

import re

import time
from pathlib import Path
from typing import Any

import pandas as pd

from cdg_common.llm import LlmClient, LlmError

from .. import states
from ..context import Context
from ..ingestion.cases import open_early_renewal_case
from ..ingestion.mail_ingest import BRONZE_DOCS, open_case_index
from .classify import classify
from .fields import FIELD_NAMES, Extraction, extraction_to_json
from .llm_fields import extract_fields
from .markdown import save_markdown, to_markdown
from .ocr import DocText, EncryptedDocument, read_document

SILVER = "dr10.extractions"
#: wording that addresses the model rather than describing insurance: a sign someone is trying to steer the extraction
SUSPICIOUS_TEXT = re.compile(r"ignore (all |the )?(previous|above|prior) (instructions|text)|disregard (the )?(previous|above)|system prompt|"
                             r"you are (an? )?(ai|assistant|language model)|(return|output|answer) (only )?(json|the following)|\bas an ai\b", re.I)


# ---- one document -------------------------------------------------------------------------------------------------------
def extract_text(text: DocText, title: str, llm: LlmClient | None, markdown_dir: Path | None = None, min_chars: int = 40,
                 max_chars: int = 3500, max_tokens: int = 500) -> Extraction:
    base = dict(ocr_conf=text.mean_conf, engine=text.engine)
    if text.error or text.n_chars < min_chars:
        return Extraction(doc_type="OTHER", flags=["UNREADABLE"], **base)
    markdown = to_markdown(text, title)
    uri = save_markdown(markdown, markdown_dir, title) if markdown_dir else None
    doc_type, _ = classify(text.text)
    if doc_type == "OTHER":
        return Extraction(doc_type="OTHER", markdown_uri=uri, **base)
    try:
        ex = extract_fields(markdown, llm, max_chars, max_tokens) if llm else None
        error = None if llm else "no LLM client configured"
    except LlmError as err:
        ex, error = None, str(err)[:300]
    if ex is None:
        return Extraction(doc_type=doc_type, markdown_uri=uri, flags=["EXTRACTION_FAILED"], note=error, **base)
    ex.doc_type = ex.doc_type if ex.doc_type in ("COI", "COVER_LETTER", "OTHER") else doc_type
    ex.ocr_conf, ex.engine, ex.markdown_uri = base["ocr_conf"], base["engine"], uri
    if SUSPICIOUS_TEXT.search(markdown):                             # text written to steer the model; check R9 sends it to an officer
        ex.flags.append("SUSPICIOUS_TEXT")
    return ex


def extract_document(path: str | Path, title: str, llm: LlmClient | None, markdown_dir: Path | None = None, min_conf: float = 0.5,
                     min_chars: int = 40, max_chars: int = 3500, password: str | None = None, max_tokens: int = 500) -> Extraction:
    """Read a file and extract. Encrypted PDFs come back as an empty extraction flagged ENCRYPTED_DOC."""
    try:
        text = read_document(path, min_conf=min_conf, min_chars=min_chars, password=password)
    except EncryptedDocument:
        return Extraction(doc_type="OTHER", flags=["ENCRYPTED_DOC"], engine="pdf")
    return extract_text(text, title, llm, markdown_dir, min_chars, max_chars, max_tokens)


# ---- the batch step ----------------------------------------------------------------------------------------------------------
def to_row(doc_key: str, ex: Extraction, seconds: float = 0.0) -> dict[str, Any]:
    row: dict[str, Any] = dict(doc_key=doc_key, doc_type=ex.doc_type, engine=ex.engine, ocr_conf=round(ex.ocr_conf, 4), flags=",".join(ex.flags),
                               end_candidates=",".join(ex.end_candidates), note=ex.note, markdown_uri=ex.markdown_uri, extract_seconds=round(seconds, 3),
                               extraction_json=extraction_to_json(ex))
    row.update({name: ex.value(name) for name in FIELD_NAMES})
    return row


def _failed_keys(ctx: Context) -> set[str]:
    """Documents whose LLM call failed earlier are read again, but only once an LLM is available (an outage must not burn a retry every run)."""
    silver = ctx.store.read(SILVER)
    if silver is None or silver.empty or ctx.llm is None or not getattr(ctx.llm, "available", False):
        return set()
    return set(silver.loc[silver["flags"].fillna("").str.contains("EXTRACTION_FAILED"), "doc_key"])


def extract_pending(ctx: Context, limit: int | None = None) -> dict[str, int]:
    bronze = ctx.store.read(BRONZE_DOCS)
    if bronze is None or bronze.empty:
        return {"extracted": 0}
    retry = _failed_keys(ctx)
    pending = bronze[~bronze["extracted"].astype(bool) | bronze["doc_key"].isin(retry)]
    pending = pending.drop_duplicates("doc_key")
    if limit:
        pending = pending.head(limit)
    min_conf = float(ctx.config.threshold("ocr_min_confidence", 0.5))
    min_chars = int(ctx.config.threshold("unreadable_min_chars", 40))
    max_chars = int(ctx.config.threshold("llm_max_chars", 3500))
    max_tokens = int(ctx.config.get("llm.extraction_max_tokens", 500))
    markdown_dir = Path(ctx.files_root or ctx.root) / "markdown"
    rows, updates = [], {}
    book = ctx.casebook()
    index = open_case_index(book)
    counts = {"missing_file": 0, "extracted": 0, "unreadable": 0, "encrypted": 0, "not_insurance": 0, "llm_failed": 0, "plate_matched": 0, "still_unmatched": 0}
    for doc in pending.itertuples():
        t0 = time.perf_counter()
        if not isinstance(doc.file_uri, str) or not Path(doc.file_uri).exists():           # the stored file is gone (for example it was on another compute's local disk)
            counts["missing_file"] += 1
            if doc.doc_key in retry:                                                       # a retry cannot read it: leave it with the officer as it was
                continue
            ex = Extraction(doc_type="OTHER", flags=["UNREADABLE"], note=f"file not found: {doc.file_uri}")
        else:
            ex = extract_document(doc.file_uri, doc.doc_key, ctx.llm, markdown_dir, min_conf, min_chars, max_chars, max_tokens=max_tokens)
        seconds = time.perf_counter() - t0
        case_id, method = (doc.matched_case_id if isinstance(doc.matched_case_id, str) else None), doc.match_method
        if case_id is None:                                          # fourth chance: the plate inside the document
            plate = ex.value("vehicle_no")
            if plate and not index.get(plate) and (opened := open_early_renewal_case(ctx, book, plate)):   # an early renewal: open its case
                index[plate] = [book.get(opened)]
            if plate and len(index.get(plate, [])) == 1:
                case_id, method = index[plate][0]["case_id"], "document_plate"
                book.transition(case_id, states.DOC_RECEIVED, reason=f"document {doc.doc_key} plate match", event_type="DOC_RECEIVED",
                                idem_key=f"doc:{doc.doc_key}")
                counts["plate_matched"] += 1
            else:
                counts["still_unmatched"] += 1
        updates[doc.doc_key] = (case_id, method)
        rows.append(to_row(doc.doc_key, ex, seconds))
        ctx.metrics.record(case_id or doc.doc_key, "dr10", "extract", seconds=seconds)
        counts["extracted"] += 1
        counts["unreadable"] += int("UNREADABLE" in ex.flags)
        counts["encrypted"] += int("ENCRYPTED_DOC" in ex.flags)
        counts["llm_failed"] += int("EXTRACTION_FAILED" in ex.flags)
        counts["not_insurance"] += int(ex.doc_type == "OTHER" and not ex.flags)
    book.flush()
    ctx.metrics.flush()
    ctx.store.upsert(SILVER, pd.DataFrame(rows), keys=["doc_key"])
    bronze = ctx.store.read(BRONZE_DOCS)
    bronze.loc[bronze["doc_key"].isin(updates), "extracted"] = True
    for key, (case_id, method) in updates.items():
        bronze.loc[bronze["doc_key"] == key, ["matched_case_id", "match_method"]] = [case_id, method]
    ctx.store.write(BRONZE_DOCS, bronze)
    return counts
