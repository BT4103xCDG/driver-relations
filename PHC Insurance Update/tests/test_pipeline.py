"""The commands: setup, daily, weekly, and the one pipeline that runs them all. Plus the FMS JSON API and the dashboard grouping."""
import json
from pathlib import Path

import pandas as pd
import pytest

from cdg_common.buckets import DISPLAY_NAME
from dr10 import pipeline, states, tokens
from dr10.app import dashboard
from dr10.context import build_context
from helpers import StubLlm, coi_pdf, deliver_doc, load_vehicles, make_plate

VEH = make_plate(31)
ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def test_the_fms_api_returns_a_json_list_with_the_report_schema(ctx, small_fleet):
    records = ctx.fms.get_expiring_insurance("2026-10-25", 60)
    assert isinstance(records, list) and records and set(records[0]) == {"DRV_NM", "DRV_IC_N", "VEH_REGN", "MOBILE1_N", "EMAIL", "INS_EFFECTIVE", "INS_EXPIRY"}
    json.dumps(records)                                                          # plain JSON: no NaN, no numpy types
    assert any(r["INS_EXPIRY"] is None for r in records) and any(r["EMAIL"] is None for r in records)
    assert len(records) == len(ctx.fms.get_expiry_report("2026-10-25", 60))


# ---- the three commands, run one after the other (the demo) ------------------------------------------------------------------------------------------------------
def test_setup_then_daily_then_weekly_is_the_demo_flow(tmp_path):
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm.from_test_documents())
    assert pipeline.run_daily(ctx)["1_fms_query"]["rows"] == 0                    # before setup the FMS is empty: nothing to do, nothing breaks
    setup = pipeline.setup(ctx)
    assert setup["fms"]["loaded"] and setup["documents"]["delivered"] == 9
    daily = pipeline.run_daily(ctx)
    assert list(daily) == ["run_date", "0_reconcile", "1_fms_query", "2_reminders", "3_ingest", "3_extract", "3_route", "3_day0", "4_reporting"]
    assert setup["cases"]["fms_query"]["cases"]["created"] == 77 and daily["1_fms_query"]["cases"] == {"created": 0, "refreshed": 77, "superseded": 0}
    assert daily["3_ingest"]["matched"] == 9 and daily["3_route"]["routed"] == 9
    assert daily["3_route"][states.AUTO_VERIFIED] + daily["3_route"][states.NEEDS_REVIEW] + daily["3_route"][states.RESUBMISSION_REQUESTED] == 9
    ctx.clock.set_date(pd.Timestamp("2026-11-02").date())                        # a week later
    weekly = pipeline.run_weekly(ctx)
    assert set(weekly) == {"followup", "compliance_gaps", "reporting"} and weekly["followup"]["followups"] >= 1       # unanswered rejections are chased


def test_setup_leaves_an_ongoing_operation_and_the_daily_run_then_works_on_the_pending_mail(tmp_path):
    """After setup the app already shows every case and its reminder drafts; the 9 documents are still unread mail."""
    from collections import Counter
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm.from_test_documents())
    setup = pipeline.setup(ctx)
    before = Counter(c["status"] for c in ctx.casebook().all())
    reminder_counts = setup["cases"]["reminders"]
    assert sum(before.values()) == 77 and set(before) <= {states.NEW, states.ESCALATED}
    assert reminder_counts["scheduled"] > 0
    assert reminder_counts["overdue"] == reminder_counts["no_insurance"] == 0
    gold = ctx.store.require("dr10.gold_insurance_cases")
    assert len(gold) == 77 and ctx.store.require("dr10.daily_snapshot").cases.sum() == 77                  # the dashboard has data before any document is read
    assert ctx.store.read("dr10.extractions") is None and ctx.mailbox.count("in") == 9 and len(ctx.mailbox.fetch_new()) == 9 and ctx.llm.calls == []
    pending_cases = {d.case_id for d in __import__("dr10.synthesise_mock_data.test_documents", fromlist=["x"]).TEST_DOCUMENTS}
    assert {c["case_id"] for c in ctx.casebook().all()} >= pending_cases                                  # the pending documents already have their case
    pipeline.run_daily(ctx)
    after = Counter(c["status"] for c in ctx.casebook().all())
    assert after[states.AUTO_VERIFIED] + after[states.NEEDS_REVIEW] + after[states.RESUBMISSION_REQUESTED] == 8 and sum(after.values()) == 77          # 9 documents, 8 cases (two documents are for one vehicle)
    assert len(ctx.llm.calls) > 0 and pipeline.setup(ctx)["cases"]["fms_query"]["cases"]["created"] == 0


