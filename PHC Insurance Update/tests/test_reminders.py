import json
from datetime import date, timedelta

import pytest

from dr10 import states, tokens
from dr10.app.service import ReviewService
from helpers import load_vehicles, make_plate, run_day, sent_to

VEH = make_plate(1)


def days(start: str, n: int):
    d = date.fromisoformat(start)
    return [(d + timedelta(days=i)).isoformat() for i in range(n)]


def test_scheduled_reminder_drafts_are_sent_only_after_officer_action(ctx):
    expiry = "2026-12-31"
    load_vehicles(ctx, [dict(veh=VEH, expiry=expiry, email="ann@example.com")])
    send_days = []
    for day in days("2026-11-20", 40):                                   # 41 days to expiry ... 2 days to expiry
        before = len(sent_to(ctx, "ann@example.com"))
        run_day(ctx, day)
        assert len(sent_to(ctx, "ann@example.com")) == before             # daily jobs only create drafts
        drafts = ReviewService(ctx, "officer.test").reminder_drafts()
        if drafts:
            ReviewService(ctx, "officer.test").send_reminder(drafts[0]["draft_id"])
        if len(sent_to(ctx, "ann@example.com")) > before:
            send_days.append(day)
    assert send_days == ["2026-12-01", "2026-12-17", "2026-12-24"]       # 30, 14, 7 days before 2026-12-31
    subjects = [m.subject for m in sent_to(ctx, "ann@example.com")]
    case = tokens.case_id(VEH, expiry)
    assert all(f"[{case}]" in s for s in subjects) and "expires in 30 days" in sent_to(ctx, "ann@example.com")[0].body
    events = ctx.store.require("ops.case_events")
    scheduled = events[events.event_type == "REMINDER_SENT"]
    assert [json.loads(payload)["offset_days"] for payload in scheduled.payload] == [30, 14, 7]
    assert all(json.loads(payload)["email_to"] == "ann@example.com" for payload in scheduled.payload)
    call = events[events.event_type == "CALL_TASK_CREATED"]                 # no SMS, no automated call: at 7 days the officer is reminded to phone
    assert len(call) == 1 and call.iloc[0].ts.startswith("2026-12-24") and "no document with 7 days left" in call.iloc[0].reason
    assert ctx.casebook().get(case)["status"] == states.ESCALATED and ctx.casebook().get(case)["next_action"] == "CALL"


