"""config.yml: every setting that is not code lives in one file, and the code reads it from there."""
from pathlib import Path

import pandas as pd
import pytest
import yaml

from cdg_common.config import Config
from cdg_common.llm import DatabricksProvider, build_client
from dr10.app.service import ReviewService
from dr10.context import build_context
from dr10.paths import CONFIG_FILE, MOCK_DATA_DIR, PROJECT_DIR, TEST_PACK_DIR
from helpers import StubLlm, load_vehicles, make_plate, run_day, sent_to


def test_one_config_file_holds_the_settings_and_the_business_tables():
    raw = yaml.safe_load(CONFIG_FILE.read_text())
    assert CONFIG_FILE == PROJECT_DIR / "config.yml" and not (PROJECT_DIR / "config").exists()          # the old csv / json folder is gone
    assert {"app", "sim", "paths", "llm", "thresholds", "reminder_calendar", "reason_catalog", "templates"} <= set(raw) and "status_codes" not in raw
    cfg = Config.load(extra_dirs=[CONFIG_FILE])
    assert cfg.threshold("min_remaining_days") == 30 and cfg.threshold("report_window_days") == 60 and cfg.threshold("llm_max_chars") == 3500
    assert [(s["step"], s["offset_days"], s["action"]) for s in cfg.reminder_steps("dr10")] == [
        ("reminder_1", 30, "REMIND"), ("reminder_2", 14, "REMIND"),
        ("reminder_3", 7, "REMIND"), ("call_task", 7, "CALL_TASK"),
    ]
    assert cfg.reasons()["EXPIRED"]["severity"] == "hard" and cfg.reasons()["EXPIRING_SOON"]["severity"] == "soft" and len(cfg.templates) == 11
    assert not [k for k in cfg.templates if k.endswith("_sms")]
    assert cfg.bucket_boundaries()[1] == (1, "0-1")                                                      # the shared bucket labels still load


def test_plain_settings_are_read_with_dotted_names_and_have_defaults():
    cfg = Config.load(extra_dirs=[CONFIG_FILE])
    assert cfg.get("sim.dr_address") == "driver.relations@cdg-sim.example" and cfg.get("app.default_officer") == "officer.demo"
    assert cfg.get("llm.endpoint") == "databricks-meta-llama-3-3-70b-instruct" and cfg.get("nope.nothing", "fallback") == "fallback" and cfg.get("sim")["folder"] == "sim"


def test_a_store_table_still_overrides_a_value_in_the_yaml(ctx):
    ctx.store.write("ref.thresholds", pd.DataFrame({"name": ["min_remaining_days"], "value": ["45"], "description": ["tuned"]}))
    assert Config.load(ctx.store, extra_dirs=[CONFIG_FILE]).threshold("min_remaining_days") == 45


def test_paths_come_from_the_yaml():
    assert TEST_PACK_DIR == PROJECT_DIR / "Data" / "Mock PHC Insurance Test Pack" and TEST_PACK_DIR.is_dir()
    assert MOCK_DATA_DIR == PROJECT_DIR / "mock_data" and (MOCK_DATA_DIR / "fms" / "drivers.csv").exists()


@pytest.mark.parametrize("run_date", ["2026-10-25", "2026-11-13", "2027-03-02"])          # the mock dates move with the run date
def test_mock_fleet_has_reminder_drafts_for_7_14_and_30_days_with_issues(tmp_path, run_date):
    from dr10.ingestion.main import run_fms_query
    from dr10.ingestion.reminders import run_reminders
    from dr10.synthesise_mock_data.main import load_mock_fms

    ctx = build_context(root=tmp_path, run_date=run_date, llm=StubLlm())
    load_mock_fms(ctx)
    run_fms_query(ctx)
    run_reminders(ctx)

    drafts = {draft["vehicle"]: draft for draft in ReviewService(ctx, "officer.test").reminder_drafts()}
    assert {vehicle: drafts[vehicle]["offset_days"] for vehicle in ("SYN9010X", "SYN9011X", "SYN9012X")} == {
        "SYN9010X": 7, "SYN9011X": 14, "SYN9012X": 30,
    }
    assert "Driver email address" in drafts["SYN9010X"]["issues"]
    assert "Driver name" in drafts["SYN9011X"]["issues"]
    assert drafts["SYN9012X"]["issues"] == [] and drafts["SYN9012X"]["can_send"]
    assert ctx.mailbox.outbox() == []


def test_the_mailbox_address_and_folders_come_from_the_sim_section(tmp_path):
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm())
    veh = make_plate(41)
    load_vehicles(ctx, [dict(veh=veh, expiry="2026-11-10", email="a@example.com")])
    run_day(ctx, "2026-10-25")
    assert sent_to(ctx, "a@example.com") == []
    service = ReviewService(ctx, "officer.test")
    service.send_reminder(service.reminder_drafts()[0]["draft_id"])
    mail = sent_to(ctx, "a@example.com")[0]
    assert mail.from_addr == ctx.config.get("sim.dr_address") == "driver.relations@cdg-sim.example"
    assert (tmp_path / "sim" / "fms_ins.sqlite").exists() and (tmp_path / "sim" / "mailbox" / "mailbox.sqlite").exists()
    assert not (Path(PROJECT_DIR) / "src" / "dr10" / "sim_constants.py").exists()


