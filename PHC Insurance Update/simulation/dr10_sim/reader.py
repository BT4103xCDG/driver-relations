"""A stand-in for the LLM during simulated runs: it answers with what the document really prints, so weeks of replies cost no tokens.

It looks for a known vehicle number in the markdown it is shown (exactly, or within one OCR slip), picks that vehicle's document whose
policy number is also in the text, and returns the printed fields. It knows the generated documents (`documents.json`) and the nine
test-pack documents. Everything after the LLM (grounding, the five checks, routing) runs for real on its answer, and OCR runs for real
before it, so a garbled photo still fails the way it would with the real model. Pass `real=` to use the Databricks model instead.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .state import load_documents

EMPTY = {k: None for k in ("vehicle_no", "policy_holder", "insurer", "policy_no", "start", "end", "issue", "doc_type")} | {"end_candidates": []}


def _test_pack_records() -> list[dict[str, Any]]:
    from dr10.synthesise_mock_data.test_documents import TEST_DOCUMENTS
    return [dict(vehicle_no=d.vehicle_no, policy_holder=None, insurer=None, policy_no=None, start=None, end=d.end, issue=None,
                 doc_type=d.doc_type, end_candidates=[d.end] if d.end else []) for d in TEST_DOCUMENTS if d.vehicle_no]


def _misread(end: str | None) -> str | None:
    """The expiry an AI might return for an `ai_misread` document: a year later than printed, so it is not in the OCR text."""
    return f"{int(end[:4]) + 1}{end[4:]}" if end else end


class TruthReader:
    available = True
    last_provider = "scenario-truth"

    def __init__(self, root: str | Path, folder: str = "sim"):
        self.root, self.folder, self.calls = Path(root), folder, 0

    def _records(self) -> list[dict[str, Any]]:
        generated = [dict(vehicle_no=d["printed_vehicle"], policy_holder=d["holder"], insurer=d["insurer"], policy_no=d["policy_no"],
                          start=d["start"], end=end, issue=d["issue"], doc_type=d["doc_type"], end_candidates=[end] if end else [])
                     for d in load_documents(self.root, self.folder).values() if d["fault"] not in ("not_insurance", "unreadable")
                     for end in [_misread(d["end"]) if d["fault"] == "ai_misread" else d["end"]]]
        return generated + _test_pack_records()

    def complete_json(self, system: str, user: str, max_tokens: int = 600) -> dict[str, Any]:
        from rapidfuzz import fuzz

        from dr10.ocr_extraction.patterns import ocr_fold
        self.calls += 1
        if "checks FAILED" in user:                                       # the failed-checks summary
            failed = [line[2:] for line in user.splitlines() if line.startswith("- [")]
            return {"summary": "Simulated summary: " + "; ".join(failed)}
        text = ocr_fold(user.split("DOCUMENT:")[-1])
        records = [r for r in self._records() if r["vehicle_no"]]
        found = [r for r in records if ocr_fold(r["vehicle_no"]) in text] or \
                [r for r in records if fuzz.partial_ratio(ocr_fold(r["vehicle_no"]), text) >= 85]
        if not found:
            return dict(EMPTY)
        best = max(found, key=lambda r: bool(r["policy_no"] and ocr_fold(r["policy_no"]) in text))
        return dict(best)
