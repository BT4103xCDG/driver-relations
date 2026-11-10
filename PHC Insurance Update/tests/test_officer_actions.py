"""INS-9: approval -> FMS update (with the document attached) -> acknowledgement; interim cover; bulk approval; weekly follow-up."""
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

from dr10 import states, tokens
from dr10.actions import followup
from dr10.actions import main as officer
from helpers import coi_pdf, deliver_doc, load_vehicles, make_plate, process_mail, run_day, sent_to

VEH = make_plate(21)
OFFICER = "officer.tan"


def world_with_doc(ctx, veh=VEH, expiry="2026-11-10", name="LIM KIM CHEW", start="2026-11-11", end="2027-11-10", email="lim@example.com", **pdf_kw):
    load_vehicles(ctx, [dict(veh=veh, name=name, expiry=expiry, email=email, holder=name, insurer="HARBOURLIGHT ASSURANCE")])
    run_day(ctx, "2026-10-25")
    cid = tokens.case_id(veh, expiry)
    deliver_doc(ctx, veh, coi_pdf(veh, name, start, end, **pdf_kw), cid, email)
    process_mail(ctx)
    return cid


def test_approving_an_auto_verified_case_updates_fms_attaches_the_document_acknowledges_and_closes(ctx):
    cid = world_with_doc(ctx)
    assert ctx.casebook().get(cid)["status"] == states.AUTO_VERIFIED
    out = officer.approve(ctx, cid, OFFICER)
    assert (out["start"], out["end"], out["interim"]) == ("2026-11-11", "2027-11-10", False)
    policy = ctx.fms.get_policy(VEH)
    assert (policy["INS_EFFECTIVE"], policy["INS_EXPIRY"], policy["insurer"], policy["policy_no"], policy["doc_type"], policy["interim_flag"]) == \
           ("2026-11-11", "2027-11-10", "HARBOURLIGHT ASSURANCE", "HA-PHV-2026-100", "COI", 0)
    log = ctx.fms.update_log()
    assert list(log.action) == ["UPDATE_INSURANCE", "ATTACH_EVIDENCE"] and (log.approval_id == out["approval_id"]).all()
    attachment = ctx.fms.table("attachments").iloc[0]
    assert attachment.filename == f"{VEH}_2027-11-10.pdf" and Path(attachment.path).read_bytes()[:4] == b"%PDF"
    case = ctx.casebook().get(cid)
    assert case["status"] == states.CLOSED and case["attrs"]["fms_update_status"] == "UPDATED" and case["attrs"]["ack_sent_at"]
    acks = [m for m in sent_to(ctx, "lim@example.com") if "Insurance updated" in m.subject]
    assert len(acks) == 1 and "2026-11-11 to 2027-11-10" in acks[0].body and f"[{cid}]" in acks[0].subject
    events = ctx.store.require("ops.case_events")
    approved = events[events.event_type == "APPROVED"].iloc[0]
    assert approved.actor == OFFICER and approved.actor_type == "officer" and approved.approval_id == out["approval_id"]
    metrics = ctx.store.require("ops.run_metrics")
    assert metrics[metrics.step == "officer_review"].officer_seconds.iloc[0] == 45


def test_approving_twice_is_refused_and_never_double_acknowledges(ctx):
    cid = world_with_doc(ctx)
    officer.approve(ctx, cid, OFFICER)
    with pytest.raises(officer.ActionError, match="CLOSED"):
        officer.approve(ctx, cid, OFFICER)
    assert len([m for m in sent_to(ctx, "lim@example.com") if "Insurance updated" in m.subject]) == 1
    assert len(ctx.fms.update_log()) == 2


def test_an_officer_can_correct_extracted_values_and_the_correction_is_kept(ctx):
    cid = world_with_doc(ctx)
    out = officer.approve(ctx, cid, OFFICER, edits={"end": "2027-11-09", "policy_no": "HA-PHV-2026-101"})
    assert out["corrections"] == 2
    policy = ctx.fms.get_policy(VEH)
    assert policy["INS_EXPIRY"] == "2027-11-09" and policy["policy_no"] == "HA-PHV-2026-101"
    corrections = ctx.store.require(officer.CORRECTIONS).set_index("field")
    assert corrections.loc["end", "extracted"] == "2027-11-10" and corrections.loc["end", "corrected"] == "2027-11-09" and (corrections.officer == OFFICER).all()


