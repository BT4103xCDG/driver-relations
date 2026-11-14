"""An approval spans the case book, FMS and the mailbox: when it stops part-way it is finished later, never repeated."""
import pytest

from cdg_common.cases import ConcurrentCaseUpdate
from dr10 import states
from dr10.actions import main as officer
from dr10.app.service import ReviewService
from helpers import sent_to
from test_officer_actions import OFFICER, VEH, world_with_doc


def acks(ctx):
    return [m for m in sent_to(ctx, "lim@example.com") if "Insurance updated" in m.subject]


def approvals(ctx, cid):
    events = ctx.store.require("ops.case_events")
    return events[(events.case_id == cid) & (events.event_type == "APPROVED")]


def fail_once(monkeypatch, target, name):
    real = getattr(target, name)
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("connection reset")
        return real(*args, **kwargs)
    monkeypatch.setattr(target, name, flaky)


def test_an_approval_that_stopped_before_fms_was_written_is_finished_by_the_daily_run(ctx, monkeypatch):
    cid = world_with_doc(ctx)
    fail_once(monkeypatch, ctx.fms, "update_insurance")
    with pytest.raises(OSError):
        officer.approve(ctx, cid, OFFICER)
    case = ctx.casebook().get(cid)
    assert case["status"] == states.AUTO_VERIFIED and case["attrs"]["pending_approval"]["officer"] == OFFICER
    assert ctx.fms.get_policy(VEH)["INS_EXPIRY"] == "2026-11-10"                    # FMS untouched so far
    assert officer.reconcile(ctx) == {"finished": 1, "failed": 0}
    case = ctx.casebook().get(cid)
    assert case["status"] == states.CLOSED and not case["attrs"]["pending_approval"]
    assert ctx.fms.get_policy(VEH)["INS_EXPIRY"] == "2027-11-10" and len(approvals(ctx, cid)) == 1 and len(acks(ctx)) == 1
    assert set(ctx.fms.update_log().approval_id) == {approvals(ctx, cid).approval_id.iloc[0]}


def test_an_approval_that_stopped_after_fms_was_written_is_not_written_or_approved_again(ctx, monkeypatch):
    cid = world_with_doc(ctx)
    fail_once(monkeypatch, officer, "_notify")
    with pytest.raises(OSError):
        officer.approve(ctx, cid, OFFICER)
    assert ctx.casebook().get(cid)["status"] == states.FMS_UPDATED and ctx.fms.get_policy(VEH)["INS_EXPIRY"] == "2027-11-10"
    writes = len(ctx.fms.update_log())
    officer.reconcile(ctx)
    assert ctx.casebook().get(cid)["status"] == states.CLOSED and len(acks(ctx)) == 1
    assert len(ctx.fms.update_log()) == writes and len(approvals(ctx, cid)) == 1
    assert officer.reconcile(ctx) == {"finished": 0, "failed": 0}                  # nothing left to finish


def test_approving_again_after_a_failure_reuses_the_same_approval(ctx, monkeypatch):
    cid = world_with_doc(ctx)
    fail_once(monkeypatch, ctx.fms, "update_insurance")
    with pytest.raises(OSError):
        officer.approve(ctx, cid, OFFICER)
    first = ctx.casebook().get(cid)["attrs"]["pending_approval"]["approval_id"]
    out = officer.approve(ctx, cid, OFFICER)
    assert out["approval_id"] == first and len(approvals(ctx, cid)) == 1 and len(acks(ctx)) == 1


def test_changing_the_values_after_a_failure_is_a_new_approval(ctx, monkeypatch):
    cid = world_with_doc(ctx)
    fail_once(monkeypatch, ctx.fms, "update_insurance")
    with pytest.raises(OSError):
        officer.approve(ctx, cid, OFFICER)
    out = officer.approve(ctx, cid, OFFICER, edits={"end": "2027-11-09"})
    assert len(approvals(ctx, cid)) == 2 and ctx.fms.get_policy(VEH)["INS_EXPIRY"] == "2027-11-09" and out["approval_id"] != approvals(ctx, cid).approval_id.iloc[0]


def test_the_daily_run_starts_by_finishing_stopped_approvals(ctx, monkeypatch):
    from datetime import date

    from dr10.pipeline import run_daily
    cid = world_with_doc(ctx)
    fail_once(monkeypatch, ctx.fms, "update_insurance")
    with pytest.raises(OSError):
        officer.approve(ctx, cid, OFFICER)
    ctx.clock.set_date(date(2026, 10, 26))
    out = run_daily(ctx)
    assert out["0_reconcile"]["finished"] == 1 and ctx.casebook().get(cid)["status"] == states.CLOSED


def test_a_clash_with_another_officer_is_shown_as_a_plain_message_and_does_not_stop_a_bulk_approval(ctx, monkeypatch):
    cid = world_with_doc(ctx)
    svc = ReviewService(ctx, OFFICER)

    def clash(*args, **kwargs):
        raise ConcurrentCaseUpdate([cid])
    monkeypatch.setattr(officer, "approve", clash)
    with pytest.raises(officer.ActionError, match="Someone else changed .* Reload the page"):
        svc.approve(cid)
    out = svc.bulk_approve([cid])
    assert out["approved"] == 0 and out["failed"][0][0] == cid


def test_the_banner_names_waiting_documents_and_unfinished_approvals(ctx, monkeypatch):
    cid = world_with_doc(ctx)
    svc = ReviewService(ctx, OFFICER)
    assert svc.health() == []
    fail_once(monkeypatch, ctx.fms, "update_insurance")
    with pytest.raises(OSError):
        officer.approve(ctx, cid, OFFICER)
    assert any("stopped part-way" in note and cid in note for note in svc.health())