def test_changing_the_sim_section_changes_where_and_as_whom_the_simulation_runs(tmp_path, monkeypatch):
    custom = yaml.safe_load(CONFIG_FILE.read_text())
    custom["sim"].update(dr_address="dr@example.org", folder="fake_world", fms_db_file="fms.db", mailbox_folder="inbox")
    file = tmp_path / "config.yml"
    file.write_text(yaml.safe_dump(custom))
    monkeypatch.setattr("dr10.context.CONFIG_FILE", file)
    ctx = build_context(root=tmp_path / "root", run_date="2026-10-25", llm=StubLlm())
    load_vehicles(ctx, [dict(veh=make_plate(42), expiry="2026-11-10", email="b@example.com")])
    run_day(ctx, "2026-10-25")
    service = ReviewService(ctx, "officer.test")
    service.send_reminder(service.reminder_drafts()[0]["draft_id"])
    assert sent_to(ctx, "b@example.com")[0].from_addr == "dr@example.org"
    assert (tmp_path / "root" / "fake_world" / "fms.db").exists() and (tmp_path / "root" / "fake_world" / "inbox" / "mailbox.sqlite").exists()


def test_the_llm_section_sets_the_endpoint_and_the_budget(monkeypatch, tmp_path):
    monkeypatch.delenv("CDG_DATABRICKS_MODEL", raising=False)
    cfg = Config.load(extra_dirs=[CONFIG_FILE])
    provider = build_client(tmp_path, settings=cfg.get("llm")).providers[0]
    assert isinstance(provider, DatabricksProvider) and provider.endpoint == "databricks-meta-llama-3-3-70b-instruct"
    assert (provider.limits.rpm, provider.limits.tpm, provider.limits.rpd, provider.limits.tpd) == (30, 20000, 2000, 1000000)
    monkeypatch.setenv("CDG_DATABRICKS_MODEL", "databricks-gpt-oss-20b")                  # an environment variable wins over the file
    assert build_client(tmp_path, settings=cfg.get("llm")).providers[0].endpoint == "databricks-gpt-oss-20b"


def test_the_llm_settings_name_databricks_only():
    text = CONFIG_FILE.read_text().lower()
    llm = Config.load(extra_dirs=[CONFIG_FILE]).get("llm")
    assert "groq" not in text and "claude" not in str(llm).lower() and "anthropic" not in str(llm).lower() and set(llm) == {"endpoint", "budget", "extraction_max_tokens", "summary_max_tokens"}


def test_the_app_section_drives_the_app_defaults():
    app = yaml.safe_load(CONFIG_FILE.read_text())["app"]
    assert app["dashboard"]["default_sort_by"] == "bucket (days to expiry)"
    text = (PROJECT_DIR / "src" / "dr10" / "app" / "main.py").read_text()
    assert "app.page_title" in text and "app.default_officer" in text and "app.dashboard.default_group_by" in text


@pytest.mark.skipif(not (PROJECT_DIR / "misc").exists(), reason="a deployed copy (Databricks) has no misc/ folder: it holds real sample data that is never uploaded")
def test_folders_hold_what_their_names_say():
    assert sorted(p.name for p in (PROJECT_DIR / "misc").iterdir()) == ["VF Report Data.xlsx"]                      # miscellaneous files only
    assert sorted(p.name for p in (PROJECT_DIR / "Data").iterdir()) == ["Mock PHC Insurance Test Pack"] and not (PROJECT_DIR / "Plan").exists()
    assert sorted(p.name for p in (PROJECT_DIR / "docs").iterdir()) == ["documentation", "how-to-run", "plan"]
    assert sorted(p.name for p in (PROJECT_DIR / "docs" / "plan").iterdir()) == ["DR10_PHC_Insurance_Plan.md", "data_profile_vf_report.md", "data_requirements_dr10.md"]
    assert "how_it_works.md" in {p.name for p in (PROJECT_DIR / "docs" / "documentation").iterdir()}


def test_a_schema_suffix_gives_a_separate_copy_of_every_table_and_the_views():
    from cdg_common.storage import SparkTableStore
    from dr10.app.dashboard import view_ddl
    plain, test = SparkTableStore(None, "workspace"), SparkTableStore(None, "workspace", "_test")
    assert plain._fq("dr10.routes") == "workspace.dr10.routes" and test._fq("dr10.routes") == "workspace.dr10_test.routes"
    assert test._fq("ops.cases") == "workspace.ops_test.cases" and test._fq("other_catalog.dr10.routes") == "other_catalog.dr10.routes"
    ddl = "\n".join(view_ddl("workspace", schema_suffix="_test"))
    assert "workspace.dr10_test.v_open_by_bucket" in ddl and "workspace.ops_test.case_events" in ddl and "workspace.dr10.routes" not in ddl
    assert "workspace.dr10.v_open_by_bucket" in "\n".join(view_ddl("workspace"))
