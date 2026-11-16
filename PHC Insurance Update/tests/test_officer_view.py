"""What officers see and do: Stage / Flags / Reason, the case lists, the call list and recorded calls, the resend email, the OCR-versus-AI trace,
and that every label the system can produce exists in config.yml."""
import re
from pathlib import Path

import pytest

from dr10 import states, tokens
from dr10.actions import followup
from dr10.app.service import VIEWS, FieldView, ReviewService, filter_cases, trace_fields
from dr10.calls import REASONS
from dr10.validate_insurance.checks import PRECEDENCE
from helpers import coi_pdf, deliver_doc, load_vehicles, make_plate, process_mail, run_day, sent_to

VEH = make_plate(31)
OFFICER = "officer.tan"
SRC = Path(__file__).resolve().parents[1] / "src" / "dr10"


def rejected_case(ctx, expiry="2026-11-04", doc_end="2026-01-01"):
    """A case whose document was sent back (it expired), 10 days before the vehicle's cover ends."""
    load_vehicles(ctx, [dict(veh=VEH, name="LIM KIM CHEW", expiry=expiry, email="lim@example.com", holder="LIM KIM CHEW")])
    run_day(ctx, "2026-10-25")
    cid = tokens.case_id(VEH, expiry)
    deliver_doc(ctx, VEH, coi_pdf(VEH, "LIM KIM CHEW", "2025-01-02", doc_end), cid, "lim@example.com")
    process_mail(ctx)
    return cid


def test_a_case_sent_back_and_put_on_the_call_list_shows_one_status_and_one_next_action(ctx):
    cid = rejected_case(ctx)
    svc = ReviewService(ctx, OFFICER)
    now = svc.statuses()[cid]
    assert (now.list, now.status) == ("In progress", "Asked to resend") and now.next_action.startswith("Wait for new document")
    assert now.insurance == "Expires 4 Nov (10 days)"

    run_day(ctx, "2026-10-29")                                            # 6 days left, still no valid document
    followup.run_weekly_followup(ctx)
    now = svc.statuses()[cid]
    assert ctx.casebook().get(cid)["status"] == states.ESCALATED and now.on_call_list
    assert (now.list, now.status, now.next_action) == ("In progress", "Asked to resend", "Call driver: 6 days left, no valid document")
    row = filter_cases(svc.cases(), "In progress", VEH).iloc[0]
    assert (row["Status"], row["Next action"]) == ("Asked to resend", "Call driver: 6 days left, no valid document")


def test_every_case_is_on_exactly_one_list_and_only_expired_ones_can_be_removed_from_fms(ctx):
    load_vehicles(ctx, [dict(veh=make_plate(41), name="TAN AH KOW", expiry="2026-10-20", email="tan@example.com"),
                        dict(veh=make_plate(42), name="LEE AH HUAT", expiry="2026-11-10", email="lee@example.com"),
                        dict(veh=make_plate(43), name="ONG BEE LIAN", expiry="2026-12-20", email="ong@example.com")])
    run_day(ctx, "2026-10-25")
    from dr10.ingestion.deassociation import mark_day0
    mark_day0(ctx)
    svc = ReviewService(ctx, OFFICER)
    everything = svc.cases()
    lists = dict(zip(everything["Vehicle"], everything["List"]))
    assert (lists[make_plate(41)], lists[make_plate(42)], lists[make_plate(43)]) == ("Expired", "In progress", "In progress")
    assert everything["Case"].is_unique and set(everything["List"]) <= {"In progress", "Expired", "Closed", "Replaced"}
    later = svc.statuses()[tokens.case_id(make_plate(43), "2026-12-20")]
    assert (later.status, later.next_action) == ("Not due yet", "None: first reminder on 20 Nov")
    removable = {ctx.casebook().get(cid)["subject_key"] for cid, now in svc.statuses().items() if now.removable}
    assert removable == {make_plate(41)}
    expired_case = tokens.case_id(make_plate(41), "2026-10-20")
    now = svc.statuses()[expired_case]
    assert (now.insurance, now.status, now.next_action) == ("Expired 20 Oct (5 days ago)", "Not renewed", "Remove from FMS")
    assert svc.done_today() == set()
    svc.bulk_deassociate([expired_case])                                              # removed from FMS: off Expired, onto Closed
    now = svc.statuses()[expired_case]
    assert (now.list, now.status, now.removable) == ("Closed", "Removed from FMS", False)
    later_case = tokens.case_id(make_plate(43), "2026-12-20")
    svc.mark_done(later_case)                                                         # done today: the officer's own tick, until tomorrow
    assert svc.done_today() == {expired_case, later_case}
    run_day(ctx, "2026-10-26")
    assert ReviewService(ctx, OFFICER).done_today() == set()


