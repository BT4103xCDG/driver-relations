"""INS-11: if reading a document fails, WHY did it fail? One file, a few checks, one answer per document.

For each of the nine test documents the reader's work is checked in the order it happens:

    1  OCR        the file can be opened and yields text            fails as  ENCRYPTED / NO_TEXT
    2  CLASSIFY   the text looks like an insurance document         fails as  NOT_RECOGNISED
    3  LLM        the model answered                                fails as  LLM_NO_ANSWER
    4  VEHICLE    the vehicle number read is the one printed        fails as  OCR_ERROR (the printed value is not in the OCR text)
    5  EXPIRY     the expiry date read is the one printed                  or  LLM_ERROR (it is in the OCR text but the model returned something else)

`stage` says where it went wrong (OCR, CLASSIFY, LLM, OK) and `why` says it in one sentence. An illegible document (the blurry photo)
is correct when the reader says so. It does not judge the routing: that is the five checks in validate_insurance.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from ..context import Context
from ..ocr_extraction.classify import classify
from cdg_common.llm import LlmError

from ..ocr_extraction.llm_fields import extract_fields
from ..ocr_extraction.markdown import to_markdown
from ..ocr_extraction.ocr import EncryptedDocument, read_document
from ..ocr_extraction.patterns import find_dates, ocr_fold
from ..synthesise_mock_data.test_documents import TEST_DOCUMENTS, TestDocument

MAX_DOCS = 20


@dataclass
class Verdict:
    stage: str          # OK | OCR | CLASSIFY | LLM
    reason: str         # OK | ENCRYPTED | NO_TEXT | NOT_RECOGNISED | LLM_NO_ANSWER | OCR_ERROR | LLM_ERROR
    why: str


def _in_text(field: str, expected: str, text: str) -> bool:
    if field == "vehicle_no":
        return expected.upper() in re.sub(r"[^A-Z0-9]", "", text.upper())
    wanted = pd.Timestamp(expected).date()
    return any(d == wanted for d, _, _ in find_dates(text))


def _diagnose(field: str, expected: str, got: str | None, ocr_text: str) -> Verdict | None:
    """None when the field was read correctly."""
    present = _in_text(field, expected, ocr_text)
    if got == expected and present:
        return None
    if got != expected and present:
        return Verdict("LLM", "LLM_ERROR", f"{field}: the OCR text contains {expected} but the model returned {got!r}")
    near = ocr_fold(expected)
    seen = next((w for w in re.findall(r"[A-Za-z0-9]{6,}", ocr_text) if field == "vehicle_no" and ocr_fold(w)[:5] == near[:5]), None)
    hint = f" (the OCR read {seen!r})" if seen else ""
    outcome = "was only recovered by the model's repair, so a person must confirm it" if got == expected else f"so the model returned {got!r}"
    return Verdict("OCR", "OCR_ERROR", f"{field}: {expected} is not in the OCR text{hint}; {outcome}")


def check_document(ctx: Context, doc: TestDocument, markdown_dir: Path | None = None) -> Verdict:
    try:
        text = read_document(doc.path, min_conf=float(ctx.config.threshold("ocr_min_confidence", 0.5)),
                             min_chars=int(ctx.config.threshold("unreadable_min_chars", 40)))
    except EncryptedDocument:
        return Verdict("OCR", "ENCRYPTED", "the PDF is password-protected")
    if text.error or text.n_chars < int(ctx.config.threshold("unreadable_min_chars", 40)):
        if doc.doc_type is None:                                            # an illegible document that was recognised as illegible
            return Verdict("OK", "OK", f"correctly flagged unreadable ({text.n_chars} characters, OCR confidence {text.mean_conf:.2f})")
        return Verdict("OCR", "NO_TEXT", f"OCR found {text.n_chars} characters (confidence {text.mean_conf:.2f}, engine {text.engine or 'none'})")
    if doc.doc_type is None:
        return Verdict("OCR", "NO_TEXT", "expected an illegible document but text was read")
    if classify(text.text)[0] == "OTHER":
        return Verdict("CLASSIFY", "NOT_RECOGNISED", "the text was read but does not look like an insurance document")
    try:
        extraction = extract_fields(to_markdown(text, doc.doc_id), ctx.llm, int(ctx.config.threshold("llm_max_chars", 3500))) if ctx.llm else None
        error = "no LLM client configured"
    except LlmError as err:
        extraction, error = None, str(err)[:300]
    if extraction is None:
        return Verdict("LLM", "LLM_NO_ANSWER", f"the LLM did not answer: {error}")
    for field, expected in (("vehicle_no", doc.vehicle_no), ("end", doc.end)):
        if expected is None:
            continue
        verdict = _diagnose(field, expected, extraction.value(field), text.text)
        if verdict:
            return verdict
    return Verdict("OK", "OK", f"vehicle {extraction.value('vehicle_no')} and expiry {extraction.value('end')} read correctly")


def check_documents(ctx: Context, documents: tuple[TestDocument, ...] = TEST_DOCUMENTS) -> pd.DataFrame:
    if len(documents) > MAX_DOCS:
        raise ValueError(f"OCR checks are capped at {MAX_DOCS} documents, got {len(documents)}")
    rows = []
    for doc in documents:
        v = check_document(ctx, doc)
        rows.append(dict(doc_id=doc.doc_id, ok=v.stage == "OK", stage=v.stage, reason=v.reason, why=v.why))
    return pd.DataFrame(rows)


def print_report(report: pd.DataFrame) -> None:
    print(report.to_string(index=False))
    print(f"\n{int(report.ok.sum())} of {len(report)} documents read correctly.", "Failures by stage:", report[~report.ok].stage.value_counts().to_dict())
