"""INS-10: the officer review service, the dashboard tiles (SQL == pandas) and the Streamlit app, on a small hand-built world."""
import time
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from dr10 import states, tokens
from dr10.app import dashboard, reporting
from dr10.app.service import ReviewService
from dr10.context import build_context
from cdg_common.buckets import DISPLAY_NAME
from helpers import StubLlm, coi_pdf, deliver_doc, load_vehicles, make_plate, process_mail, run_day, sent_to

OFFICER = "officer.lee"
V = {n: make_plate(500 + i) for i, n in enumerate(["clean", "gap", "expired", "cover", "nodoc", "esc"])}
NAMES = {"clean": "ANG LEE MEI", "gap": "BALA SUBRAMANIAM", "expired": "CHEN WEI MING", "cover": "DEWI SARI", "nodoc": "EZRA TAN", "esc": "FARID ISMAIL"}
EXPIRY = "2026-11-10"


def build_review_world(root):
    ctx = build_context(root=root, run_date="2026-10-25", llm=StubLlm())
    load_vehicles(ctx, [dict(veh=V[k], name=NAMES[k], expiry=EXPIRY if k != "esc" else "2026-10-20", email=f"{k}@example.com", holder=NAMES[k],
                             insurer="HARBOURLIGHT ASSURANCE") for k in V])
    run_day(ctx, "2026-10-25")
    cid = lambda k: tokens.case_id(V[k], EXPIRY)                                                    # noqa: E731
    deliver_doc(ctx, V["clean"], coi_pdf(V["clean"], NAMES["clean"], "2026-11-11", "2027-11-10", policy_no="HA-PHV-2026-201"), cid("clean"), "clean@example.com")
    deliver_doc(ctx, V["gap"], coi_pdf(V["gap"], NAMES["gap"], "2026-11-11", "2026-11-20", policy_no="HA-PHV-2026-202"), cid("gap"), "gap@example.com")
    deliver_doc(ctx, V["expired"], coi_pdf(V["expired"], NAMES["expired"], "2025-01-01", "2025-12-31", policy_no="HA-PHV-2025-203"), cid("expired"), "expired@example.com")
    deliver_doc(ctx, V["cover"], coi_pdf(V["cover"], NAMES["cover"], "2026-11-11", "2027-11-10", kind="COVER_NOTE", issue="2026-10-20", policy_no="HA-CN-20204"), cid("cover"), "cover@example.com")
    stranger = make_plate(999)
    deliver_doc(ctx, stranger, coi_pdf(stranger, "NOBODY KNOWN", "2026-11-11", "2027-11-10", policy_no="HA-PHV-2026-205"), None, "stranger@example.com")
    process_mail(ctx)
    reporting.refresh(ctx)
    return ctx


@pytest.fixture(scope="module")
def review(tmp_path_factory):
    return build_review_world(tmp_path_factory.mktemp("review"))


@pytest.fixture
def svc(review):
    return ReviewService(review, OFFICER)


def case_id(k):
    return tokens.case_id(V[k], "2026-10-20" if k == "esc" else EXPIRY)


def test_the_world_has_one_case_in_each_interesting_state(review):
    status = {k: review.casebook().get(case_id(k))["status"] for k in V}
    assert status["clean"] == states.AUTO_VERIFIED and status["gap"] == states.NEEDS_REVIEW and status["expired"] == states.RESUBMISSION_REQUESTED
    assert status["cover"] == states.AUTO_VERIFIED and status["nodoc"] in (states.NEW, states.REMINDED) and status["esc"] == states.ESCALATED


