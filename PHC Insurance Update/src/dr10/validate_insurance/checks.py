"""The five checks that decide whether an insurance document is good (INS-8). Pure functions: Extraction + CaseContext + Config in, results out.

    R1  the document can be read as an insurance certificate or cover note
    R2  its vehicle number is the case's vehicle
    R3  the insurance is not expired (and has enough cover left)
    R4  it extends the cover FMS already holds
    R5  the AI and the OCR agree: the vehicle and expiry the AI returned are in the OCR text (a value the AI 'repaired' or guessed is flagged)

Optional checks, switched on in config.yml (`checks.extra`); each failure is soft, so it only sends the document to an officer:
    R6  the document gives one expiry date (two different ones suggest an altered document)
    R7  the new cover starts by the day after the current FMS expiry (no gap in cover)
    R8  the policy number is not already on file for another vehicle
    R9  the text holds no instructions aimed at the model (an attempt to steer the extraction)
    R10 the document shows the vehicle is covered for private-hire use
    R11 the policyholder on the document is the one FMS holds, or the driver

They run in this order. Each gives PASS, FAIL (with a one-sentence reason) or SKIPPED (an earlier check made it meaningless).
A `hard` failure sends the document back to the driver, a `soft` failure sends it to an officer, no failure = AUTO_VERIFIED.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

from rapidfuzz import fuzz

from cdg_common.config import Config
from cdg_common.dates import iso, parse_any

from ..casectx import CaseContext
from ..ocr_extraction.fields import Extraction

#: when several reasons apply, the first in this list is the one reported to the driver / shown first to the officer
PRECEDENCE = ["ENCRYPTED_DOC", "UNREADABLE", "NOT_INSURANCE", "EXTRACTION_FAILED", "VEHICLE_MISMATCH", "MISSING_VEHICLE", "MISSING_EXPIRY",
              "EXPIRED", "NOT_A_RENEWAL", "EXPIRING_SOON", "UNVERIFIED_EXTRACTION", "SUSPICIOUS_TEXT", "CONFLICTING_EXPIRY", "COVERAGE_GAP",
              "POLICY_REUSED", "PH_USE_NOT_SHOWN", "HOLDER_MISMATCH"]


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
R5 = "The AI's reading matches the OCR text"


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
            return _fail("R2", R2, "soft", "UNVERIFIED_EXTRACTION", f"the AI read {plate}, but the OCR text does not show it (check the image); case is {f.cc.veh_regn}")
        return _fail("R2", R2, "hard", "VEHICLE_MISMATCH", f"document shows {plate}, case is {f.cc.veh_regn}")
    return _pass("R2", R2, plate)


def r3_not_expired(f: Facts) -> RuleResult:
    if f.end is None:
        return _fail("R3", R3, "hard", "MISSING_EXPIRY", "no expiry date found on the document")
    if f.latest_end < f.run:
        return _fail("R3", R3, "hard", "EXPIRED", f"expired on {iso(f.latest_end)}")
    issued = parse_any(f.ex.value("issue"))
    if f.ex.doc_type == "COVER_LETTER" and issued:                  # a cover note only holds for cover_note_days from its issue date (I7)
        valid_until = issued + timedelta(days=int(f.cfg.threshold("cover_note_days", 30)))
        if valid_until < f.run:
            return _fail("R3", R3, "hard", "EXPIRED", f"cover note issued {iso(issued)} was valid until {iso(valid_until)}")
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
        return _fail("R5", R5, "soft", "UNVERIFIED_EXTRACTION", f"the AI and the OCR disagree on the {' and the '.join({'vehicle_no': 'vehicle number', 'end': 'expiry date'}[m] for m in missing)} (check the image)")
    return _pass("R5", R5)


R6 = "The document gives a single expiry date"
R7 = "The new cover starts without a gap"
R8 = "The policy number is not used by another vehicle"
R9 = "No instructions hidden in the document text"
R10 = "The document covers private-hire use"
R11 = "The policyholder matches FMS"

#: wording that shows private-hire use: "private hire (car)", PHV / PHC, "hire or reward", "hirer's business", ride-hailing
PRIVATE_HIRE = re.compile(r"private[\s-]*hire|\bp\.?h\.?[vc]\b|hire\s*or\s*reward|hirer'?s\s*business|ride[\s-]*hail", re.I)
HOLDER_MIN_SCORE = 85           # fuzzy match (0-100): OCR slips such as YATTNRJDE / YATTNRIDE still match, a different name does not


def r6_one_expiry(f: Facts) -> RuleResult:
    dates = sorted({d for d in (parse_any(c) for c in [f.ex.value("end"), *f.ex.end_candidates]) if d})
    if len(dates) > 1:
        return _fail("R6", R6, "soft", "CONFLICTING_EXPIRY", f"the document shows {len(dates)} expiry dates: {', '.join(iso(d) for d in dates)}")
    return _pass("R6", R6)


def r7_no_gap(f: Facts) -> RuleResult:
    start, cur = parse_any(f.ex.value("start")), f.cc.current_expiry
    if start is None or cur is None:
        return _skip("R7", R7, "no start date on the document, or no current expiry in FMS")
    if start > cur + timedelta(days=1):
        return _fail("R7", R7, "soft", "COVERAGE_GAP", f"cover ends {iso(cur)} in FMS but the new policy starts {iso(start)}: "
                                                         f"{(start - cur).days - 1} day(s) uninsured")
    return _pass("R7", R7, f"starts {iso(start)}")


def r8_policy_unique(f: Facts) -> RuleResult:
    policy = (f.ex.value("policy_no") or "").upper()
    owner = (f.cc.policies or {}).get(policy) if policy else None
    if owner and owner != f.cc.veh_regn:
        return _fail("R8", R8, "soft", "POLICY_REUSED", f"policy {policy} is already on file for {owner}")
    return _pass("R8", R8)


def r9_no_instructions(f: Facts) -> RuleResult:
    if "SUSPICIOUS_TEXT" in f.ex.flags:
        return _fail("R9", R9, "soft", "SUSPICIOUS_TEXT", "the text contains wording aimed at the model rather than insurance details")
    return _pass("R9", R9)


def _document_text(ex: Extraction) -> str | None:
    """The OCR markdown the extraction was made from (None when the file is not there, e.g. an old extraction on another compute)."""
    try:
        return Path(ex.markdown_uri).read_text() if ex.markdown_uri else None
    except OSError:
        return None


def r10_private_hire(f: Facts) -> RuleResult:
    text = _document_text(f.ex)
    if text is None:
        return _skip("R10", R10, "the document text is not available")
    if not PRIVATE_HIRE.search(text):
        return _fail("R10", R10, "soft", "PH_USE_NOT_SHOWN", "the document does not say the vehicle is covered for private-hire use")
    return _pass("R10", R10)


def _name(value: str | None) -> str:
    return re.sub(r"[^A-Z0-9 ]", " ", (value or "").upper()).strip()


def r11_holder(f: Facts) -> RuleResult:
    holder = _name(f.ex.value("policy_holder"))
    known = [n for n in (_name(f.cc.fms_holder), _name(f.cc.driver_name)) if n]
    if not holder or not known:
        return _skip("R11", R11, "no policyholder on the document, or none in FMS")
    if max(fuzz.token_set_ratio(holder, n) for n in known) < HOLDER_MIN_SCORE:
        return _fail("R11", R11, "soft", "HOLDER_MISMATCH", f"the document is in the name of {holder}; FMS holds {f.cc.fms_holder or 'no holder'} "
                                                              f"(driver {f.cc.driver_name or 'unknown'})")
    return _pass("R11", R11, holder)


#: what each check reads: the extraction JSON fields, and what it compares them with (shown by scripts/check_json.py and docs)
READS = {
    "R1": "flags (ENCRYPTED_DOC, UNREADABLE, EXTRACTION_FAILED), doc_type",
    "R2": "fields.vehicle_no  vs  the case's vehicle",
    "R3": "fields.end, end_candidates, doc_type  vs  the run date and min_remaining_days",
    "R4": "fields.end  vs  the expiry FMS holds for the vehicle",
    "R5": "grounded.vehicle_no, grounded.end (and the fields they belong to)",
    "R6": "fields.end, end_candidates",
    "R7": "fields.start  vs  the expiry FMS holds for the vehicle",
    "R8": "fields.policy_no  vs  the policy numbers FMS holds for other vehicles",
    "R9": "flags (SUSPICIOUS_TEXT)",
    "R10": "the OCR markdown text (private-hire wording)",
    "R11": "fields.policy_holder  vs  the FMS policyholder and the driver's name",
}

CHECKS: list[tuple[str, str, Callable[[Facts], RuleResult]]] = [
    ("R1", R1, r1_readable), ("R2", R2, r2_vehicle), ("R3", R3, r3_not_expired), ("R4", R4, r4_extends), ("R5", R5, r5_grounded),
]
#: the optional checks, by id; config.yml `checks.extra` lists the ones that run (after R1-R5)
EXTRA_CHECKS: dict[str, tuple[str, Callable[[Facts], RuleResult]]] = {
    "R6": (R6, r6_one_expiry), "R7": (R7, r7_no_gap), "R8": (R8, r8_policy_unique), "R9": (R9, r9_no_instructions),
    "R10": (R10, r10_private_hire), "R11": (R11, r11_holder),
}


def active_checks(cfg: Config) -> list[tuple[str, str, Callable[[Facts], RuleResult]]]:
    extra = [rid for rid in (cfg.get("checks.extra", []) or []) if rid in EXTRA_CHECKS]
    return CHECKS + [(rid, *EXTRA_CHECKS[rid]) for rid in extra]


def run_checks(ex: Extraction, cc: CaseContext, cfg: Config) -> list[RuleResult]:
    end = parse_any(ex.value("end"))
    candidates = [d for d in (parse_any(c) for c in ex.end_candidates) if d]
    facts = Facts(ex, cc, cfg, end, max(candidates + [end]) if end else None)
    out: list[RuleResult] = []
    for rid, name, check in active_checks(cfg):
        if out and rid != "R1" and not out[0].passed:                    # R1 failed: nothing else can be judged
            out.append(_skip(rid, name, "R1 failed"))
        else:
            out.append(check(facts))
    return out
