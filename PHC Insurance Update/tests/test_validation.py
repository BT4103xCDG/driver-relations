"""INS-8: the five checks (is the insurance valid and not expired?), routing from hard / soft failures, and the one-call summary.
Hand-built extractions: no OCR, no LLM."""
from datetime import date

import pytest

from cdg_common.config import Config
from dr10 import states
from dr10.casectx import CaseContext
from dr10.ocr_extraction.fields import Extraction
from dr10.paths import CONFIG_FILE
from dr10.validate_insurance.checks import CHECKS, run_checks
from dr10.validate_insurance.responses import driver_reason_text
from dr10.validate_insurance.routing import decide, interim_expiry
from dr10.validate_insurance.summary import count_failures, plain_summary, summarise
from helpers import StubLlm

CFG = Config.load(extra_dirs=[CONFIG_FILE])
CFG.settings["checks"] = {"extra": []}           # these tests are about the five core checks; test_edge_cases covers R6-R11
RUN = date(2026, 10, 25)
CASE = CaseContext("DR10-SMH3292H-20261031", "SMH3292H", "LIM KIM CHEW", date(2026, 10, 31), RUN)
GOOD = dict(vehicle_no="SMH3292H", policy_holder="LIM KIM CHEW", insurer="ETIQA", policy_no="EM-26-123456", start="2026-11-01", end="2027-10-31", issue="2026-10-20")


def mk(doc_type="COI", flags=(), end_candidates=None, ocr=1.0, ungrounded=(), **override) -> Extraction:
    values = {**GOOD, **override}
    ends = list(end_candidates if end_candidates is not None else ([values["end"]] if values["end"] else []))
    grounded = {k: v is not None and k not in ungrounded for k, v in values.items()}
    return Extraction(doc_type=doc_type, fields=values, end_candidates=ends, grounded=grounded, ocr_conf=ocr, engine="pdf_text", flags=list(flags))


def failed(ex, cc=CASE):
    return [(r.rule_id, r.reason) for r in run_checks(ex, cc, CFG) if not r.passed and not r.skipped]


# ---- exactly five checks, in order, each with a name ----------------------------------------------------------------------------------
def test_there_are_five_named_checks_in_a_fixed_order_and_a_clean_document_passes_all():
    results = run_checks(mk(), CASE, CFG)
    assert len(CHECKS) == 5 and [r.rule_id for r in results] == ["R1", "R2", "R3", "R4", "R5"]
    assert [r.name for r in results] == [
        "Document can be read as an insurance certificate or cover note", "Vehicle number matches the case", "Insurance is not expired",
        "Extends the current FMS cover", "Extracted values are really written in the document"]
    assert all(r.status == "PASS" for r in results)
    d = decide(mk(), CASE, CFG)
    assert d.route == states.AUTO_VERIFIED and d.reasons == [] and d.proposal["end"] == "2027-10-31" and d.proposal["interim"] is False


def test_every_failure_carries_a_short_reason_naming_the_values():
    by_id = {r.rule_id: r for r in run_checks(mk(vehicle_no="SMH3293K", start=None, end="2026-10-01"), CASE, CFG)}
    assert by_id["R2"].status == "FAIL" and "SMH3293K" in by_id["R2"].detail and "SMH3292H" in by_id["R2"].detail
    assert by_id["R3"].reason == "EXPIRED" and "2026-10-01" in by_id["R3"].detail


# ---- R1: can it be read --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("flags,doc_type,reason,route", [
    (["ENCRYPTED_DOC"], "OTHER", "ENCRYPTED_DOC", states.RESUBMISSION_REQUESTED), (["UNREADABLE"], "OTHER", "UNREADABLE", states.RESUBMISSION_REQUESTED),
    ([], "OTHER", "NOT_INSURANCE", states.RESUBMISSION_REQUESTED), (["EXTRACTION_FAILED"], "COI", "EXTRACTION_FAILED", states.NEEDS_REVIEW)])
def test_a_document_that_cannot_be_read_stops_the_other_checks(flags, doc_type, reason, route):
    ex = mk(doc_type=doc_type, flags=flags)
    results = run_checks(ex, CASE, CFG)
    assert results[0].reason == reason and all(r.status == "SKIPPED" and "R1 failed" in r.detail for r in results[1:])
    assert decide(ex, CASE, CFG).route == route                       # no LLM answer is a review, never a rejection of an unread document