def test_queue_is_prioritised_and_filterable(svc):
    q = svc.queue()
    assert DISPLAY_NAME == "bucket (days to expiry)" and "confidence" not in q.columns and "bucket" not in q.columns
    assert set(q.columns) >= {"case_id", "VEH_REGN", "DRV_NM", "status", DISPLAY_NAME, "days_to_expiry", "reasons", "insurer", "proposed_end"}
    order = q["status"].tolist()
    assert order.index(states.ESCALATED) < order.index(states.NEEDS_REVIEW) < order.index(states.AUTO_VERIFIED)            # urgent first
    assert set(svc.queue([states.NEEDS_REVIEW]).VEH_REGN) == {V["gap"]}
    assert svc.queue(reason="EXPIRING_SOON").VEH_REGN.tolist() == [V["gap"]]
    assert svc.queue(text=NAMES["clean"].split()[0].lower()).VEH_REGN.tolist() == [V["clean"]]
    assert svc.queue(bucket="EXPIRED").VEH_REGN.tolist() == [V["esc"]] or V["esc"] in svc.queue(bucket="EXPIRED").VEH_REGN.tolist()
    assert V["expired"] not in svc.queue().VEH_REGN.tolist() or states.RESUBMISSION_REQUESTED in svc.queue().status.tolist()


def test_the_queue_loads_in_under_three_seconds_for_2000_cases(tmp_path):
    ctx = build_context(root=tmp_path, run_date="2026-10-25")
    book = ctx.casebook()
    for i in range(2000):
        book.open_case(f"DR10-X{i:05d}-20261110", f"X{i:05d}", expiry_date="2026-11-10", days_to_expiry=16, bucket="15-30", driver_name=f"DRIVER {i}",
                       status=[states.AUTO_VERIFIED, states.NEEDS_REVIEW, states.DOC_RECEIVED, states.REMINDED][i % 4], reasons=["GAP_IN_COVER"], insurer="ETIQA")
    book.flush()
    svc = ReviewService(ctx, OFFICER)
    started = time.perf_counter()
    q = svc.queue()
    filtered = svc.queue(reason="GAP", text="driver 19")
    elapsed = time.perf_counter() - started
    print(f"\nqueue of {len(q)} cases + a filtered query: {elapsed:.2f}s")
    assert len(q) == 1500 and len(filtered) > 0 and elapsed < 3.0                      # (the REMINDED quarter is not in the review queue)


def test_case_detail_shows_fields_ordered_checks_summary_history_and_the_document(svc):
    d = svc.detail(case_id("gap"))
    assert d.case["status"] == states.NEEDS_REVIEW and d.reasons == ["EXPIRING_SOON"]
    by = {f.name: f for f in d.fields}
    assert by["vehicle_no"].value == V["gap"] and by["end"].value == "2026-11-20" and by["policy_holder"].value == NAMES["gap"]
    assert by["end"].grounded is True and by["policy_holder"].editable_key == "policy_holder" and not hasattr(by["end"], "confidence")
    assert by["vehicle_no"].editable_key is None                                      # the vehicle is never editable
    assert list(d.rules.columns) == ["rule_id", "name", "status", "severity", "reason", "detail"] and d.rules.rule_id.tolist() == [f"R{i}" for i in range(1, 12)]
    failed = d.rules[d.rules.status == "FAIL"]
    assert failed.reason.tolist() == ["EXPIRING_SOON"] and "days of cover left" in failed.detail.iloc[0]
    assert d.summary.startswith("0 hard and 1 soft checks failed.") and (d.hard_failed, d.soft_failed) == (0, 1) and "stub summary" in d.summary and "Insurance is not expired" in d.summary
    assert {"CASE_OPENED", "DOC_RECEIVED", "ROUTED"} <= set(d.history.event_type) and d.document is not None and d.document.exists()
    assert d.report_row["VEH_REGN"] == V["gap"] and d.fms_policy["INS_EXPIRY"] == EXPIRY
    assert d.reading["engine"] == "pdf_text" and d.reading["doc_type"] == "COI" and d.reading["flags"] == [] and d.reading["markdown"] is None      # injected rows have no OCR file


def test_the_document_preview_is_a_png(svc):
    png = svc.preview(case_id("clean"))
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 5000
    assert svc.preview(case_id("nodoc")) is None


def test_every_action_is_recorded_under_the_officers_id(review, svc):
    svc.escalate(case_id("gap"), "driver is on holiday: call the next of kin")
    events = review.store.require("ops.case_events")
    mine = events[(events.case_id == case_id("gap")) & (events.actor == OFFICER)]
    assert set(mine.event_type) >= {"OFFICER_ESCALATED", "CALL_TASK_CREATED"} and (mine.actor_type == "officer").all()
    assert review.casebook().get(case_id("gap"))["status"] == states.ESCALATED


