"""INS-8 end to end on the nine test documents: emails -> OCR -> LLM -> the five checks -> routes -> driver emails."""
import pytest

from dr10 import states, tokens
from dr10.validate_insurance.checks import active_checks
from dr10.validate_insurance.main import CHECKS as CHECK_TABLE, ROUTES, route_pending

#: what the five checks must conclude for each test document (route, main reason), with the run date 2026-10-25
EXPECTED = {
    "document_001.pdf": (states.RESUBMISSION_REQUESTED, "EXPIRED"),              # expired 2026-02-01
    "document_002.pdf": (states.RESUBMISSION_REQUESTED, "VEHICLE_MISMATCH"),     # printed for another vehicle
    "document_003.pdf": (states.RESUBMISSION_REQUESTED, "MISSING_EXPIRY"),
    "document_004.pdf": (states.NEEDS_REVIEW, "CONFLICTING_EXPIRY"),             # two printed expiry dates (R6): a person checks
    "document_005.pdf": (states.RESUBMISSION_REQUESTED, "EXPIRED"),              # ended 2026-10-15
    "document_006.pdf": (states.NEEDS_REVIEW, "COVERAGE_GAP"),                   # starts 3 days after the old cover ended (R7)
    "Etiqa_Cover_Letter.png": (states.NEEDS_REVIEW, "CONFLICTING_EXPIRY"),       # a cover note: period end and 30-day validity (R6), no private-hire wording (R10)
    "Income.png": (states.NEEDS_REVIEW, "UNVERIFIED_EXTRACTION"),                # the OCR garbles the plate, so a person confirms it
    "Small_Blurry.png": (states.RESUBMISSION_REQUESTED, "UNREADABLE"),
}


@pytest.fixture(scope="module")
def routed(mail_world):
    ctx, *_ = mail_world
    counts = route_pending(ctx)
    docs = ctx.store.require("dr10.inbound_docs").set_index("doc_key")
    routes = ctx.store.require(ROUTES).assign(file=lambda d: d.doc_key.map(docs.filename))
    return ctx, counts, routes.set_index("file")


def test_every_document_gets_exactly_one_route_and_the_expected_one(routed):
    ctx, counts, routes = routed
    assert counts["routed"] == 9 and routes.index.is_unique and set(routes.route) <= {states.AUTO_VERIFIED, states.NEEDS_REVIEW, states.RESUBMISSION_REQUESTED}
    for file, (route, reason) in EXPECTED.items():
        assert routes.loc[file, "route"] == route and (reason is None or routes.loc[file, "primary_reason"] == reason), (file, routes.loc[file, ["route", "reasons"]].to_dict())


def test_every_active_check_is_recorded_in_order_for_every_document(routed):
    ctx, _, routes = routed
    checks = ctx.store.require(CHECK_TABLE)
    assert checks.groupby("doc_key").size().eq(11).all() and checks.doc_key.nunique() == 9
    assert checks.groupby("doc_key").rule_id.apply(list).map(lambda ids: ids == [r for r, _, _ in active_checks(ctx.config)]).all()
    assert checks.name.notna().all() and set(checks.status) <= {"PASS", "FAIL", "SKIPPED"}
    failed = checks[checks.status == "FAIL"]
    assert failed.reason.notna().all() and failed.detail.str.len().gt(0).all()


def test_the_unsafe_documents_are_never_auto_verified(routed):
    _, _, routes = routed
    for file in ("document_001.pdf", "document_002.pdf", "document_003.pdf", "document_005.pdf", "Small_Blurry.png"):
        assert routes.loc[file, "route"] != states.AUTO_VERIFIED


def test_every_failed_document_has_one_summary_with_the_hard_and_soft_counts(routed):
    ctx, _, routes = routed
    failed = routes[routes.route != states.AUTO_VERIFIED]
    assert len(failed) == 9 and failed.summary.str.contains("stub summary").all() and failed.summary.str.contains(r"^\d+ hard and \d+ soft checks failed\.").all()
    assert (failed.hard_failed + failed.soft_failed >= 1).all() and (routes[routes.route == states.AUTO_VERIFIED].summary == "All checks passed.").all()
    assert not {"confidence", "field_confidence"} & set(routes.columns)
    book = ctx.casebook()
    doc3 = routes.loc["document_003.pdf"]
    assert book.get(doc3.case_id)["attrs"]["summary"] == doc3.summary and book.get(doc3.case_id)["attrs"]["hard_failed"] == doc3.hard_failed


def test_case_status_follows_the_route_and_a_cover_note_carries_the_interim_proposal(routed):
    ctx, _, routes = routed
    book = ctx.casebook()
    for file, (route, _) in EXPECTED.items():
        if file != "document_005.pdf" and file != "document_006.pdf":                      # (those two share one vehicle: the later document decides)
            assert book.get(routes.loc[file, "case_id"])["status"] == route, file
    cover = book.get(routes.loc["Etiqa_Cover_Letter.png", "case_id"])["attrs"]
    assert cover["interim"] is True and cover["proposed_end"] == "2026-10-29"              # the real Etiqa note: capped at issue date (2026-09-29) + 30 days


def test_rejected_drivers_get_one_clear_email_and_others_get_none(routed):
    ctx, _, routes = routed
    rejected = routes[routes.route == states.RESUBMISSION_REQUESTED]
    events = ctx.store.require("ops.case_events")
    sent = events[events.event_type == "RESUBMISSION_SENT"]
    assert len(sent) == len(rejected) and sent.idem_key.is_unique
    out = [m for m in ctx.mailbox.outbox() if "Please resubmit" in m.subject]
    assert len(out) == len(rejected) and all(tokens.parse_token(m.subject) and "reply to this email" in m.body.lower() for m in out)
    assert not sent.case_id.isin(set(routes[routes.route != states.RESUBMISSION_REQUESTED].case_id) - set(rejected.case_id)).any()


def test_routing_is_idempotent_and_metrics_are_recorded(routed):
    ctx, *_ = routed
    n_out, n_events = len(ctx.mailbox.outbox()), len(ctx.store.require("ops.case_events"))
    assert route_pending(ctx)["routed"] == 0 and len(ctx.mailbox.outbox()) == n_out and len(ctx.store.require("ops.case_events")) == n_events
    assert {"extract", "validate_route"} <= set(ctx.store.require("ops.run_metrics").step)
