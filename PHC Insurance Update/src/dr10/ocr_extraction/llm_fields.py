"""Markdown -> JSON fields with the project's LLM client (the Databricks model). The only extractor.

The model's answer is never trusted blindly: it is parsed, normalised, format-checked, and every value is checked to be
literally present in the document text (`grounded`); the validation rules turn an ungrounded value into a review.
"""
from __future__ import annotations

import re
from typing import Any

from cdg_common.dates import iso, parse_any
from cdg_common.llm import LlmClient

from .fields import FIELD_NAMES, Extraction
from .patterns import find_dates, norm_name, norm_policy, plate_from

SYSTEM = "You extract fields from the OCR text (markdown) of a Singapore motor insurance document. You never guess."
PROMPT = """Return ONLY a json object with exactly these keys (use null when a value is not written in the document):
vehicle_no: vehicle registration number, e.g. SMH1234A
policy_holder: the insured / policy holder name
insurer: the insurance company
policy_no: the policy or certificate number
start: period of insurance start date, YYYY-MM-DD
end: period of insurance end / expiry date, YYYY-MM-DD
issue: date the document was issued, YYYY-MM-DD
end_candidates: list of the dates labelled as expiry / end of cover / valid until (YYYY-MM-DD); never the start, issue or other dates
doc_type: COI (certificate of insurance), COVER_LETTER (cover note / temporary cover) or OTHER (anything else)

DOCUMENT:
{markdown}
"""


def _in_text(name: str, value: Any, text: str, compact: str) -> bool:
    if value in (None, ""):
        return False
    if name == "vehicle_no":
        return str(value).upper() in compact
    if name in ("start", "end", "issue"):
        wanted = parse_any(value)
        return wanted is not None and any(d == wanted for d, _, _ in find_dates(text))
    if name == "policy_no":
        return re.sub(r"[^A-Z0-9]", "", str(value).upper()) in compact
    tokens = [t for t in re.split(r"\W+", str(value).upper()) if len(t) > 1]
    return bool(tokens) and all(t in text.upper() for t in tokens)


def extract_fields(markdown: str, llm: LlmClient, max_chars: int = 3500, max_tokens: int = 500) -> Extraction:
    """Raises LlmError (LlmUnavailable: the endpoint did not answer, with the reason) so the caller can flag EXTRACTION_FAILED."""
    data = llm.complete_json(SYSTEM, PROMPT.format(markdown=markdown[:max_chars]), max_tokens=max_tokens)
    raw_plate = str(data.get("vehicle_no") or "").strip()
    plate = plate_from(raw_plate)[0]
    ends = [iso(d) for d in (parse_any(e) for e in (data.get("end_candidates") or []) if isinstance(e, str)) if d]
    end = iso(parse_any(data.get("end")))
    if end and end not in ends:
        ends.insert(0, end)
    insurer = norm_name(data.get("insurer"))
    values = dict(vehicle_no=plate, policy_holder=norm_name(data.get("policy_holder")), insurer=insurer, policy_no=norm_policy(data.get("policy_no")),
                  start=iso(parse_any(data.get("start"))), end=end or (ends[0] if ends else None), issue=iso(parse_any(data.get("issue"))))
    compact = re.sub(r"[^A-Z0-9]", "", markdown.upper())
    grounded = {n: _in_text(n, values[n], markdown, compact) for n in FIELD_NAMES if n != "insurer"}
    grounded["insurer"] = bool(insurer) and _in_text("policy_holder", insurer, markdown, compact)
    doc_type = data.get("doc_type") if data.get("doc_type") in ("COI", "COVER_LETTER", "OTHER") else None
    unclear = bool(raw_plate) and plate is None                  # a vehicle number is printed but cannot be read as a plate (garbled OCR)
    return Extraction(doc_type=doc_type, fields=values, end_candidates=ends, grounded=grounded, flags=["PLATE_UNCLEAR"] if unclear else [],
                      note=f"vehicle number read as {raw_plate!r}, not a valid plate" if unclear else None, llm_answer=data)