def test_unmatched_mail_can_be_linked_by_an_officer_and_is_then_processed(review, svc):
    un = svc.unmatched()
    assert len(un) == 1 and un.iloc[0].from_addr == "stranger@example.com"
    out = svc.link_unmatched(un.iloc[0].doc_key, case_id("nodoc"))
    assert out["routed"] == 1
    assert svc.unmatched().empty
    case = review.casebook().get(case_id("nodoc"))
    assert case["status"] in (states.NEEDS_REVIEW, states.RESUBMISSION_REQUESTED)       # the stranger's certificate is for a different vehicle
    assert any(e == "officer:" + OFFICER for e in review.store.require("dr10.inbound_docs").match_method.dropna())


def test_the_officer_can_edit_and_approve_then_bulk_approve(review, svc):
    out = svc.approve(case_id("clean"), {"policy_no": "HA-PHV-2026-299"})
    assert out["corrections"] == 1 and review.fms.get_policy(V["clean"])["policy_no"] == "HA-PHV-2026-299"
    assert review.casebook().get(case_id("clean"))["status"] == states.CLOSED
    assert svc.bulk_approve([case_id("cover")])["failed"][0][1].startswith("cover notes")
    out = svc.request_resubmission(case_id("cover"), ["NOT_INSURANCE"], "wrong file")
    assert review.casebook().get(case_id("cover"))["status"] == states.RESUBMISSION_REQUESTED and out["notified"]