def test_recording_a_call_takes_the_case_off_the_list_and_it_comes_back_later_if_still_urgent(ctx):
    cid = rejected_case(ctx)
    run_day(ctx, "2026-10-29")
    followup.run_weekly_followup(ctx)
    svc = ReviewService(ctx, OFFICER)

    kept = svc.record_call(cid, "NO_ANSWER", "voicemail")
    assert not kept["off_call_list"] and ctx.casebook().get(cid)["status"] == states.ESCALATED
    done = svc.record_call(cid, "REACHED", "will send tonight")
    case = ctx.casebook().get(cid)
    assert done["off_call_list"] and case["status"] == states.RESUBMISSION_REQUESTED and case["attrs"]["last_call_done"] == "2026-10-29"
    history = svc.history(cid)
    assert "Call recorded" in set(history["What happened"]) and "Taken off call list" in set(history["What happened"])

    followup.run_weekly_followup(ctx)                                     # the same day: a call was just made, not again yet
    assert ctx.casebook().get(cid)["status"] == states.RESUBMISSION_REQUESTED
    run_day(ctx, "2026-11-01")
    followup.run_weekly_followup(ctx)                                     # two days later, still urgent: back on the list
    assert ctx.casebook().get(cid)["status"] == states.ESCALATED


def test_the_case_lists_cover_every_case_and_find_it_by_vehicle_driver_or_case_id(ctx):
    cid = rejected_case(ctx)
    svc = ReviewService(ctx, OFFICER)
    everything = svc.cases()
    assert set(everything["List"]) <= set(VIEWS) | {"Replaced"} and len(everything) == len(ctx.casebook().all())
    for text in (VEH, "kim chew", cid.lower()):
        assert filter_cases(everything, "All", text)["Case"].tolist() == [cid]
    history = svc.history(cid)
    assert list(history.columns) == ["When", "Who", "What happened", "Status change", "Details"]
    assert history["What happened"].iloc[-1] == "Case opened from the FMS list"                   # newest first: the opening is last


def test_the_officer_edits_the_resend_email_before_it_goes_out(ctx):
    load_vehicles(ctx, [dict(veh=VEH, name="LIM KIM CHEW", expiry="2026-11-10", email="lim@example.com", holder="LIM KIM CHEW")])
    run_day(ctx, "2026-10-25")
    cid = tokens.case_id(VEH, "2026-11-10")
    deliver_doc(ctx, VEH, coi_pdf(VEH, "LIM KIM CHEW", "2026-11-11", "2027-11-10"), cid, "lim@example.com")
    process_mail(ctx)
    svc = ReviewService(ctx, OFFICER)
    draft = svc.resubmission_draft(cid, ["NO_PH_COVER"])
    assert draft["to"] == "lim@example.com" and f"[{cid}]" in draft["subject"] and "private-hire" in draft["body"]
    svc.request_resubmission(cid, ["NO_PH_COVER"], message={**draft, "body": draft["body"] + "\nPlease call us if unsure."})
    mail = [m for m in sent_to(ctx, "lim@example.com") if m.subject == draft["subject"]]
    assert len(mail) == 1 and mail[0].body.rstrip().endswith("Please call us if unsure.")
    assert ctx.casebook().get(cid)["status"] == states.RESUBMISSION_REQUESTED


def test_the_trace_shows_the_ocr_text_closest_to_a_misread_plate():
    markdown = "| 1. Registration Number | :SF825520 |\n| 3. Effective | : 18 Oct 2025 |\n| 4. Expiry | : 17 Apr 2027 |"
    fields = [FieldView("vehicle_no", "Vehicle", "SFB2552D", False), FieldView("end", "Expiry", "2027-04-17", True),
              FieldView("start", "Effective", "2025-10-19", False), FieldView("policy_no", "Policy no.", None, None)]
    trace = trace_fields(fields, markdown).set_index("Field")
    assert trace.loc["Vehicle", "In OCR text"] == "No" and "SF825520" in trace.loc["Vehicle", "Closest OCR text"]
    assert trace.loc["Expiry", "Closest OCR text"] == "17 Apr 2027"
    assert "18 Oct 2025" in trace.loc["Effective", "Closest OCR text"] and trace.loc["Policy no.", "In OCR text"] == "Not found by the AI"


def test_every_code_the_system_can_produce_has_an_officer_label(ctx):
    words = ctx.config.get("wording")
    reasons = ctx.config.reasons()
    assert all(entry.get("label") for entry in reasons.values())
    assert set(PRECEDENCE) <= set(reasons)                                # every check failure has a label
    assert set(REASONS) <= set(words["call_reasons"])
    assert {s for s in vars(states).values() if isinstance(s, str) and s.isupper() and s != states.ESCALATED} <= set(words["stages"])
    produced = set()
    for path in SRC.rglob("*.py"):
        text = path.read_text()
        produced |= set(re.findall(r'record_event\([^,]+,\s*"([A-Z_]+)"', text)) | set(re.findall(r'event_type="([A-Z_]+)"', text))
    produced |= {"CASE_OPENED", "STATUS_CHANGE", "APPROVED", "ACK_SENT", "INTERIM_SENT", "CALL_DONE"}
    assert produced <= set(words["events"]), produced - set(words["events"])
    outcomes = words["call_outcomes"]
    assert any(o["done"] for o in outcomes.values()) and any(not o["done"] for o in outcomes.values())