# ---- R2: vehicle ----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("plate,reason", [("SMH3293K", "VEHICLE_MISMATCH"), (None, "MISSING_VEHICLE")])
def test_the_vehicle_must_be_the_cases_vehicle(plate, reason):
    ex = mk(vehicle_no=plate)
    assert failed(ex) == [("R2", reason)] and decide(ex, CASE, CFG).route == states.RESUBMISSION_REQUESTED


def test_a_different_plate_that_is_not_in_the_document_text_goes_to_an_officer():
    ex = mk(vehicle_no="SMH3293K", ungrounded=("vehicle_no",))           # garbled OCR: the model's guess is not printed anywhere
    assert ("R2", "UNVERIFIED_EXTRACTION") in failed(ex) and decide(ex, CASE, CFG).route == states.NEEDS_REVIEW
    unclear = mk(vehicle_no=None, flags=["PLATE_UNCLEAR"])                  # printed, but not readable as a plate
    assert ("R2", "UNVERIFIED_EXTRACTION") in failed(unclear) and decide(unclear, CASE, CFG).route == states.NEEDS_REVIEW


# ---- R3: not expired ------------------------------------------------------------------------------------------------------------------
def test_expired_or_missing_expiry_is_rejected():
    assert failed(mk(start="2025-02-01", end="2026-02-01")) == [("R3", "EXPIRED"), ("R4", "NOT_A_RENEWAL")]
    missing = mk(end=None)
    assert failed(missing) == [("R3", "MISSING_EXPIRY")] and {r.rule_id: r.status for r in run_checks(missing, CASE, CFG)}["R4"] == "SKIPPED"
    assert decide(missing, CASE, CFG).route == states.RESUBMISSION_REQUESTED


def test_expired_needs_every_date_to_be_past():
    assert ("R3", "EXPIRED") not in failed(mk(start="2025-11-01", end="2026-10-01", end_candidates=["2026-10-01", "2027-10-31"]))      # one date is still valid
    assert ("R3", "EXPIRED") in failed(mk(start="2024-01-01", end="2025-01-01", end_candidates=["2025-01-01", "2025-06-01"]))


@pytest.mark.parametrize("remaining,flagged", [(29, True), (30, False), (31, False)])
def test_minimum_remaining_validity_boundary_is_a_soft_failure(remaining, flagged):
    end = date.fromordinal(RUN.toordinal() + remaining).isoformat()
    cc = CaseContext("C", "SMH3292H", "LIM KIM CHEW", date(2026, 10, 1), RUN)
    ex = mk(end=end, end_candidates=[end])
    assert (failed(ex, cc) == [("R3", "EXPIRING_SOON")]) is flagged
    assert decide(ex, cc, CFG).route == (states.NEEDS_REVIEW if flagged else states.AUTO_VERIFIED)


def test_a_cover_note_is_not_flagged_for_being_short():
    cc = CaseContext("C", "SMH3292H", "LIM KIM CHEW", date(2026, 10, 1), RUN)
    assert failed(mk(doc_type="COVER_LETTER", end="2026-11-10", end_candidates=["2026-11-10"]), cc) == []


# ---- R4: extends ----------------------------------------------------------------------------------------------------------------------
def test_the_document_must_extend_the_cover_fms_already_holds():
    assert ("R4", "NOT_A_RENEWAL") in failed(mk(start="2025-11-01", end="2026-10-31"))
    no_policy = CaseContext("C", "SMH3292H", "LIM KIM CHEW", None, RUN)
    assert failed(mk(), no_policy) == []                                             # nothing on file: nothing to extend
    assert ("R4", "NOT_A_RENEWAL") not in failed(mk(end="2099-01-01", end_candidates=["2099-01-01"]))        # an absurd year is an OCR slip, not 'no renewal'


# ---- R5: really in the document -------------------------------------------------------------------------------------------------------
def test_a_value_the_document_does_not_contain_goes_to_review():
    ex = mk(ungrounded=("end",))
    d = decide(ex, CASE, CFG)
    assert d.route == states.NEEDS_REVIEW and d.reasons == ["UNVERIFIED_EXTRACTION"]
    assert "end" in [r for r in run_checks(ex, CASE, CFG) if r.rule_id == "R5"][0].detail