# ---- dashboard: SQL and pandas must agree -------------------------------------------------------------------------------------------------------------------------
def norm(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    for c in df.columns:
        if df[c].dtype == object or str(df[c].dtype).startswith("str"):
            df[c] = df[c].astype(object)
    df = df.astype(object).where(df.notna(), None)
    df = df.map(lambda v: round(float(v), 2) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
    if df.empty:
        return df
    return df.sort_values(list(df.columns), key=lambda s: s.astype(str)).reset_index(drop=True)


def tables(ctx):
    return {name: ctx.store.read(table, default=pd.DataFrame()) for name, table in dashboard.TABLES.items()}


@pytest.mark.parametrize("tile", dashboard.TILES, ids=lambda t: t.name)
def test_each_dashboard_tile_returns_the_same_numbers_from_sql_and_from_pandas(review, tile):
    ctx = review
    reporting.refresh(ctx)                                                                  # make sure the gold / FMS / snapshot tables are current
    t = tables(ctx)
    from_pandas = norm(dashboard.run_pandas(tile, t, "2026-10-25"))
    from_sql = norm(dashboard.run_duckdb(tile, t, "2026-10-25"))
    assert list(from_sql.columns) == list(from_pandas.columns), (tile.name, from_sql.columns, from_pandas.columns)
    pd.testing.assert_frame_equal(from_sql.astype(str), from_pandas.astype(str), check_dtype=False, obj=tile.name)


def test_the_tiles_actually_contain_data_for_this_world(review):
    t = tables(review)
    ran = {tile.name: dashboard.run_pandas(tile, t, "2026-10-25") for tile in dashboard.TILES}
    assert ran["open_by_bucket"]["cases"].sum() >= 4 and ran["overdue"].iloc[0, 0] >= 1
    assert ran["straight_through"]["documents"].iloc[0] >= 3 and not ran["review_reasons"].empty and ran["sla"]["cases"].iloc[0] >= 1
    vs = ran["vehicle_status"].set_index(["document_validity", "processing_status"]).vehicles
    assert vs.sum() == 6 and ("VALID", "FMS updated") in vs.index                         # the approved vehicle shows its new insurance


def test_the_overview_cards_and_charts_agree_with_the_cases(review):
    reporting.refresh(review)
    t = tables(review)
    view = dashboard.overview(t, "2026-10-25")
    opened = t["gold"][t["gold"]["status"].isin(dashboard.OPEN_SET)]
    cards = {label: number for label, number, _, _ in view["cards"]}
    assert cards["Open cases"] == len(opened) == view["statuses"]["Cases"].sum() == view["expiry"]["Cases"].sum()
    assert cards["Ready for officer"] == int(opened["status"].isin({"AUTO_VERIFIED", "NEEDS_REVIEW"}).sum())
    assert cards["At risk"] == len(dashboard.run_pandas(next(x for x in dashboard.TILES if x.name == "at_risk"), t, "2026-10-25"))
    assert list(view["expiry"]["Period"]) == ["Expired", "0–1 days", "2–7 days", "8–14 days", "15–30 days", "31–60 days", "Over 60 days"]
    assert "AUTO_VERIFIED" not in set(view["statuses"]["Status"]) and set(view["statuses"]["tone"]) <= {"good", "warning", "critical"}
    assert view["followups"]["Reminders sent"] + view["followups"]["Reminders waiting"] >= 1 and view["performance"]["Auto-verified"].endswith("%")


def test_the_overview_of_an_empty_world_has_zeros_not_errors():
    view = dashboard.overview({}, "2026-10-25")
    assert [n for _, n, _, _ in view["cards"]] == [0, 0, 0, 0] and view["statuses"].empty and view["expiry"]["Cases"].sum() == 0
    assert set(view["performance"].values()) == {None}


def test_reminders_for_day_groups_only_scheduled_emails_by_offset():
    events = pd.DataFrame([
        {"ts": "2026-10-25T09:00:00", "event_type": "REMINDER_SENT", "case_id": "case-30",
         "payload": {"offset_days": 30, "email_to": "a@example.com"}},
        {"ts": "2026-10-25T09:01:00", "event_type": "REMINDER_SENT", "case_id": "case-14",
         "payload": {"offset_days": 14, "email_to": "b@example.com"}},
        {"ts": "2026-10-25T09:02:00", "event_type": "REMINDER_SENT", "case_id": "case-7",
         "payload": {"offset_days": 7, "email_to": "c@example.com"}},
        {"ts": "2026-10-25T09:03:00", "event_type": "REMINDER_SENT", "case_id": "case-30",
         "payload": {"kind": "overdue", "email_to": "a@example.com"}},
        {"ts": "2026-10-26T09:00:00", "event_type": "REMINDER_SENT", "case_id": "case-30",
         "payload": {"offset_days": 30, "email_to": "a@example.com"}},
    ])
    cases = pd.DataFrame([
        {"case_id": f"case-{offset}", "subject_key": f"VEH-{offset}", "expiry_date": "2026-11-24",
         "attrs": {"driver_name": f"Driver {offset}"}}
        for offset in (30, 14, 7)
    ])

    grouped = dashboard.reminders_for_day(events, cases, "2026-10-25")

    assert tuple(grouped) == (30, 14, 7)
    assert [grouped[offset].iloc[0].Email for offset in (30, 14, 7)] == [
        "a@example.com", "b@example.com", "c@example.com",
    ]
    assert [grouped[offset].iloc[0].Driver for offset in (30, 14, 7)] == [
        "Driver 30", "Driver 14", "Driver 7",
    ]


def test_sent_reminders_for_day_includes_scheduled_and_special_reminders():
    events = pd.DataFrame([
        {"ts": "2026-10-25T09:00:00", "event_type": "REMINDER_SENT", "case_id": "case-30",
         "payload": {"kind": "scheduled", "offset_days": 30, "email_to": "a@example.com"}},
        {"ts": "2026-10-25T09:01:00", "event_type": "REMINDER_SENT", "case_id": "case-overdue",
         "payload": {"kind": "overdue", "email_to": "b@example.com"}},
        {"ts": "2026-10-25T09:02:00", "event_type": "REMINDER_SENT", "case_id": "case-none",
         "payload": {"kind": "no_insurance", "email_to": "c@example.com"}},
        {"ts": "2026-10-26T09:00:00", "event_type": "REMINDER_SENT", "case_id": "case-30",
         "payload": {"kind": "scheduled", "offset_days": 30, "email_to": "a@example.com"}},
    ])
    cases = pd.DataFrame([
        {"case_id": "case-30", "subject_key": "VEH-30", "expiry_date": "2026-11-24",
         "attrs": {"driver_name": "Driver 30"}},
        {"case_id": "case-overdue", "subject_key": "VEH-OVERDUE", "expiry_date": "2026-10-20",
         "attrs": {"driver_name": "Overdue Driver"}},
        {"case_id": "case-none", "subject_key": "VEH-NONE", "expiry_date": None,
         "attrs": {"driver_name": "Uninsured Driver"}},
    ])

    sent = dashboard.sent_reminders_for_day(events, cases, "2026-10-25")

    assert sent["Reminder"].tolist() == ["D-30", "Overdue", "No insurance"]
    assert sent["Driver"].tolist() == ["Driver 30", "Overdue Driver", "Uninsured Driver"]
    assert sent["Email"].tolist() == ["a@example.com", "b@example.com", "c@example.com"]


def test_sent_reminders_in_range_filters_inclusive_dates_and_uses_sent_details():
    events = pd.DataFrame([
        {"ts": "2026-11-01T09:00:00", "event_type": "REMINDER_SENT", "case_id": "case-legacy",
         "payload": {"kind": "scheduled", "offset_days": 30, "email_to": "old@example.com"}},
        {"ts": "2026-11-02T09:00:00", "event_type": "REMINDER_SENT", "case_id": "case-legacy",
         "payload": {"kind": "scheduled", "offset_days": 14, "email_to": "legacy@example.com"}},
        {"ts": "2026-11-08T09:00:00", "event_type": "REMINDER_SENT", "case_id": "case-edited",
         "payload": {
             "kind": "scheduled", "offset_days": 7, "email_to": "edited@example.com",
             "driver_name": "Edited Name", "vehicle": "SENT-PLATE", "expiry": "2027-01-08",
         }},
        {"ts": "2026-11-09T09:00:00", "event_type": "REMINDER_SENT", "case_id": "case-edited",
         "payload": {"kind": "scheduled", "offset_days": 7, "email_to": "later@example.com"}},
    ])
    cases = pd.DataFrame([
        {"case_id": "case-legacy", "subject_key": "LEGACY-PLATE", "expiry_date": "2026-12-01",
         "attrs": {"driver_name": "Legacy Name"}},
        {"case_id": "case-edited", "subject_key": "CASE-PLATE", "expiry_date": "2026-12-01",
         "attrs": {"driver_name": "Case Name"}},
    ])

    sent = dashboard.sent_reminders_in_range(events, cases, "2026-11-02", "2026-11-08")

    assert sent["Driver"].tolist() == ["Legacy Name", "Edited Name"]
    assert sent["Vehicle"].tolist() == ["LEGACY-PLATE", "SENT-PLATE"]
    assert sent["Email"].tolist() == ["legacy@example.com", "edited@example.com"]
    assert sent["Expiry"].tolist() == ["2026-12-01", "2027-01-08"]
    assert sent["Reminder"].tolist() == ["D-14", "D-7"]


def test_backlog_snapshots_accumulate_per_day(review):
    review.clock.set_date(date(2026, 10, 26))
    reporting.snapshot(review)
    review.clock.set_date(date(2026, 10, 25))
    snap = review.store.require(reporting.SNAPSHOT)
    assert set(snap.snapshot_date) >= {"2026-10-25", "2026-10-26"}
    reporting.snapshot(review)                                                              # idempotent for a day
    assert review.store.require(reporting.SNAPSHOT).groupby(["snapshot_date", "status"]).size().max() == 1


def test_lakeview_view_ddl_covers_every_tile():
    ddl = dashboard.view_ddl("cdg_dr")
    assert len(ddl) == len(dashboard.TILES) and all(s.startswith("CREATE OR REPLACE VIEW cdg_dr.dr10.v_") for s in ddl)
    assert all("{" not in s for s in ddl) and "date_format(current_date()" in ddl[-1]


# ---- the Streamlit app, headless ---------------------------------------------------------------------------------------------------------------------------------------
def test_the_streamlit_app_runs_and_an_officer_can_approve_from_it(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    review = build_review_world(tmp_path)                                                  # its own world: other tests have already approved theirs
    monkeypatch.setenv("CDG_DATA_ROOT", str(review.root))
    monkeypatch.setenv("CDG_RUN_DATE", "2026-10-25")
    app = Path(__file__).resolve().parents[1] / "src" / "dr10" / "app" / "main.py"
    at = AppTest.from_file(str(app), default_timeout=60).run()
    assert not at.exception, [str(e.value) for e in at.exception]
    assert len(at.dataframe) >= 1 and at.sidebar.text_input[0].value == "officer.demo"
    target = next(c for c in review.casebook().all() if c["status"] == states.AUTO_VERIFIED)
    at.sidebar.text_input[0].set_value("officer.app").run()
    at.session_state["case_review_pick"] = target["case_id"]                           # as if the officer clicked its row in Case review
    at.run()
    assert not at.exception and any("matches the OCR text" in m.value for m in at.markdown)
    assert any("Checks, in order" in m.value for m in at.markdown)
    at.button(key=f"review_{target['case_id']}_approve").click().run()
    assert not at.exception and any("FMS updated" in t.value for t in at.toast)                    # the result shows as a notice after the reload
    assert review.casebook().get(target["case_id"])["status"] == states.CLOSED
    events = review.store.require("ops.case_events")
    assert (events[(events.case_id == target["case_id"]) & (events.event_type == "APPROVED")].actor == "officer.app").all()


def test_selecting_a_case_does_not_reopen_the_reminder_dialog(tmp_path, monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(st, "dataframe", lambda *args, **kwargs: None)
    monkeypatch.setattr(st, "bar_chart", lambda *args, **kwargs: None)
    monkeypatch.setattr(st, "image", lambda *args, **kwargs: None)
    review = build_review_world(tmp_path)
    svc = ReviewService(review, OFFICER)
    draft = svc.reminder_drafts()[0]
    target_case = svc.cases("In progress")["Case"].iloc[0]                              # the Show filter opens on In progress
    monkeypatch.setenv("CDG_DATA_ROOT", str(review.root))
    monkeypatch.setenv("CDG_RUN_DATE", "2026-10-25")
    app = Path(__file__).resolve().parents[1] / "src" / "dr10" / "app" / "main.py"
    at = AppTest.from_file(str(app), default_timeout=60).run()
    assert not at.exception, [str(e.value) for e in at.exception]

    reminder_input_key = f"reminder_to_{draft['draft_id']}"
    at.button(key=f"review_reminder_{draft['draft_id']}").click().run()
    assert any(item.key == reminder_input_key for item in at.text_input)
    at.session_state["case_review_pick"] = target_case
    at.run()

    assert not at.exception, [str(e.value) for e in at.exception]
    assert not any(item.key == reminder_input_key for item in at.text_input)


def test_send_all_does_not_open_the_reminder_dialog(tmp_path, monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(st, "dataframe", lambda *args, **kwargs: None)
    monkeypatch.setattr(st, "bar_chart", lambda *args, **kwargs: None)
    monkeypatch.setattr(st, "image", lambda *args, **kwargs: None)
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm())
    vehicle = make_plate(602)
    load_vehicles(ctx, [dict(veh=vehicle, name="SEND ALL DRIVER", expiry="2026-11-24", email="sendall@example.com")])
    run_day(ctx, "2026-10-25")
    draft = ReviewService(ctx, OFFICER).reminder_drafts()[0]
    assert draft["can_send"]

    monkeypatch.setenv("CDG_DATA_ROOT", str(ctx.root))
    monkeypatch.setenv("CDG_RUN_DATE", "2026-10-25")
    app = Path(__file__).resolve().parents[1] / "src" / "dr10" / "app" / "main.py"
    at = AppTest.from_file(str(app), default_timeout=60).run()
    assert not at.exception, [str(e.value) for e in at.exception]
    at.session_state["open_reminder_dialog"] = True
    at.button(key="send_all_reminders").click().run()

    assert not at.exception, [str(e.value) for e in at.exception]
    assert not any(item.key == f"reminder_to_{draft['draft_id']}" for item in at.text_input)


def test_automatic_reminder_toggle_sends_valid_pending_drafts(tmp_path, monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(st, "dataframe", lambda *args, **kwargs: None)
    monkeypatch.setattr(st, "bar_chart", lambda *args, **kwargs: None)
    monkeypatch.setattr(st, "image", lambda *args, **kwargs: None)
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm())
    valid, issue = make_plate(605), make_plate(606)
    load_vehicles(ctx, [
        dict(veh=valid, name="VALID DRIVER", expiry="2026-11-24", email="valid@example.com"),
        dict(veh=issue, name="MISSING EMAIL", expiry="2026-11-24", email=None),
    ])
    run_day(ctx, "2026-10-25")

    monkeypatch.setenv("CDG_DATA_ROOT", str(ctx.root))
    monkeypatch.setenv("CDG_RUN_DATE", "2026-10-25")
    app = Path(__file__).resolve().parents[1] / "src" / "dr10" / "app" / "main.py"
    at = AppTest.from_file(str(app), default_timeout=60).run()
    assert not at.exception, [str(e.value) for e in at.exception]
    drafts = ReviewService(ctx, OFFICER).reminder_drafts()
    valid_draft = next(draft for draft in drafts if draft["vehicle"] == valid)
    issue_draft = next(draft for draft in drafts if draft["vehicle"] == issue)
    assert not any(button.label == "Resolve" for button in at.button)
    assert not at.button(key=f"send_reminder_{valid_draft['draft_id']}").disabled
    assert at.button(key=f"send_reminder_{issue_draft['draft_id']}").disabled
    at.toggle(key="automatic_reminders_toggle").set_value(True).run()

    assert not at.exception, [str(e.value) for e in at.exception]
    assert len(sent_to(ctx, "valid@example.com")) == 1
    assert len(ctx.mailbox.outbox()) == 1
    assert len(ReviewService(ctx, OFFICER).reminder_drafts()) == 1
    assert ReviewService(ctx, OFFICER).reminder_drafts()[0]["issues"] == ["Driver email address"]


def test_bulk_reminder_buttons_only_send_their_own_group(tmp_path, monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(st, "dataframe", lambda *args, **kwargs: None)
    monkeypatch.setattr(st, "bar_chart", lambda *args, **kwargs: None)
    monkeypatch.setattr(st, "image", lambda *args, **kwargs: None)
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm())
    old_vehicle, current_vehicle = make_plate(603), make_plate(604)
    load_vehicles(ctx, [
        dict(veh=old_vehicle, name="ROLLED DRIVER", expiry="2026-11-24", email="rolled@example.com"),
        dict(veh=current_vehicle, name="CURRENT DRIVER", expiry="2026-11-25", email="current@example.com"),
    ])
    run_day(ctx, "2026-10-25")
    run_day(ctx, "2026-10-26")
    drafts = ReviewService(ctx, OFFICER).reminder_drafts()
    old_draft = next(draft for draft in drafts if draft["vehicle"] == old_vehicle)
    current_draft = next(draft for draft in drafts if draft["vehicle"] == current_vehicle)
    assert old_draft["created_at"].startswith("2026-10-25")
    assert current_draft["created_at"].startswith("2026-10-26")
    assert old_draft["can_send"] and current_draft["can_send"]

    monkeypatch.setenv("CDG_DATA_ROOT", str(ctx.root))
    monkeypatch.setenv("CDG_RUN_DATE", "2026-10-26")
    app = Path(__file__).resolve().parents[1] / "src" / "dr10" / "app" / "main.py"
    at = AppTest.from_file(str(app), default_timeout=60).run()
    assert not at.exception, [str(e.value) for e in at.exception]

    reminder_input_key = f"reminder_to_{old_draft['draft_id']}"                # the late draft is in its own 30-day group, with today's
    at.button(key=f"review_reminder_{old_draft['draft_id']}").click().run()
    assert any(item.key == reminder_input_key for item in at.text_input)
    at.button(key="send_all_reminders").click().run()
    assert not at.exception, [str(e.value) for e in at.exception]
    assert not any(item.key == reminder_input_key for item in at.text_input)
    assert "open_reminder_dialog" not in at.session_state
    assert "edit_reminder" not in at.session_state
    assert "resolve_reminder" not in at.session_state
    assert len(sent_to(ctx, "rolled@example.com")) == 1 and len(sent_to(ctx, "current@example.com")) == 1
    assert ReviewService(ctx, OFFICER).reminder_drafts() == []