def test_daily_is_idempotent_no_new_llm_call_no_new_email(tmp_path):
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm.from_test_documents())
    pipeline.setup(ctx)
    pipeline.run_daily(ctx)
    calls, mails, events = len(ctx.llm.calls), len(ctx.mailbox.outbox()), len(ctx.store.require("ops.case_events"))
    again = pipeline.run_daily(ctx)
    assert again["1_fms_query"]["cases"]["created"] == 0 and again["3_route"]["routed"] == 0
    assert len(ctx.llm.calls) == calls and len(ctx.mailbox.outbox()) == mails and len(ctx.store.require("ops.case_events")) == events


def test_a_driver_document_arriving_later_is_picked_up_by_the_next_daily_run(ctx):
    load_vehicles(ctx, [dict(veh=VEH, name="LIM KIM CHEW", expiry="2026-11-10", email="lim@example.com")])
    first = pipeline.run_daily(ctx)
    assert first["1_fms_query"]["cases"]["created"] == 1 and first["3_route"]["routed"] == 0
    cid = tokens.case_id(VEH, "2026-11-10")
    deliver_doc(ctx, VEH, coi_pdf(VEH, "LIM KIM CHEW", "2026-11-11", "2027-11-10"), cid, "lim@example.com")
    second = pipeline.run_daily(ctx)
    assert second["3_route"][states.AUTO_VERIFIED] == 1 and ctx.casebook().get(cid)["status"] == states.AUTO_VERIFIED


# ---- the one scheduled pipeline ----------------------------------------------------------------------------------------------------------------------------------------
def test_run_all_is_setup_then_daily_then_weekly_on_mondays(tmp_path):
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm.from_test_documents())          # a Sunday
    out = pipeline.run_all(ctx)
    assert list(out) == ["setup", "daily"] and out["setup"]["fms"]["loaded"]
    ctx.clock.set_date(pd.Timestamp("2026-10-26").date())                                                 # a Monday
    out = pipeline.run_all(ctx)
    assert list(out) == ["setup", "daily", "weekly"] and out["setup"]["fms"]["loaded"] is False and out["setup"]["documents"]["delivered"] == 0
    assert "weekly" in pipeline.run_all(ctx, weekly=True) and "weekly" not in pipeline.run_all(ctx, weekly=False)


def test_the_scripts_are_thin_commands_over_the_pipeline_functions():
    for name, call in {"setup.py": "pipeline.setup", "run_daily.py": "pipeline.run_daily", "run_weekly.py": "pipeline.run_weekly", "run_pipeline.py": "pipeline.run_all"}.items():
        text = (SCRIPTS / name).read_text()
        assert call in text and len(text.splitlines()) < 25, name
    assert (SCRIPTS / "ocr_check.py").exists() and not (ROOT / "tools" / "demo_dr10.py").exists()


@pytest.mark.skipif(not (ROOT / "resources" / "dr10_jobs.yml").exists(), reason="the repo-level resources/ folder is not part of a deployed copy")
def test_the_scheduled_job_runs_the_one_pipeline_notebook():
    import yaml
    jobs_yml = yaml.safe_load((ROOT / "resources" / "dr10_jobs.yml").read_text())["resources"]["jobs"]
    main = jobs_yml["dr10_main_pipeline"]
    assert main["schedule"]["quartz_cron_expression"] == "0 0/30 * * * ?" and main["schedule"]["pause_status"] == "PAUSED"
    assert main["tasks"][0]["notebook_task"]["notebook_path"].endswith("00_run_pipeline.py")
    notebooks = ROOT / "Shared" / "PHC Insurance Update" / "notebooks"
    assert "pipeline.run_all" in (notebooks / "00_run_pipeline.py").read_text()
    for name, call in {"01_setup.py": "pipeline.setup", "02_daily_ingestion.py": "pipeline.run_daily", "03_weekly_reminders.py": "pipeline.run_weekly"}.items():
        assert call in (notebooks / name).read_text(), name


# ---- dashboard: group by status / bucket, sort by bucket (days to expiry) or by cases ----------------------------------------------------------------------
GOLD = pd.DataFrame({
    "status": ["NEW", "NEW", "NEW", "ESCALATED", "ESCALATED", "AUTO_VERIFIED", "NEEDS_REVIEW", "CLOSED", "NEW"],
    "bucket": ["31-60", "31-60", ">60", "0-1", "EXPIRED", "2-7", "15-30", "EXPIRED", None]})