def test_late_discovery_keeps_only_the_most_advanced_draft_and_skips_stale_steps(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-12-31")])
    run_day(ctx, "2026-12-18")                                           # first seen at 13 days: D-14 is due, D-30 is stale
    run_day(ctx, "2026-12-19")
    run_day(ctx, "2026-12-20")
    assert ctx.mailbox.outbox() == []
    run_day(ctx, "2026-12-24")                                           # the D-7 email is due
    drafts = ReviewService(ctx, "officer.test").reminder_drafts()
    assert len(drafts) == 1 and drafts[0]["offset_days"] == 7             # stale D-14 draft was superseded
    assert ctx.mailbox.outbox() == []
    events = ctx.store.require("ops.case_events")
    assert (events.event_type == "REMINDER_SKIPPED").sum() == 1
    assert (events.event_type == "REMINDER_DRAFT_SUPERSEDED").sum() == 1


def test_running_the_job_twice_on_the_same_day_does_not_duplicate_a_draft(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-12-10")])
    run_day(ctx, "2026-12-01")
    service = ReviewService(ctx, "officer.test")
    drafts = service.reminder_drafts()
    assert len(ctx.mailbox.outbox()) == 0 and len(drafts) == 1
    from dr10.ingestion import reminders
    reminders.run_reminders(ctx)
    reminders.run_reminders(ctx)
    assert len(ctx.mailbox.outbox()) == 0 and len(service.reminder_drafts()) == 1
    service.send_reminder(drafts[0]["draft_id"])
    with pytest.raises(ValueError, match="no longer pending"):
        service.send_reminder(drafts[0]["draft_id"])
    assert len(ctx.mailbox.outbox()) == 1


def test_pending_rollover_identifies_drafts_created_before_today():
    from dr10.ingestion.reminders import is_pending_rollover

    draft = {"created_at": "2026-10-25T09:00:00"}
    assert is_pending_rollover(draft, date(2026, 10, 26))
    assert not is_pending_rollover(draft, date(2026, 10, 25))
    assert not is_pending_rollover({"created_at": None}, date(2026, 10, 26))


def test_overdue_insurance_is_not_reminded_and_still_creates_a_call_task(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-10-20", email="bob@example.com", mobile="91112222")])
    counts = run_day(ctx, "2026-10-25")
    assert counts["overdue"] == 0 and counts["call_tasks"] == 1
    service = ReviewService(ctx, "officer.test")
    assert service.reminder_drafts() == [] and sent_to(ctx, "bob@example.com") == []
    assert not hasattr(ctx, "sms")
    case = ctx.casebook().get(tokens.case_id(VEH, "2026-10-20"))
    assert case["status"] == states.ESCALATED and case["next_action"] == "CALL"
    for day in days("2026-10-26", 8):
        run_day(ctx, day)
    assert service.reminder_drafts() == [] and sent_to(ctx, "bob@example.com") == []
    assert (ctx.store.require("ops.case_events").event_type == "CALL_TASK_CREATED").sum() == 1   # one task, not one per reminder


def test_vehicle_without_identifiable_insurance_gets_no_reminder(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry=None, email="cy@example.com")])
    counts = run_day(ctx, "2026-10-25")
    assert counts["no_insurance"] == 0 and counts["call_tasks"] == 1
    service = ReviewService(ctx, "officer.test")
    assert len(sent_to(ctx, "cy@example.com")) == 0
    assert service.reminder_drafts() == []
    case = ctx.casebook().get(tokens.case_id(VEH, None))
    assert case["case_id"].endswith("-NEW") and case["status"] == states.ESCALATED


def test_legacy_overdue_draft_cannot_be_sent(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-10-20", email="bob@example.com")])
    run_day(ctx, "2026-10-25")
    case = ctx.casebook().get(tokens.case_id(VEH, "2026-10-20"))
    ctx.casebook().record_event(case["case_id"], "REMINDER_DRAFTED", payload={
        "draft_id": "legacy-overdue-draft", "kind": "overdue", "offset_days": None,
        "email_to": "bob@example.com", "driver_name": "BOB DRIVER", "vehicle": VEH,
        "expiry": "2026-10-20", "subject": "Legacy overdue reminder", "body": "Legacy message",
    })
    ctx.casebook().flush()

    service = ReviewService(ctx, "officer.test")
    assert service.reminder_drafts() == []
    with pytest.raises(ValueError, match="no longer pending"):
        service.send_reminder("legacy-overdue-draft")
    assert sent_to(ctx, "bob@example.com") == []


def test_scheduled_draft_cannot_be_sent_after_its_insurance_expires(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-12-01", email="ann@example.com")])
    run_day(ctx, "2026-11-24")
    service = ReviewService(ctx, "officer.test")
    draft = service.reminder_drafts()[0]
    assert draft["offset_days"] == 7 and draft["can_send"]

    ctx.clock.set_date(date(2026, 12, 2))
    assert not service.reminder_drafts()[0]["can_send"]
    with pytest.raises(ValueError, match="no longer due"):
        service.send_reminder(draft["draft_id"])
    assert sent_to(ctx, "ann@example.com") == []


def test_drivers_without_an_email_are_put_on_the_call_list_instead_of_being_texted(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-12-01", email=None, mobile="93334444")])
    counts = run_day(ctx, "2026-11-17")
    assert ctx.mailbox.outbox() == [] and counts["call_tasks"] == 1
    case = ctx.casebook().get(tokens.case_id(VEH, "2026-12-01"))
    assert case["status"] == states.ESCALATED and case["next_action"] == "CALL" and "NO_EMAIL" in case["exception_codes"]
    events = ctx.store.require("ops.case_events")
    draft = ReviewService(ctx, "officer.test").reminder_drafts()[0]
    assert draft["issues"] == ["Driver email address"]
    assert (events.event_type == "REMINDER_DRAFTED").sum() == 1 and (events.event_type == "CALL_TASK_CREATED").sum() == 1
    run_day(ctx, "2026-11-18")
    assert (ctx.store.require("ops.case_events").event_type == "CALL_TASK_CREATED").sum() == 1            # one task, not one per day


def test_reminder_issue_can_be_resolved_by_editing_the_draft(ctx):
    load_vehicles(ctx, [dict(veh=VEH, name="CASEY TEST", expiry="2026-12-01", email=None)])
    run_day(ctx, "2026-11-24")
    service = ReviewService(ctx, "officer.test")
    draft = service.reminder_drafts()[0]
    assert draft["issues"] == ["Driver email address"]

    updated = service.update_reminder_draft(draft["draft_id"], {
        "email_to": "casey@example.com",
        "subject": "Updated insurance reminder",
        "body": "Hello Casey, please send your insurance certificate.",
    })
    assert updated["issues"] == [] and updated["subject"] == "Updated insurance reminder"
    service.send_reminder(draft["draft_id"])
    sent = sent_to(ctx, "casey@example.com")
    assert len(sent) == 1 and sent[0].subject == "Updated insurance reminder"
    assert sent[0].body.strip() == "Hello Casey, please send your insurance certificate."


def test_send_all_skips_reminders_with_issues(ctx):
    good, missing_email = make_plate(801), make_plate(802)
    load_vehicles(ctx, [
        dict(veh=good, name="GOOD DRIVER", expiry="2026-12-01", email="good@example.com"),
        dict(veh=missing_email, name="NO EMAIL DRIVER", expiry="2026-12-01", email=None),
    ])
    run_day(ctx, "2026-11-24")
    service = ReviewService(ctx, "officer.test")
    result = service.send_all_reminders()

    assert result == {"sent": 1, "skipped_issues": 1, "skipped_ineligible": 0, "failed": []}
    assert [message.to_addrs for message in ctx.mailbox.outbox()] == [["good@example.com"]]
    remaining = service.reminder_drafts()
    assert len(remaining) == 1 and remaining[0]["issues"] == ["Driver email address"]


def test_enabling_automatic_reminders_sends_valid_pending_drafts_only(ctx):
    good, missing_email = make_plate(803), make_plate(804)
    load_vehicles(ctx, [
        dict(veh=good, name="GOOD DRIVER", expiry="2026-12-01", email="good@example.com"),
        dict(veh=missing_email, name="NO EMAIL DRIVER", expiry="2026-12-01", email=None),
    ])
    run_day(ctx, "2026-11-01")
    service = ReviewService(ctx, "officer.test")
    assert len(service.reminder_drafts()) == 2 and ctx.mailbox.outbox() == []

    result = service.set_automatic_reminders(True)

    assert service.automatic_reminders_enabled()
    assert result == {"sent": 1, "skipped_issues": 1, "skipped_ineligible": 0, "failed": []}
    assert [message.to_addrs for message in ctx.mailbox.outbox()] == [["good@example.com"]]
    pending = service.reminder_drafts()
    assert len(pending) == 1 and pending[0]["vehicle"] == missing_email
    assert pending[0]["issues"] == ["Driver email address"]


def test_enabled_automatic_reminders_send_d30_d14_and_d7_during_daily_runs(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-12-31", email="ann@example.com")])
    service = ReviewService(ctx, "officer.test")
    assert service.set_automatic_reminders(True) == {
        "sent": 0, "skipped_issues": 0, "skipped_ineligible": 0, "failed": [],
    }

    for day in ("2026-12-01", "2026-12-17", "2026-12-24"):
        run_day(ctx, day)

    messages = sent_to(ctx, "ann@example.com")
    assert len(messages) == 3
    events = ctx.store.require("ops.case_events")
    sent = events[events.event_type == "REMINDER_SENT"]
    assert [json.loads(payload)["offset_days"] for payload in sent.payload] == [30, 14, 7]
    assert service.reminder_drafts() == []


def test_draft_issue_detection_covers_missing_email_name_vehicle_and_expiry(ctx):
    from dr10.ingestion.reminders import _draft

    case = {
        "case_id": "DR10-TEST-20261201", "subject_key": None, "expiry_date": None, "days_to_expiry": 14,
        "attrs": {"driver_name": None}, "exception_codes": [],
    }
    draft = _draft(ctx, case, "reminder", {}, "rem:DR10-TEST-20261201:reminder_2", "scheduled", 14)
    assert draft["issues"] == ["Driver email address", "Driver name", "VEH_REGN", "Insurance expiry date"]
    assert draft["email_to"] == "" and "unknown vehicle" in draft["body"]


def test_nothing_is_sent_after_a_case_is_closed_or_superseded(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-12-10")])
    run_day(ctx, "2026-11-10")
    book = ctx.casebook()
    cid = tokens.case_id(VEH, "2026-12-10")
    book.transition(cid, states.DOC_RECEIVED)
    book.transition(cid, states.AUTO_VERIFIED)
    book.transition(cid, states.FMS_UPDATED)
    book.transition(cid, states.CLOSED)
    book.flush()
    n = len(ctx.mailbox.outbox())
    for day in days("2026-11-20", 25):
        ctx.clock.set_date(date.fromisoformat(day))
        from dr10.ingestion import reminders
        reminders.run_reminders(ctx)
    assert len(ctx.mailbox.outbox()) == n


def test_tokens_are_unique_per_case(ctx):
    plates = [make_plate(n) for n in range(10, 16)]
    load_vehicles(ctx, [dict(veh=p, expiry="2026-12-01", email=f"d{i}@example.com") for i, p in enumerate(plates)])
    run_day(ctx, "2026-11-10")
    service = ReviewService(ctx, "officer.test")
    for draft in service.reminder_drafts():
        service.send_reminder(draft["draft_id"])
    parsed = [tokens.parse_token(m.subject)[0] for m in ctx.mailbox.outbox()]
    assert len(parsed) == len(set(parsed)) == 6


def test_a_reminder_that_cannot_be_sent_never_stops_the_daily_run(ctx):
    from dr10 import pipeline
    plates = [make_plate(n) for n in (40, 41, 42)]
    load_vehicles(ctx, [dict(veh=p, expiry="2026-11-20", email=e) for p, e in zip(plates, ("a@example.com", "broken@example.com", "c@example.com"))])
    ctx.clock.set_date(date(2026, 11, 1))
    ReviewService(ctx, "officer.test").set_automatic_reminders(True)
    real = ctx.mailbox.send

    def flaky(message):
        if "broken@example.com" in message.to_addrs:
            raise ConnectionError("SMTP 451: temporary failure")
        return real(message)

    ctx.mailbox.send = flaky
    out = pipeline.run_daily(ctx)                                        # must not raise
    assert "4_reporting" in out and out["2_reminders"]["auto_sent"] == 2 and out["2_reminders"]["auto_failed"] == 1
    assert sorted(a for m in ctx.mailbox.outbox() for a in m.to_addrs) == ["a@example.com", "c@example.com"]   # the one after the failure too
    pending = ReviewService(ctx, "officer.test").reminder_drafts()
    assert [d["email_to"] for d in pending] == ["broken@example.com"]    # kept, so it is tried again
    events = ctx.store.require("ops.case_events")
    failed = events[events.event_type == "REMINDER_SEND_FAILED"]
    assert len(failed) == 1 and "SMTP 451" in failed.reason.iloc[0]

    ctx.mailbox.send = real                                              # the mail server is back: the next run delivers it
    ctx.clock.set_date(date(2026, 11, 2))
    assert pipeline.run_daily(ctx)["2_reminders"]["auto_sent"] == 1 and sent_to(ctx, "broken@example.com")
