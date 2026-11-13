"""Day 0: once the insurance has expired the vehicle is due to be de-associated from its driver in FMS. Nothing is removed automatically: an
officer de-associates, one case or many at once (like bulk approve). A valid cover note on file keeps the vehicle until the cover note lapses
too; a driver logged into the Driver App blocks the removal (call list); DR-10 keeps knowing the driver, and an approved renewal re-associates."""
from datetime import date, timedelta

from dr10 import states, tokens
from dr10.actions import main as officer
from dr10.app.service import ReviewService
from dr10.ingestion.deassociation import mark_day0
from helpers import coi_pdf, deliver_doc, load_vehicles, make_plate, process_mail, run_day, sent_to

VEH, OTHER = make_plate(61), make_plate(62)
EXPIRY = "2026-10-26"
OFFICER = "officer.tan"


def day(ctx, date):
    run_day(ctx, date)
    return mark_day0(ctx)


def cid(veh=VEH):
    return tokens.case_id(veh, EXPIRY)


def test_an_expired_vehicle_is_only_marked_due_nothing_is_removed_automatically(ctx):
    load_vehicles(ctx, [dict(veh=VEH, name="ANN TAN", expiry=EXPIRY, email="ann@example.com")])
    assert day(ctx, "2026-10-25")["due"] == 0
    assert day(ctx, EXPIRY)["due"] == 1 and day(ctx, "2026-10-27")["due"] == 0          # marked once
    assert ctx.casebook().get(cid())["attrs"]["fms_assignment"] == "DUE"
    assert ctx.fms.get_assignment(VEH)["status"] == "ASSOCIATED" and len(ctx.fms.assignment_log()) == 0
    assert ReviewService(ctx, OFFICER).queue().set_index("VEH_REGN").loc[VEH, "FMS"] == "due for removal"


def test_an_officer_bulk_de_associates_with_an_approval_in_the_audit_trail(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry=EXPIRY), dict(veh=OTHER, expiry=EXPIRY)])
    day(ctx, EXPIRY)
    out = ReviewService(ctx, OFFICER).bulk_deassociate([cid(VEH), cid(OTHER)])
    assert out == {"deassociated": 2, "logged_in": 0, "failed": []}
    assert {ctx.fms.get_assignment(v)["status"] for v in (VEH, OTHER)} == {"DEASSOCIATED"}
    log = ctx.fms.assignment_log()
    assert list(log.action) == ["DEASSOCIATE", "DEASSOCIATE"] and log.approval_id.str.startswith("APR-").all()
    assert len(ctx.fms.update_log()) == 0                                       # the insurance write log is untouched
    events = ctx.casebook().events_frame()
    assert (events[events.event_type == "APPROVED"].actor == OFFICER).sum() == 2


def test_only_vehicles_due_for_removal_can_be_de_associated(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-12-31")])
    day(ctx, EXPIRY)
    out = officer.deassociate(ctx, [tokens.case_id(VEH, "2026-12-31")], OFFICER)
    assert out["deassociated"] == 0 and len(out["failed"]) == 1 and ctx.fms.get_assignment(VEH)["status"] == "ASSOCIATED"


def test_dr10_still_knows_and_chases_the_driver_after_de_association(ctx):
    load_vehicles(ctx, [dict(veh=VEH, name="ANN TAN", expiry=EXPIRY, email="ann@example.com")])
    day(ctx, EXPIRY)
    officer.deassociate(ctx, [cid()], OFFICER)
    case = ctx.casebook().get(cid())
    assert case["status"] in states.OPEN_STATES and case["attrs"]["fms_assignment"] == "DEASSOCIATED"
    assert ctx.fms.get_driver(VEH)["DRV_NM"] == "ANN TAN" and ctx.fms.vehicles_for_email("ann@example.com") == [VEH]
    assert VEH in set(ctx.fms.get_expiry_report("2026-11-03", 0)["VEH_REGN"])
    before = len(sent_to(ctx, "ann@example.com"))
    day(ctx, "2026-11-03")                                                      # expired insurance is followed up on the call list, not by email
    service = ReviewService(ctx, OFFICER)
    assert service.reminder_drafts() == [] and len(sent_to(ctx, "ann@example.com")) == before
    row = ReviewService(ctx, OFFICER).queue().set_index("VEH_REGN").loc[VEH]
    assert row["DRV_NM"] == "ANN TAN" and row["FMS"] == "de-associated"


def test_a_driver_logged_into_the_driver_app_blocks_it_and_goes_on_the_call_list(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry=EXPIRY, email="ann@example.com", logged_in=True), dict(veh=OTHER, expiry=EXPIRY)])
    day(ctx, EXPIRY)
    svc = ReviewService(ctx, OFFICER)
    assert svc.bulk_deassociate([cid(VEH), cid(OTHER)]) == {"deassociated": 1, "logged_in": 1, "failed": []}
    case = ctx.casebook().get(cid())
    assert ctx.fms.get_assignment(VEH)["status"] == "PENDING_LOGOUT"
    assert case["status"] == states.ESCALATED and case["next_action"] == "CALL" and case["attrs"]["fms_assignment"] == "PENDING_LOGOUT"
    assert svc.driver_logged_out(cid()) == "DEASSOCIATED"
    events = ctx.casebook().events_frame()
    assert {"DEASSOCIATION_BLOCKED", "DRIVER_LOGGED_OUT", "VEHICLE_DEASSOCIATED"} <= set(events[events.case_id == cid()].event_type)


