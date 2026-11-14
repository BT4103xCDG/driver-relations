"""The five checks that decide whether an insurance document is good (INS-8). Pure functions: Extraction + CaseContext + Config in, results out.

    R1  the document can be read as an insurance certificate or cover note
    R2  its vehicle number is the case's vehicle
    R3  the insurance is not expired (and has enough cover left)
    R4  it extends the cover FMS already holds
    R5  the values the LLM returned are really written in the document

They run in this order. Each gives PASS, FAIL (with a one-sentence reason) or SKIPPED (an earlier check made it meaningless).
A `hard` failure sends the document back to the driver, a `soft` failure sends it to an officer, no failure = AUTO_VERIFIED.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable

from cdg_common.config import Config
from cdg_common.dates import iso, parse_any

from ..casectx import CaseContext
from ..ocr_extraction.fields import Extraction

#: when several reasons apply, the first in this list is the one reported to the driver / shown first to the officer
PRECEDENCE = ["ENCRYPTED_DOC", "UNREADABLE", "NOT_INSURANCE", "EXTRACTION_FAILED", "VEHICLE_MISMATCH", "MISSING_VEHICLE", "MISSING_EXPIRY",
              "EXPIRED", "NOT_A_RENEWAL", "EXPIRING_SOON", "UNVERIFIED_EXTRACTION"]


@dataclass
class RuleResult:
    rule_id: str
    name: str
    passed: bool
    severity: str                     # hard | soft | info
    reason: str | None = None         # reason code, set on failure
    detail: str = ""                  # one short sentence: why it failed (or what was found)
    skipped: bool = False

    @property
    def status(self) -> str:
        return "SKIPPED" if self.skipped else ("PASS" if self.passed else "FAIL")


@dataclass
class Facts:
    ex: Extraction
    cc: CaseContext
    cfg: Config
    end: date | None
    latest_end: date | None           # the latest expiry-like date on the document (candidates included)

    @property
    def run(self) -> date:
        return self.cc.run_date


def _pass(rid: str, name: str, detail: str = "") -> RuleResult:
    return RuleResult(rid, name, True, "info", None, detail)


def _fail(rid: str, name: str, severity: str, reason: str, detail: str) -> RuleResult:
    return RuleResult(rid, name, False, severity, reason, detail)


def _skip(rid: str, name: str, why: str) -> RuleResult:
    return RuleResult(rid, name, True, "info", None, why, skipped=True)


R1 = "Document can be read as an insurance certificate or cover note"
R2 = "Vehicle number matches the case"
R3 = "Insurance is not expired"
R4 = "Extends the current FMS cover"
R5 = "Extracted values are really written in the document"


def r1_readable(f: Facts) -> RuleResult:
    if "ENCRYPTED_DOC" in f.ex.flags:
        return _fail("R1", R1, "hard", "ENCRYPTED_DOC", "the PDF is password-protected")
    if "UNREADABLE" in f.ex.flags:
        return _fail("R1", R1, "hard", "UNREADABLE", "OCR found almost no text")
    if f.ex.doc_type == "OTHER":
        return _fail("R1", R1, "hard", "NOT_INSURANCE", "not a certificate of insurance or cover note")
    if "EXTRACTION_FAILED" in f.ex.flags:
        return _fail("R1", R1, "soft", "EXTRACTION_FAILED", f"the LLM could not be reached ({f.ex.note or 'no answer'}); an officer must read the document")
    return _pass("R1", R1, {"COI": "certificate of insurance", "COVER_LETTER": "cover note"}.get(f.ex.doc_type or "", ""))


def r2_vehicle(f: Facts) -> RuleResult:
    plate = f.ex.value("vehicle_no")
    if plate is None:
        if "PLATE_UNCLEAR" in f.ex.flags:                     # printed but garbled by OCR: a person reads it from the image
            return _fail("R2", R2, "soft", "UNVERIFIED_EXTRACTION", f"vehicle number unclear ({f.ex.note}); case is {f.cc.veh_regn}")
        return _fail("R2", R2, "hard", "MISSING_VEHICLE", "no vehicle number found on the document")
    if plate != f.cc.veh_regn:
        if not f.ex.grounded.get("vehicle_no"):              # the model's reading of garbled OCR, not printed in the text: a person checks, the driver is not rejected
            return _fail("R2", R2, "soft", "UNVERIFIED_EXTRACTION", f"read as {plate}, which is not found literally in the document text; case is {f.cc.veh_regn}")
        return _fail("R2", R2, "hard", "VEHICLE_MISMATCH", f"document shows {plate}, case is {f.cc.veh_regn}")
    return _pass("R2", R2, plate)


def r3_not_expired(f: Facts) -> RuleResult:
    if f.end is None:
        return _fail("R3", R3, "hard", "MISSING_EXPIRY", "no expiry date found on the document")
    if f.latest_end < f.run:
        return _fail("R3", R3, "hard", "EXPIRED", f"expired on {iso(f.latest_end)}")
    left = (f.latest_end - f.run).days
    if f.ex.doc_type != "COVER_LETTER" and left < int(f.cfg.threshold("min_remaining_days", 30)):
        return _fail("R3", R3, "soft", "EXPIRING_SOON", f"only {left} days of cover left")
    return _pass("R3", R3, f"expires {iso(f.end)}, {left} days left")


def r4_extends(f: Facts) -> RuleResult:
    cur = f.cc.current_expiry
    if f.end is None:
        return _skip("R4", R4, "no expiry date")
    if cur and f.end <= cur and f.latest_end < f.run + timedelta(days=36500):      # a far-future year is an OCR slip, not 'no renewal'
        return _fail("R4", R4, "hard", "NOT_A_RENEWAL", f"ends {iso(f.end)}, FMS cover already runs to {iso(cur)}")
    return _pass("R4", R4, f"ends {iso(f.end)}")


def r5_grounded(f: Facts) -> RuleResult:
    missing = [k for k in ("vehicle_no", "end") if f.ex.value(k) and not f.ex.grounded.get(k)]
    if missing:
        return _fail("R5", R5, "soft", "UNVERIFIED_EXTRACTION", f"{', '.join(missing)} not found literally in the document text")
    return _pass("R5", R5)


#: what each check reads: the extraction JSON fields, and what it compares them with (shown by scripts/check_json.py and docs)
READS = {
    "R1": "flags (ENCRYPTED_DOC, UNREADABLE, EXTRACTION_FAILED), doc_type",
    "R2": "fields.vehicle_no  vs  the case's vehicle",
    "R3": "fields.end, end_candidates, doc_type  vs  the run date and min_remaining_days",
    "R4": "fields.end  vs  the expiry FMS holds for the vehicle",
    "R5": "grounded.vehicle_no, grounded.end (and the fields they belong to)",
}

CHECKS: list[tuple[str, str, Callable[[Facts], RuleResult]]] = [
    ("R1", R1, r1_readable), ("R2", R2, r2_vehicle), ("R3", R3, r3_not_expired), ("R4", R4, r4_extends), ("R5", R5, r5_grounded),
]


def run_checks(ex: Extraction, cc: CaseContext, cfg: Config) -> list[RuleResult]:
    end = parse_any(ex.value("end"))
    candidates = [d for d in (parse_any(c) for c in ex.end_candidates) if d]
    facts = Facts(ex, cc, cfg, end, max(candidates + [end]) if end else None)
    out: list[RuleResult] = []
    for rid, name, check in CHECKS:
        if out and rid != "R1" and not out[0].passed:                    # R1 failed: nothing else can be judged
            out.append(_skip(rid, name, "R1 failed"))
        else:
            out.append(check(facts))
    return out