# ---- routing ------------------------------------------------------------------------------------------------------------------------------
def test_the_route_depends_on_failures_only_never_on_a_score():
    assert decide(mk(), CASE, CFG).route == states.AUTO_VERIFIED
    assert decide(mk(ungrounded=("vehicle_no",)), CASE, CFG).route == states.NEEDS_REVIEW                  # soft
    assert decide(mk(vehicle_no="SMH3293K"), CASE, CFG).route == states.RESUBMISSION_REQUESTED             # hard
    assert not hasattr(decide(mk(), CASE, CFG), "confidence")


def test_reason_precedence_puts_the_most_actionable_first():
    d = decide(mk(vehicle_no="SMH3293K", start="2025-02-01", end="2026-02-01"), CASE, CFG)
    assert d.reasons[:3] == ["VEHICLE_MISMATCH", "EXPIRED", "NOT_A_RENEWAL"] and d.hard_failed == 3 and d.soft_failed == 0


# ---- cover notes: the interim extension -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("current,issue,expected", [
    (date(2026, 10, 7), date(2026, 9, 29), date(2026, 10, 29)),       # the real Etiqa note: issue + 30 days is the tighter cap
    (date(2026, 11, 20), date(2026, 10, 25), date(2026, 11, 24)),     # current expiry + 1 month would be 20 Dec; capped at issue + 30d
    (date(2026, 4, 6), None, date(2026, 11, 24)),                      # long overdue, no issue date: from today, capped at today + 30
    (None, date(2026, 10, 20), date(2026, 11, 19)),
])
def test_cover_note_extension_formula(current, issue, expected):
    assert interim_expiry(current, issue, RUN, CFG) == expected


def test_a_cover_note_proposes_an_interim_extension_not_the_printed_end():
    d = decide(mk(doc_type="COVER_LETTER", issue="2026-10-20"), CASE, CFG)
    assert d.route == states.AUTO_VERIFIED and d.proposal["interim"] is True and d.proposal["end"] == "2026-11-19" and d.proposal["official_end"] == "2027-10-31"


# ---- ONE summary call: counts from the code, the reason from the LLM ---------------------------------------------------------------------------
def test_one_llm_call_summarises_all_failures_and_a_clean_document_costs_nothing():
    llm = StubLlm()
    ok = decide(mk(), CASE, CFG, llm)
    assert ok.summary == "All checks passed." and llm.calls == [] and (ok.hard_failed, ok.soft_failed) == (0, 0)
    bad = decide(mk(vehicle_no="SMH3293K", end="2026-02-01", ungrounded=("end",)), CASE, CFG, llm)
    assert (bad.hard_failed, bad.soft_failed) == (3, 1) and bad.summary.startswith("3 hard and 1 soft checks failed.") and "stub summary" in bad.summary
    assert len(llm.calls) == 1 and all(code in llm.calls[0] for code in ("R2", "R3", "R4", "R5")) and "R1" not in llm.calls[0]


def test_summary_never_changes_the_route_and_falls_back_to_a_plain_list_when_the_llm_is_down():
    d = decide(mk(vehicle_no="SMH3293K"), CASE, CFG, StubLlm(fail=True))
    assert d.route == states.RESUBMISSION_REQUESTED and d.summary.startswith("1 hard and 0 soft checks failed.") and "SMH3293K" in d.summary
    results = run_checks(mk(), CASE, CFG)
    assert summarise(results, "X", None, None) == "All checks passed." and plain_summary(results) == "All checks passed." and count_failures(results) == (0, 0)


def test_driver_reason_text_lists_only_hard_reasons_in_plain_language(ctx):
    text = driver_reason_text(ctx, ["EXPIRED", "VEHICLE_MISMATCH", "EXPIRING_SOON"], "SMH3292H", "2026-10-31")
    assert "does not match your vehicle SMH3292H" in text and "already expired" in text and "EXPIRING" not in text.upper()
    assert text.index("vehicle") < text.index("expired")                      # precedence order
    assert "clear copy" in driver_reason_text(ctx, ["UNVERIFIED_EXTRACTION"], "X", None)     # nothing driver-facing: generic fallback