def test_approving_a_renewal_associates_the_vehicle_again(ctx):
    load_vehicles(ctx, [dict(veh=VEH, name="ANN TAN", expiry=EXPIRY, email="ann@example.com", holder="ANN TAN", insurer="HARBOURLIGHT ASSURANCE")])
    day(ctx, EXPIRY)
    officer.deassociate(ctx, [cid()], OFFICER)
    deliver_doc(ctx, VEH, coi_pdf(VEH, "ANN TAN", "2026-10-27", "2027-10-26"), cid(), "ann@example.com")
    process_mail(ctx)
    out = officer.approve(ctx, cid(), OFFICER)
    assert out["reassociated"] and ctx.fms.get_assignment(VEH)["status"] == "ASSOCIATED"
    assert list(ctx.fms.assignment_log().action) == ["DEASSOCIATE", "REASSOCIATE"]
    assert ctx.fms.assignment_log().approval_id.iloc[-1] == out["approval_id"]


def test_a_cover_note_on_file_keeps_the_vehicle_off_the_list_until_it_lapses_too(ctx):
    load_vehicles(ctx, [dict(veh=VEH, name="ANN TAN", expiry=EXPIRY, email="ann@example.com", holder="ANN TAN", insurer="HARBOURLIGHT ASSURANCE")])
    run_day(ctx, "2026-10-25")
    deliver_doc(ctx, VEH, coi_pdf(VEH, "ANN TAN", "2026-10-27", "2027-10-26", kind="COVER_NOTE"), cid(), "ann@example.com")
    process_mail(ctx)
    case = ctx.casebook().get(cid())
    assert case["attrs"]["interim"] and case["status"] in (states.AUTO_VERIFIED, states.NEEDS_REVIEW)
    until = case["attrs"]["proposed_end"]
    assert day(ctx, EXPIRY) == {"due": 0, "held_cover_note": 1}                 # insurance expired, cover note still runs
    assert ctx.casebook().get(cid())["attrs"]["fms_assignment"] == "HELD"
    assert officer.deassociate(ctx, [cid()], OFFICER)["deassociated"] == 0       # not offered for removal while the cover note runs
    assert day(ctx, until)["due"] == 0                                          # the cover note's last day still counts
    next_day = (date.fromisoformat(until) + timedelta(days=1)).isoformat()
    assert day(ctx, next_day)["due"] == 1 and ctx.fms.get_assignment(VEH)["status"] == "ASSOCIATED"


def test_a_cover_note_sent_back_to_the_driver_does_not_keep_the_vehicle(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry=EXPIRY, email="ann@example.com")])
    run_day(ctx, "2026-10-25")
    deliver_doc(ctx, VEH, coi_pdf(OTHER, "SOMEONE ELSE", "2026-10-27", "2027-10-26", kind="COVER_NOTE"), cid(), "ann@example.com")   # another vehicle
    process_mail(ctx)
    assert ctx.casebook().get(cid())["status"] == states.RESUBMISSION_REQUESTED
    assert day(ctx, EXPIRY) == {"due": 1, "held_cover_note": 0}
