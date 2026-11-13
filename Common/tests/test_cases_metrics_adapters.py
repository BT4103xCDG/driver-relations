import pandas as pd
import pytest

from cdg_common.adapters import get_client, register, registered
from cdg_common.cases import CaseBook, ConcurrentCaseUpdate, IllegalTransition, StateMachine, approval_checker
from cdg_common.metrics import MetricsLogger, minutes_per_case

MACHINE = StateMachine(
    initial="NEW",
    transitions={"NEW": {"REMINDED", "REVIEW"}, "REMINDED": {"REVIEW"}, "REVIEW": {"CLOSED"}},
    terminal={"CLOSED"},
)


def book(store, clock):
    return CaseBook(store, "test", MACHINE, clock)


def test_open_is_idempotent(store, clock):
    b = book(store, clock)
    assert b.open_case("C1", "VEH1", expiry_date="2026-11-01") is True
    assert b.open_case("C1", "VEH1", expiry_date="2026-11-02") is False
    b.flush()
    b2 = book(store, clock)
    assert b2.open_case("C1", "VEH1") is False
    b2.flush()
    assert len(store.require("ops.cases")) == 1
    assert len(store.require("ops.case_events")) == 1          # one CASE_OPENED, never duplicated
    assert b2.get("C1")["expiry_date"] == "2026-11-02"


def test_two_books_changing_different_cases_both_keep_their_change(store, clock):
    seed = book(store, clock)
    seed.open_case("C1", "V1")
    seed.open_case("C2", "V2")
    seed.flush()
    job, officer = book(store, clock), book(store, clock)                     # e.g. the daily run and an officer's app session
    job.transition("C1", "REMINDED")
    officer.transition("C2", "REVIEW")
    job.flush()
    officer.flush()                                                           # used to write back its stale copy of C1
    after = book(store, clock)
    assert (after.get("C1")["status"], after.get("C2")["status"]) == ("REMINDED", "REVIEW")


def test_a_change_to_a_case_someone_else_changed_is_refused_and_nothing_is_written(store, clock):
    seed = book(store, clock)
    seed.open_case("C1", "V1")
    seed.flush()
    first, second = book(store, clock), book(store, clock)
    first.transition("C1", "REVIEW")
    first.flush()
    second.transition("C1", "REMINDED")
    events = len(store.require("ops.case_events"))
    with pytest.raises(ConcurrentCaseUpdate, match="C1"):
        second.flush()
    assert book(store, clock).get("C1")["status"] == "REVIEW" and len(store.require("ops.case_events")) == events
    retry = book(store, clock)                                                # reload and try again: allowed from the new state
    retry.transition("C1", "CLOSED")
    retry.flush()
    assert book(store, clock).get("C1")["status"] == "CLOSED"


def test_another_workflows_cases_written_meanwhile_survive_and_event_ids_stay_unique(store, clock):
    mine = book(store, clock)
    other = CaseBook(store, "other", MACHINE, clock)                          # DR-13 shares the same tables
    other.open_case("X1", "D1")
    other.flush()
    mine.open_case("C1", "V1")
    mine.flush()
    cases, events = store.require("ops.cases"), store.require("ops.case_events")
    assert set(cases["case_id"]) == {"X1", "C1"} and events["event_id"].is_unique


def test_a_book_that_changed_nothing_writes_nothing(store, clock):
    seed = book(store, clock)
    seed.open_case("C1", "V1")
    seed.flush()
    reader, writer = book(store, clock), book(store, clock)
    writer.transition("C1", "REVIEW")
    writer.flush()
    reader.flush()                                                            # a read-only book must not undo the change
    assert book(store, clock).get("C1")["status"] == "REVIEW"


def test_illegal_transitions_raise(store, clock):
    b = book(store, clock)
    b.open_case("C1", "V")
    b.transition("C1", "REVIEW")
    b.transition("C1", "CLOSED")
    with pytest.raises(IllegalTransition):
        b.transition("C1", "NEW")
    with pytest.raises(IllegalTransition):
        b.transition("C1", "REMINDED")        # terminal state


def test_idempotency_key_prevents_duplicate_events(store, clock):
    b = book(store, clock)
    b.open_case("C1", "V")
    assert b.record_event("C1", "REMINDER_SENT", idem_key="rem:C1:2026-10-25") is True
    assert b.record_event("C1", "REMINDER_SENT", idem_key="rem:C1:2026-10-25") is False
    b.flush()
    assert book(store, clock).record_event("C1", "REMINDER_SENT", idem_key="rem:C1:2026-10-25") is False


def test_history_can_be_rebuilt_and_exceptions_json_roundtrip(store, clock):
    b = book(store, clock)
    b.open_case("C1", "V")
    clock.advance(days=1)
    b.transition("C1", "REMINDED", reason="1 month", exception_codes=["B", "A", "A"], custom="x")
    b.flush()
    case = book(store, clock).get("C1")
    assert case["status"] == "REMINDED" and case["exception_codes"] == ["A", "B"] and case["attrs"] == {"custom": "x"}
    events = store.require("ops.case_events")
    assert events["event_type"].tolist() == ["CASE_OPENED", "STATUS_CHANGE"]
    assert events["to_status"].tolist() == ["NEW", "REMINDED"] and events["ts"].is_monotonic_increasing


def test_approvals_gate(store, clock):
    b = book(store, clock)
    b.open_case("C1", "V")
    assert not b.is_approved("APR-nope")
    approval_id = b.approve("C1", "officer.tan", reason="looks good")
    assert b.is_approved(approval_id)
    b.flush()
    check = approval_checker(store, "test")
    assert check(approval_id) and not check("APR-nope") and not check(None)


def test_workflows_do_not_clobber_each_other(store, clock):
    a = CaseBook(store, "wf_a", MACHINE, clock)
    a.open_case("A1", "x")
    a.flush()
    b = CaseBook(store, "wf_b", MACHINE, clock)
    b.open_case("B1", "y")
    b.flush()
    assert sorted(store.require("ops.cases")["case_id"]) == ["A1", "B1"]


def test_metrics_minutes_per_case(store, clock):
    m = MetricsLogger(store, clock)
    m.record("C1", "test", "extract", seconds=30, officer_seconds=30)
    m.record("C1", "test", "validate", seconds=0)
    m.record("C2", "test", "extract", seconds=60)
    with m.step("C3", "test", "ocr", officer_seconds=0):
        pass
    m.flush()
    out = minutes_per_case(store, "test")
    assert out["cases"].iloc[0] == 3 and out["median_minutes_per_case"].iloc[0] == pytest.approx(1.0)


def test_adapter_registry():
    register("demo", "sim", lambda **kw: ("demo-client", kw))
    assert get_client("demo", mode="sim", x=1) == ("demo-client", {"x": 1})
    assert ("demo", "sim") in registered()
    with pytest.raises(KeyError, match="no 'real' client"):
        get_client("demo", mode="real")
