"""What the extraction step produces for one document: plain values read by the LLM from the OCR markdown, plus flags."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

FIELD_NAMES = ("vehicle_no", "policy_holder", "insurer", "policy_no", "start", "end", "issue")


@dataclass
class Extraction:
    doc_type: str | None                                         # COI | COVER_LETTER | OTHER
    fields: dict[str, Any] = field(default_factory=dict)         # FIELD_NAMES -> normalised value or None
    end_candidates: list[str] = field(default_factory=list)      # every expiry-like date the model saw (ISO)
    grounded: dict[str, bool] = field(default_factory=dict)      # is the value really written in the document text?
    ocr_conf: float = 0.0
    engine: str = ""
    markdown_uri: str | None = None
    flags: list[str] = field(default_factory=list)               # UNREADABLE, ENCRYPTED_DOC, EXTRACTION_FAILED, PLATE_UNCLEAR
    note: str | None = None                                      # why EXTRACTION_FAILED: what the LLM endpoint said

    def value(self, name: str) -> Any:
        return self.fields.get(name)


def extraction_to_json(ex: Extraction) -> str:
    return json.dumps(asdict(ex), default=str)


def extraction_from_json(raw: str) -> Extraction:
    return Extraction(**json.loads(raw))