def test_default_view_is_by_bucket_in_day_order_not_alphabetical():
    v = dashboard.open_cases_view(GOLD)
    assert list(v.columns) == [DISPLAY_NAME, "cases"]
    assert v[DISPLAY_NAME].tolist() == ["EXPIRED", "0-1", "2-7", "15-30", "31-60", ">60", "no expiry"] and v.cases.tolist() == [1, 1, 1, 1, 2, 1, 1]
    assert "CLOSED" not in dashboard.open_cases_view(GOLD, "status").status.tolist()                          # closed cases are not open


def test_group_by_status_and_by_both_and_sort_by_cases():
    by_status = dashboard.open_cases_view(GOLD, "status")
    assert by_status.status.tolist() == ["ESCALATED", "AUTO_VERIFIED", "NEEDS_REVIEW", "NEW"] and by_status.cases.tolist() == [2, 1, 1, 4]      # most urgent bucket first
    both = dashboard.open_cases_view(GOLD, "both")
    assert list(both.columns) == [DISPLAY_NAME, "status", "cases"] and both.cases.sum() == 8 and both.iloc[0].tolist() == ["EXPIRED", "ESCALATED", 1]
    by_count = dashboard.open_cases_view(GOLD, DISPLAY_NAME, "cases")
    assert by_count.cases.is_monotonic_decreasing and by_count.iloc[0][DISPLAY_NAME] == "31-60"
    with pytest.raises(ValueError):
        dashboard.open_cases_view(GOLD, "colour")


def test_the_dashboard_tab_has_group_and_sort_controls(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from test_review_app import build_review_world
    review = build_review_world(tmp_path)
    monkeypatch.setenv("CDG_DATA_ROOT", str(review.root))
    monkeypatch.setenv("CDG_RUN_DATE", "2026-10-25")
    app = Path(__file__).resolve().parents[1] / "src" / "dr10" / "app" / "main.py"
    at = AppTest.from_file(str(app), default_timeout=60).run()
    assert not at.exception and at.radio(key="dash_group").value == DISPLAY_NAME and at.radio(key="dash_sort").value == DISPLAY_NAME
    at.radio(key="dash_group").set_value("both").run()
    at.radio(key="dash_sort").set_value("cases").run()
    assert not at.exception


# ---- no LLM at first, then the LLM comes back ---------------------------------------------------------------------------------------------------------------------
def test_documents_that_could_not_be_read_for_lack_of_an_llm_are_read_again_when_one_is_available(tmp_path):
    from cdg_common.llm import LlmClient
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=LlmClient([]))          # no provider configured: what a terminal without keys has
    pipeline.setup(ctx)
    first = pipeline.run_daily(ctx)
    assert first["3_extract"]["llm_failed"] == 8 and first["3_route"][states.NEEDS_REVIEW] >= 8
    detail = ctx.store.require("dr10.check_results").query("reason == 'EXTRACTION_FAILED'").detail.iloc[0]
    assert "LLM could not be reached (no LLM provider configured)" in detail
    stuck = pipeline.run_daily(ctx)                                                       # still no LLM: nothing is retried, nothing is duplicated
    assert stuck["3_extract"]["extracted"] == 0 and stuck["3_route"]["routed"] == 0
    ctx.llm = StubLlm.from_test_documents()                                              # the keys are set / the login works
    again = pipeline.run_daily(ctx)
    assert again["3_extract"]["extracted"] == 8 and again["3_extract"]["llm_failed"] == 0 and again["3_route"]["routed"] == 8       # (the blurry photo was never an LLM failure)
    routes = ctx.store.require("dr10.routes")
    assert len(routes) == 9 and routes.doc_key.is_unique and not routes.reasons.fillna("").str.contains("EXTRACTION_FAILED").any()
    assert routes.route.value_counts().to_dict() == {states.RESUBMISSION_REQUESTED: 5, states.AUTO_VERIFIED: 3, states.NEEDS_REVIEW: 1}
    assert pipeline.run_daily(ctx)["3_route"]["routed"] == 0


def test_the_weekly_command_reports_compliance_gaps_and_there_are_none_after_a_daily_run(tmp_path):
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm.from_test_documents())
    pipeline.setup(ctx)
    pipeline.run_daily(ctx)
    assert pipeline.run_weekly(ctx)["compliance_gaps"] == 0
