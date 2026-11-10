"""Day 0: FMS de-associates a vehicle from its driver on the insurance expiry date; a driver logged into the Driver App blocks it (call list);
DR-10 keeps knowing the driver throughout, and an approved renewal re-associates the vehicle."""
from dr10 import states, tokens
from dr10.actions import main as officer
from dr10.app.service import ReviewService
from dr10.ingestion.deassociation import apply_day0
from helpers import coi_pdf, deliver_doc, load_vehicles, make_plate, process_mail, run_day, sent_to

VEH, OTHER = make_plate(61), make_plate(62)
EXPIRY = "2026-10-26"


def day(ctx, date):
    run_day(ctx, date)
    return apply_day0(ctx)


def test_the_vehicle_is_de_associated_on_the_expiry_date_not_before(ctx):
    load_vehicles(ctx, [dict(veh=VEH, name="ANN TAN", expiry=EXPIRY, email="ann@example.com")])
    assert day(ctx, "2026-10-25")["deassociated"] == 0 and ctx.fms.get_assignment(VEH)["status"] == "ASSOCIATED"
    assert day(ctx, EXPIRY)["deassociated"] == 1
    assert ctx.fms.get_assignment(VEH)["status"] == "DEASSOCIATED" and list(ctx.fms.assignment_log().action) == ["DEASSOCIATE"]
    assert len(ctx.fms.update_log()) == 0                                       # the insurance write log stays approval-only
    assert day(ctx, "2026-10-27")["deassociated"] == 0                          # recorded once


def test_dr10_still_knows_and_chases_the_driver_after_de_association(ctx):
    load_vehicles(ctx, [dict(veh=VEH, name="ANN TAN", expiry=EXPIRY, email="ann@example.com")])
    day(ctx, EXPIRY)
    case = ctx.casebook().get(tokens.case_id(VEH, EXPIRY))
    assert case["status"] in states.OPEN_STATES and case["attrs"]["fms_assignment"] == "DEASSOCIATED"
    assert ctx.fms.get_driver(VEH)["DRV_NM"] == "ANN TAN" and ctx.fms.vehicles_for_email("ann@example.com") == [VEH]
    assert VEH in set(ctx.fms.get_expiry_report("2026-11-03", 0)["VEH_REGN"])
    before = len(sent_to(ctx, "ann@example.com"))
    day(ctx, "2026-11-03")                                                      # the weekly overdue reminder still reaches the driver
    assert len(sent_to(ctx, "ann@example.com")) == before + 1
    row = ReviewService(ctx, "officer.tan").queue().set_index("VEH_REGN").loc[VEH]
    assert row["DRV_NM"] == "ANN TAN" and row["FMS"] == "de-associated"


def test_a_driver_logged_into_the_driver_app_blocks_it_and_goes_on_the_call_list(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry=EXPIRY, email="ann@example.com", logged_in=True), dict(veh=OTHER, expiry=EXPIRY)])
    assert day(ctx, EXPIRY) == {"deassociated": 1, "pending_logout": 1}
    cid = tokens.case_id(VEH, EXPIRY)
    case = ctx.casebook().get(cid)
    assert ctx.fms.get_assignment(VEH)["status"] == "PENDING_LOGOUT"
    assert case["status"] == states.ESCALATED and case["next_action"] == "CALL" and case["attrs"]["fms_assignment"] == "PENDING_LOGOUT"
    assert day(ctx, "2026-10-27")["pending_logout"] == 0                        # still blocked, but the call task is not repeated
    assert ReviewService(ctx, "officer.tan").driver_logged_out(cid) == "DEASSOCIATED"
    events = ctx.casebook().events_frame()
    assert {"DEASSOCIATION_BLOCKED", "DRIVER_LOGGED_OUT", "VEHICLE_DEASSOCIATED"} <= set(events[events.case_id == cid].event_type)


def test_approving_a_renewal_associates_the_vehicle_again(ctx):
    load_vehicles(ctx, [dict(veh=VEH, name="ANN TAN", expiry=EXPIRY, email="ann@example.com", holder="ANN TAN", insurer="HARBOURLIGHT ASSURANCE")])
    day(ctx, EXPIRY)
    cid = tokens.case_id(VEH, EXPIRY)
    deliver_doc(ctx, VEH, coi_pdf(VEH, "ANN TAN", "2026-10-27", "2027-10-26"), cid, "ann@example.com")
    process_mail(ctx)
    out = officer.approve(ctx, cid, "officer.tan")
    assert out["reassociated"] and ctx.fms.get_assignment(VEH)["status"] == "ASSOCIATED"
    assert list(ctx.fms.assignment_log().action) == ["DEASSOCIATE", "REASSOCIATE"]
    assert ctx.fms.assignment_log().approval_id.iloc[-1] == out["approval_id"]