@pytest.mark.parametrize("issued, run, expired", [("2026-09-29", "2026-10-25", False), ("2026-09-20", "2026-10-25", True)])
def test_a_cover_note_is_expired_30_days_after_it_was_issued(issued, run, expired):
    from datetime import date

    from cdg_common.config import Config
    from dr10.casectx import CaseContext
    from dr10.ocr_extraction.fields import Extraction
    from dr10.paths import CONFIG_FILE
    from dr10.validate_insurance.checks import run_checks
    cfg = Config.load(extra_dirs=[CONFIG_FILE])
    cfg.settings["checks"] = {"extra": []}
    values = dict(vehicle_no="SMH3292H", policy_holder="LIM KIM CHEW", insurer="ETIQA", policy_no="CN064783", start="2026-10-08", end="2027-10-07", issue=issued)
    ex = Extraction(doc_type="COVER_LETTER", fields=values, end_candidates=["2027-10-07"], grounded={k: True for k in values}, ocr_conf=1.0)
    cc = CaseContext("DR10-SMH3292H-20261007", "SMH3292H", "LIM KIM CHEW", date(2026, 10, 7), date.fromisoformat(run))
    r3 = next(r for r in run_checks(ex, cc, cfg) if r.rule_id == "R3")
    assert (not r3.passed and r3.reason == "EXPIRED") is expired


def test_unmatched_mail_is_filed_as_a_note_opens_a_case_for_an_unknown_vehicle_or_is_dismissed(ctx):
    from cdg_common.adapters import EmailMessage
    far, near = make_plate(51), make_plate(52)
    load_vehicles(ctx, [dict(veh=far, name="FAR AWAY", expiry="2027-04-01", email="far@example.com"),
                        dict(veh=near, name="NEAR BY", expiry="2026-11-10", email="near@example.com")])
    run_day(ctx, "2026-10-25")                                                     # the far vehicle is not on the expiry list: no case
    deliver_doc(ctx, far, coi_pdf(far, "FAR AWAY", "2027-04-02", "2028-04-01"), email="someone@example.com")
    for sender in ("asker@example.com", "spam@example.com"):
        ctx.mailbox.deliver(EmailMessage("", sender, [], "Question", "When is my insurance due?", "2026-10-25T10:00:00"))
    process_mail(ctx)
    svc = ReviewService(ctx, OFFICER)
    un = svc.unmatched().set_index("from_addr")
    assert un.loc["someone@example.com", "vehicle_read"] == far and un.loc["someone@example.com", "suggested_case"] is None

    near_case = tokens.case_id(near, "2026-11-10")                                 # an email with no attachment: a note, status unchanged
    before = ctx.casebook().get(near_case)["status"]
    assert svc.link_unmatched(un.loc["asker@example.com", "doc_key"], near_case) == {"routed": 0, "note": 1}
    assert ctx.casebook().get(near_case)["status"] == before
    assert "Driver's email filed (no attachment)" in set(svc.history(near_case)["What happened"])

    out = svc.open_case_for_unmatched(un.loc["someone@example.com", "doc_key"])    # a renewal for a vehicle with no case: open it, then check
    assert ctx.casebook().get(out["case_id"])["subject_key"] == far and out["routed"] == 1

    svc.dismiss_unmatched(un.loc["spam@example.com", "doc_key"], "Spam or advertising")
    assert svc.unmatched().empty


def test_an_officer_leaves_remarks_on_a_case_and_they_show_in_its_history(ctx):
    cid = rejected_case(ctx)
    svc = ReviewService(ctx, OFFICER)
    svc.add_remark(cid, "Driver says the broker will email the new certificate on Friday.")
    svc.add_remark(cid, "Broker called: certificate delayed to Monday.")
    assert [r["text"] for r in svc.remarks(cid)] == ["Broker called: certificate delayed to Monday.",
                                                     "Driver says the broker will email the new certificate on Friday."]
    assert svc.history(cid).iloc[0][["Who", "What happened", "Details"]].tolist() == [OFFICER, "Remark", "Broker called: certificate delayed to Monday."]
    assert cid in svc.done_today()
    import pytest
    from dr10.actions.main import ActionError
    with pytest.raises(ActionError):
        svc.add_remark(cid, "   ")

