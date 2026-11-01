"""Document type: COI | COVER_LETTER | OTHER, from the title block and the presence of insurance vocabulary.

OCR output differs between machines (library versions): the same photo can come back as 'MOTOR COVER NOTE' on a laptop and as 'MOTORCOVERNOTE'
on Databricks. So the text is compared with its spaces and punctuation removed ("squashed"): the vocabulary and the titles are matched as
letters, not as words.
"""
from __future__ import annotations

import re

INSURANCE_WORDS = ("insurance", "insured", "policy", "cover", "certificate", "vehicle", "registration", "premium")     # distinct ones needed: 3
COVER = re.compile(r"covernote|coverletter|temporarycover")
COI = re.compile(r"certificateof(?:motor)?insurance|certificate/|confirmationofmotorinsurance|motorinsurancecertificate|policyschedule")


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9/]", "", text.lower())


def classify(text: str) -> tuple[str, float]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    head = _squash("\n".join(lines[:14]))
    body = _squash(text)
    hits = sum(word in body for word in INSURANCE_WORDS)
    if hits < 3:
        return "OTHER", 0.9 if hits == 0 else 0.7
    if COVER.search(head):
        return "COVER_LETTER", 0.95
    if COI.search(head):
        return "COI", 0.95
    if COVER.search(body) and not COI.search(body):
        return "COVER_LETTER", 0.7
    return "COI", 0.75