@pytest.mark.parametrize("edits,message", [({"colour": "red"}, "cannot be edited"), ({"end": None}, "start and an end date")])
def test_bad_edits_are_refused_before_anything_is_written(ctx, edits, message):
    cid = world_with_doc(ctx)
    with pytest.raises(officer.ActionError, match=message):
        officer.approve(ctx, cid, OFFICER, edits=edits)
    assert len(ctx.fms.update_log()) == 0 and ctx.casebook().get(cid)["status"] == states.AUTO_VERIFIED


def test_only_reviewable_cases_can_be_approved(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-11-10")])
    run_day(ctx, "2026-10-25")
    with pytest.raises(officer.ActionError, match="Only AUTO_VERIFIED or NEEDS_REVIEW"):
        officer.approve(ctx, tokens.case_id(VEH, "2026-11-10"), OFFICER)
    with pytest.raises(officer.ActionError, match="unknown case"):
        officer.approve(ctx, "DR10-NOPE-NEW", OFFICER)


def test_fms_cannot_be_written_without_going_through_an_approval(ctx):
    world_with_doc(ctx)
    with pytest.raises(PermissionError):
        ctx.fms.update_insurance(VEH, "2026-11-11", "2027-11-10", "X", "Y", approval_id="APR-forged")
    assert ctx.fms.get_policy(VEH)["INS_EXPIRY"] == "2026-11-10"


def test_update_insurance_is_called_from_one_place_only():
    src = Path(__file__).resolve().parents[1] / "src" / "dr10"
    callers = {str(p.relative_to(src)) for p in src.rglob("*.py") if ".update_insurance(" in p.read_text() and p.relative_to(src).parts[0] != "sim"}
    assert callers == {"actions/main.py"}


# ---- cover notes -----------------------------------------------------------------------------------------------------------------------------------
def test_a_cover_note_extends_fms_by_the_capped_interim_period_and_keeps_the_case_open(ctx):
    cid = world_with_doc(ctx, expiry="2026-10-30", start="2026-10-31", end="2027-10-30", kind="COVER_NOTE", issue="2026-10-20", policy_no="HA-CN-12345")
    case = ctx.casebook().get(cid)
    assert case["status"] == states.AUTO_VERIFIED and case["attrs"]["interim"] is True
    out = officer.approve(ctx, cid, OFFICER)
    assert out["interim"] and out["end"] == "2026-11-19"                                   # issue 20 Oct + 30 days (current expiry + 1 month would be 30 Nov)
    policy = ctx.fms.get_policy(VEH)
    assert policy["INS_EXPIRY"] == "2026-11-19" and policy["interim_flag"] == 1 and policy["doc_type"] == "COVER_LETTER"
    case = ctx.casebook().get(cid)
    assert case["status"] == states.INTERIM_COVER and case["attrs"]["interim_end"] == "2026-11-19"
    mail = [m for m in sent_to(ctx, "lim@example.com") if "Cover note received" in m.subject]
    assert len(mail) == 1 and "2026-11-19" in mail[0].body


def test_the_interim_case_survives_the_next_report_and_closes_when_the_official_certificate_arrives(ctx):
    cid = world_with_doc(ctx, expiry="2026-10-30", start="2026-10-31", end="2027-10-30", kind="COVER_NOTE", issue="2026-10-20", policy_no="HA-CN-12345")
    officer.approve(ctx, cid, OFFICER)
    run_day(ctx, "2026-10-26")                                                            # FMS now reports the interim end date as the expiry
    cases = [c for c in ctx.casebook().all() if c["subject_key"] == VEH]
    assert len(cases) == 1 and cases[0]["status"] == states.INTERIM_COVER and cases[0]["expiry_date"] == "2026-11-19"
    deliver_doc(ctx, VEH, coi_pdf(VEH, "LIM KIM CHEW", "2026-10-31", "2027-10-30", policy_no="HA-PHV-2026-555"), cid, "lim@example.com", ts="2026-11-02T09:00:00", n=2)
    ctx.clock.set_date(date(2026, 11, 2))
    process_mail(ctx)
    assert ctx.casebook().get(cid)["status"] == states.AUTO_VERIFIED
    officer.approve(ctx, cid, OFFICER)
    policy = ctx.fms.get_policy(VEH)
    assert policy["INS_EXPIRY"] == "2027-10-30" and policy["interim_flag"] == 0 and policy["doc_type"] == "COI"
    assert ctx.casebook().get(cid)["status"] == states.CLOSED


# ---- bulk approval --------------------------------------------------------------------------------------------------------------------------------------
def test_one_hundred_auto_verified_documents_can_be_approved_in_one_action(ctx):
    plates = [make_plate(1000 + n) for n in range(100)]
    load_vehicles(ctx, [dict(veh=p, name=f"DRIVER NUMBER {i}", expiry="2026-11-10", email=f"d{i}@example.com", holder=f"DRIVER NUMBER {i}") for i, p in enumerate(plates)])
    run_day(ctx, "2026-10-25")
    for i, p in enumerate(plates):
        deliver_doc(ctx, p, coi_pdf(p, f"DRIVER NUMBER {i}", "2026-11-11", "2027-11-10", policy_no=f"HA-PHV-2026-{i:03d}"), tokens.case_id(p, "2026-11-10"), f"d{i}@example.com")
    process_mail(ctx)
    ids = [c["case_id"] for c in ctx.casebook().all() if c["status"] == states.AUTO_VERIFIED]
    assert len(ids) == 100
    started = time.perf_counter()
    result = officer.bulk_approve(ctx, ids, OFFICER)
    print(f"\nbulk-approved 100 cases in {time.perf_counter() - started:.1f}s")
    assert result == {"approved": 100, "failed": []}
    assert all(ctx.fms.get_policy(p)["INS_EXPIRY"] == "2027-11-10" for p in plates)
    assert len(ctx.fms.update_log()) == 200 and all(c["status"] == states.CLOSED for c in ctx.casebook().all())
    metrics = ctx.store.require("ops.run_metrics")
    assert (metrics[metrics.step == "officer_bulk_approve"].officer_seconds == 4).all()          # 4 s each, not the 45 s of a full review


def test_bulk_approve_refuses_cases_that_need_a_human_look(ctx):
    cid = world_with_doc(ctx, ungrounded=("end",))                                           # a value not found in the text -> NEEDS_REVIEW
    assert ctx.casebook().get(cid)["status"] == states.NEEDS_REVIEW
    result = officer.bulk_approve(ctx, [cid], OFFICER)
    assert result["approved"] == 0 and "only AUTO_VERIFIED" in result["failed"][0][1] and len(ctx.fms.update_log()) == 0


def test_a_cover_note_is_never_bulk_approved(ctx):
    cid = world_with_doc(ctx, expiry="2026-10-30", start="2026-10-31", end="2027-10-30", kind="COVER_NOTE", issue="2026-10-20", policy_no="HA-CN-12345")
    result = officer.bulk_approve(ctx, [cid], OFFICER)
    assert result["approved"] == 0 and "one at a time" in result["failed"][0][1] and len(ctx.fms.update_log()) == 0


# ---- officer rejects / escalates ---------------------------------------------------------------------------------------------------------------------------
def test_an_officer_can_send_a_case_back_with_reasons_the_driver_can_act_on(ctx):
    cid = world_with_doc(ctx, ungrounded=("end",))
    with pytest.raises(officer.ActionError, match="hard reason"):
        officer.request_resubmission(ctx, cid, OFFICER, ["EXPIRING_SOON"])
    officer.request_resubmission(ctx, cid, OFFICER, ["NOT_INSURANCE"], note="that is a payslip")
    assert ctx.casebook().get(cid)["status"] == states.RESUBMISSION_REQUESTED
    assert any("not an insurance certificate" in m.body for m in sent_to(ctx, "lim@example.com"))


def test_an_officer_can_escalate_to_the_call_list(ctx):
    cid = world_with_doc(ctx, ungrounded=("end",))
    officer.escalate(ctx, cid, OFFICER, "driver unreachable by email")
    case = ctx.casebook().get(cid)
    assert case["status"] == states.ESCALATED and case["next_action"] == "CALL"


# ---- weekly follow-up ----------------------------------------------------------------------------------------------------------------------------------------
def rejected_world(ctx, expiry="2026-12-31"):
    load_vehicles(ctx, [dict(veh=VEH, name="LIM KIM CHEW", expiry=expiry, email="lim@example.com", holder="LIM KIM CHEW", insurer="HARBOURLIGHT ASSURANCE")])
    run_day(ctx, "2026-10-25")
    cid = tokens.case_id(VEH, expiry)
    deliver_doc(ctx, VEH, coi_pdf(VEH, "LIM KIM CHEW", "2025-01-01", "2025-12-31"), cid, "lim@example.com")      # an old, expired certificate
    process_mail(ctx)
    assert ctx.casebook().get(cid)["status"] == states.RESUBMISSION_REQUESTED
    return cid


def test_unanswered_rejections_are_chased_weekly_and_only_once_per_day(ctx):
    rejected_world(ctx)
    base = len(sent_to(ctx, "lim@example.com"))
    sends = []
    for day in range(0, 22):
        ctx.clock.set_date(date(2026, 10, 25) + timedelta(days=day))
        counts = followup.run_weekly_followup(ctx)
        followup.run_weekly_followup(ctx)                                                   # a second run on the same day must change nothing
        if counts["followups"]:
            sends.append(str(ctx.run_date))
    assert sends == ["2026-11-01", "2026-11-08", "2026-11-15"]
    follow = [m for m in sent_to(ctx, "lim@example.com")[base:]]
    assert len(follow) == 3 and all("Reminder: insurance document still needed" in m.subject for m in follow)
    assert all("already expired" in m.body for m in follow)


def test_an_unanswered_rejection_close_to_expiry_goes_on_the_call_list_once(ctx):
    cid = rejected_world(ctx, expiry="2026-11-02")
    ctx.clock.set_date(date(2026, 10, 27))                                                  # 6 days left
    counts = followup.run_weekly_followup(ctx)
    followup.run_weekly_followup(ctx)
    assert counts["call_tasks"] == 1
    case = ctx.casebook().get(cid)
    assert case["status"] == states.ESCALATED and case["next_action"] == "CALL"
    assert (ctx.store.require("ops.case_events").event_type == "CALL_TASK_CREATED").sum() == 1


def test_a_lapsing_cover_note_is_chased_then_escalated(ctx):
    cid = world_with_doc(ctx, expiry="2026-10-30", start="2026-10-31", end="2027-10-30", kind="COVER_NOTE", issue="2026-10-20", policy_no="HA-CN-12345")
    officer.approve(ctx, cid, OFFICER)                                                      # valid until 2026-11-19
    ctx.clock.set_date(date(2026, 11, 5))
    assert followup.run_weekly_followup(ctx)["interim_reminders"] == 0                      # 14 days left: too early
    ctx.clock.set_date(date(2026, 11, 12))
    assert followup.run_weekly_followup(ctx)["interim_reminders"] == 1                      # 7 days left: official certificate please
    assert followup.run_weekly_followup(ctx)["interim_reminders"] == 0
    ctx.clock.set_date(date(2026, 11, 17))
    assert followup.run_weekly_followup(ctx)["interim_escalations"] == 1
    assert ctx.casebook().get(cid)["status"] == states.ESCALATED


# ---- the compliance invariant ----------------------------------------------------------------------------------------------------------------------------------------
def test_no_lapsed_vehicle_is_ever_left_without_a_case_in_hand(ctx):
    plates = [make_plate(300 + n) for n in range(6)]
    load_vehicles(ctx, [dict(veh=p, expiry=e) for p, e in zip(plates, ["2026-10-01", "2026-10-20", "2026-12-01", "2026-10-24", "2027-03-01", "2026-09-01"])])
    assert len(followup.compliance_gaps(ctx)) == 4                                           # nothing has run yet: 4 vehicles already lapsed, none handled
    run_day(ctx, "2026-10-25")
    assert followup.compliance_gaps(ctx) == []
