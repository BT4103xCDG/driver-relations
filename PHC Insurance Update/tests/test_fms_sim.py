import pytest

from cdg_common import nric, vehicle
from dr10.simulate_connection.fms_db import REPORT_COLUMNS
from dr10.synthesise_mock_data.main import load_mock_fms


def test_report_has_sample_columns_masked_ic_and_blanks(ctx, small_fleet):
    report = ctx.fms.get_expiry_report("2026-10-25", window_days=60)
    assert list(report.columns) == REPORT_COLUMNS
    assert report["DRV_IC_N"].map(nric.is_masked).all()
    assert report["EMAIL"].isna().any()                                    # blank emails preserved
    insured = report.dropna(subset=["INS_EXPIRY"])
    assert (insured["INS_EXPIRY"] <= "2026-12-24").all()                    # window: run_date + 60 days
    assert report.loc[report["INS_EXPIRY"].isna(), "INS_EFFECTIVE"].isna().all()   # uninsured rows keep both dates blank
    assert len(report) == len(ctx.fms.get_expiry_report("2026-10-25", window_days=60))   # repeatable
    assert "phc_ins_report" not in set(ctx.fms.table("sqlite_master").name)                  # the report is not recorded anywhere: it is just a query


def test_report_window_none_returns_whole_fleet(ctx, small_fleet):
    assert len(ctx.fms.get_expiry_report("2026-10-25")) == len(small_fleet.vehicles)


def test_writes_without_approval_are_rejected(ctx, small_fleet):
    veh = small_fleet.vehicles.VEH_REGN.iloc[0]
    for bad in (None, "", "APR-fake"):
        with pytest.raises(PermissionError):
            ctx.fms.update_insurance(veh, "2026-11-01", "2027-10-31", "ETIQA", "EM-26-000001", bad)
        with pytest.raises(PermissionError):
            ctx.fms.attach_evidence(veh, "x.pdf", b"%PDF", bad)
    assert len(ctx.fms.update_log()) == 0


def test_approved_write_updates_record_and_logs_once(ctx, small_fleet):
    book = ctx.casebook()
    veh = small_fleet.vehicles.VEH_REGN.iloc[0]
    book.open_case("C1", veh)
    approval = book.approve("C1", "officer.tan")
    book.flush()
    before = ctx.fms.get_policy(veh)
    assert before is None or before["INS_EXPIRY"] != "2027-10-31"
    ctx.fms.update_insurance(veh, "2026-11-01", "2027-10-31", "ETIQA", "EM-26-000001", approval, policy_holder="X")
    after = ctx.fms.get_policy(veh)
    assert after["INS_EXPIRY"] == "2027-10-31" and after["INS_EFFECTIVE"] == "2026-11-01" and after["policy_holder"] == "X"
    log = ctx.fms.update_log()
    assert len(log) == 1 and log.iloc[0]["approval_id"] == approval and log.iloc[0]["action"] == "UPDATE_INSURANCE"
    path = ctx.fms.attach_evidence(veh, "coi.pdf", b"%PDF-1.4 test", approval)
    assert open(path, "rb").read() == b"%PDF-1.4 test" and len(ctx.fms.update_log()) == 2


def test_get_driver_never_exposes_clear_nric(ctx, small_fleet):
    veh = small_fleet.vehicles.VEH_REGN.iloc[3]
    assert nric.is_masked(ctx.fms.get_driver(veh)["DRV_IC_N"])


def test_vehicles_for_email_is_case_insensitive(ctx, small_fleet):
    row = ctx.fms.table("drivers").dropna(subset=["EMAIL"]).iloc[0]
    assert ctx.fms.vehicles_for_email(row.EMAIL.upper())


def test_mock_records_are_loaded_once_and_reload_only_on_reset(ctx):
    first = load_mock_fms(ctx)
    assert first["loaded"] and first["vehicles"] == 308 and first["policies"] == 297
    assert load_mock_fms(ctx)["loaded"] is False                             # the database already holds records
    ctx.fms.load_fleet(*[ctx.fms.table(t).head(2) for t in ("drivers", "vehicles", "insurance_policies")])
    assert load_mock_fms(ctx)["loaded"] is False and load_mock_fms(ctx, reset=True)["loaded"] and len(ctx.fms.table("vehicles")) == 308


def test_mock_records_quality(ctx, small_fleet):
    drivers, policies = ctx.fms.table("drivers"), ctx.fms.table("insurance_policies")
    assert small_fleet.vehicles.VEH_REGN.map(vehicle.is_valid_reg).sum() >= 300 and small_fleet.vehicles.VEH_REGN.is_unique          # (the test-pack plates SYN900nX are fake)
    assert drivers.DRV_IC_N.map(nric.is_valid).all() and drivers.EMAIL.isna().any() and len(policies) < len(small_fleet.vehicles)       # some drivers have no email, some vehicles no policy
    assert set(policies.insurer) >= {"ETIQA", "INCOME"} and (policies.INS_EXPIRY < "2026-10-25").any()                                     # some policies already expired
    for fixture_vehicle in ("SYN9001X", "SFB2552D", "SNR5817S"):                                                                              # the test-pack vehicles are there
        assert ctx.fms.get_policy(fixture_vehicle) is not None
