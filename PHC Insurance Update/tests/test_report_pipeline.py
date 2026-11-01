"""INS-5: the FMS expiry report (a query to the mock FMS API, not an email) -> cleaned rows -> cases -> gold view."""
import pandas as pd

from cdg_common.config import Config
from dr10 import states, tokens
from dr10.ingestion import cases as cases_mod
from dr10.ingestion.clean import clean_report
from dr10.ingestion.main import run_fms_query
from dr10.paths import CONFIG_FILE

COLUMNS = ["DRV_NM", "DRV_IC_N", "VEH_REGN", "MOBILE1_N", "EMAIL", "INS_EFFECTIVE", "INS_EXPIRY"]


def rows(*specs):
    return pd.DataFrame(specs, columns=COLUMNS)


REPORT = rows(
    ("CHUA LAY KEONG", "S801XXXXX", "SMH3292H", "84163774", "Bratchua@Gmail.com", "2025-04-06", "2026-04-06"),     # overdue on 2026-09-22, upper-case address
    ("SAAD BIN MIDI", "S023XXXXX", "SHD2089R", "96695472", None, None, None),                                       # no insurance, no email
    ("TAN AH KOW", "S555XXXXX", "SLQ1111B", "81234567", "tan@example.com", "2026-10-05", "2027-10-04"),            # 12 days out on 2026-09-22 -> "8-14"
    ("BAD PLATE", "S111XXXXX", "SJXS460C", "81234567", "x@y.com", "2026-01-01", "2026-12-31"),                      # fails the plate check
)


def clean(df, run_date="2026-09-22", config=None):
    return clean_report(df, run_date, config or Config.load(extra_dirs=[CONFIG_FILE])).set_index("VEH_REGN")


def test_cleaning_rules():
    out = clean(REPORT)
    assert "OVERDUE" in out.loc["SMH3292H", "exception_codes"]
    assert out.loc["SMH3292H", "bucket"] == "EXPIRED" and out.loc["SMH3292H", "days_to_expiry"] == -169
    assert "NO_INSURANCE_ON_RECORD" in out.loc["SHD2089R", "exception_codes"] and pd.isna(out.loc["SHD2089R", "bucket"])
    assert "NO_EMAIL" in out.loc["SHD2089R", "exception_codes"] and "SMS_ONLY" not in out.loc["SHD2089R", "exception_codes"]
    assert "DATA_ERROR" in out.loc["SJXS460C", "exception_codes"]
    assert out.loc["SMH3292H", "EMAIL"] == "bratchua@gmail.com"                                  # upper-case address normalised
    assert out.loc["SLQ1111B", "case_id"] == "DR10-SLQ1111B-20271004"


def test_bucket_labels_follow_bucket_boundaries_csv():
    """0-1 / 2-7 / 8-14 / 15-30 / 31-60 / >60 (days to expiry), as set in bucket_boundaries.csv."""
    cfg = Config.load(extra_dirs=[CONFIG_FILE])
    assert cfg.bucket_boundaries() == [(-1, "EXPIRED"), (1, "0-1"), (7, "2-7"), (14, "8-14"), (30, "15-30"), (60, "31-60")]
    expiries = {"2026-09-21": "EXPIRED", "2026-09-22": "0-1", "2026-09-23": "0-1", "2026-09-24": "2-7", "2026-09-29": "2-7", "2026-09-30": "8-14",
                "2026-10-06": "8-14", "2026-10-07": "15-30", "2026-10-22": "15-30", "2026-10-23": "31-60", "2026-11-21": "31-60", "2026-11-22": ">60"}
    df = rows(*[(f"D{i}", "S1XXXXX", v, "81234567", "a@b.com", None, e) for i, (e, v) in enumerate(expiries.items())])
    df["VEH_REGN"] = ["SMH3292H", "SLQ1111B", "SJM3685S", "SPL6724C", "SGD9767H", "SMU9992M", "SNB9520E", "SHU3152U", "SNT2690Z", "SKV6089J", "SFW4978K", "SPJ8520X"]
    out = clean(df).reset_index()
    assert dict(zip(out["INS_EXPIRY"], out["bucket"])) == expiries


def test_duplicates_are_dropped():
    assert len(clean(pd.concat([REPORT, REPORT.iloc[[1]]], ignore_index=True))) == 4


def test_chase_no_insurance_switch(ctx):
    ctx.store.write("ref.thresholds", pd.DataFrame({"name": ["chase_no_insurance"], "value": ["0"], "description": ["off"]}))
    cfg = Config.load(ctx.store, extra_dirs=[CONFIG_FILE])
    out = clean_report(REPORT, "2026-10-25", cfg)
    assert not out[out.exception_codes.map(lambda c: "NO_INSURANCE_ON_RECORD" in c)].in_scope.any()
    assert out[out.INS_EXPIRY.notna()].in_scope.all()


# ---- end-to-end report job ------------------------------------------------------------------------------------------------
def test_report_job_asks_fms_directly_and_opens_one_case_per_vehicle_idempotently(ctx, small_fleet):
    first = run_fms_query(ctx)
    n_cases = len(ctx.store.require("ops.cases"))
    assert first["cases"]["created"] == n_cases > 0 and first["rows"] == n_cases
    assert len(ctx.mailbox.fetch_new()) == 0                                   # no email is involved
    events_before = len(ctx.store.require("ops.case_events"))
    again = run_fms_query(ctx)
    assert again["cases"]["created"] == 0 and len(ctx.store.require("ops.cases")) == n_cases
    assert len(ctx.store.require("ops.case_events")) == events_before
    assert ctx.store.read("dr10.report_loads") is None and ctx.store.read("dr10.bronze_ins_report") is None      # no bronze copy of the report


def test_new_policy_cycle_supersedes_the_old_case(ctx, small_fleet):
    run_fms_query(ctx)
    case = next(c for c in ctx.casebook().all() if isinstance(c["expiry_date"], str))
    veh = case["subject_key"]
    with ctx.fms._conn() as conn:                                              # renewed outside this system
        conn.execute("UPDATE insurance_policies SET INS_EXPIRY = '2026-12-20' WHERE VEH_REGN = ?", (veh,))
    ctx.clock.advance(days=1)
    run_fms_query(ctx)
    book = ctx.casebook()
    assert book.get(case["case_id"])["status"] == states.SUPERSEDED
    assert book.get(tokens.case_id(veh, "2026-12-20"))["status"] in (states.NEW, states.REMINDED)


def test_gold_table_is_built(ctx, small_fleet):
    run_fms_query(ctx)
    gold = ctx.store.require(cases_mod.GOLD)
    assert {"case_id", "VEH_REGN", "status", "bucket", "channel", "exception_codes", "summary"} <= set(gold.columns) and "confidence" not in gold.columns
    assert gold.case_id.is_unique and set(gold.channel) <= {"EMAIL", "CALL"}
