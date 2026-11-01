from datetime import date, timedelta

from dr10 import states, tokens
from helpers import load_vehicles, make_plate, run_day, sent_to

VEH = make_plate(1)


def days(start: str, n: int):
    d = date.fromisoformat(start)
    return [(d + timedelta(days=i)).isoformat() for i in range(n)]


def test_scheduled_reminders_go_out_exactly_on_day_30_21_and_14(ctx):
    expiry = "2026-12-31"
    load_vehicles(ctx, [dict(veh=VEH, expiry=expiry, email="ann@example.com")])
    send_days = []
    for day in days("2026-11-20", 40):                                   # 41 days to expiry ... 2 days to expiry
        before = len(sent_to(ctx, "ann@example.com"))
        run_day(ctx, day)
        if len(sent_to(ctx, "ann@example.com")) > before:
            send_days.append(day)
    assert send_days == ["2026-12-01", "2026-12-10", "2026-12-17"]       # 30, 21, 14 days before 2026-12-31
    subjects = [m.subject for m in sent_to(ctx, "ann@example.com")]
    case = tokens.case_id(VEH, expiry)
    assert all(f"[{case}]" in s for s in subjects) and "expires in 30 days" in sent_to(ctx, "ann@example.com")[0].body
    events = ctx.store.require("ops.case_events")
    call = events[events.event_type == "CALL_TASK_CREATED"]                 # no SMS, no automated call: at 7 days the officer is reminded to phone
    assert len(call) == 1 and call.iloc[0].ts.startswith("2026-12-24") and "no document with 7 days left" in call.iloc[0].reason
    assert ctx.casebook().get(case)["status"] == states.ESCALATED and ctx.casebook().get(case)["next_action"] == "CALL"


def test_late_discovery_sends_only_the_most_advanced_step_and_never_the_skipped_ones(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-12-31")])
    run_day(ctx, "2026-12-13")                                           # first seen at 18 days: reminder_2 (21) is due, reminder_1 is stale
    run_day(ctx, "2026-12-14")
    run_day(ctx, "2026-12-15")
    assert len(ctx.mailbox.outbox()) == 1
    run_day(ctx, "2026-12-17")                                           # 14 days: reminder_3
    assert len(ctx.mailbox.outbox()) == 2
    events = ctx.store.require("ops.case_events")
    assert (events.event_type == "REMINDER_SKIPPED").sum() == 1


def test_running_the_job_twice_on_the_same_day_sends_nothing_extra(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-12-10")])
    run_day(ctx, "2026-12-01")
    n = len(ctx.mailbox.outbox())
    from dr10.ingestion import reminders
    reminders.run_reminders(ctx)
    reminders.run_reminders(ctx)
    assert len(ctx.mailbox.outbox()) == n == 1


def test_overdue_vehicle_gets_email_call_task_and_weekly_repeats(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-10-20", email="bob@example.com", mobile="91112222")])
    counts = run_day(ctx, "2026-10-25")
    assert counts["overdue"] == 1 and counts["call_tasks"] == 1
    assert len(sent_to(ctx, "bob@example.com")) == 1 and "URGENT" in sent_to(ctx, "bob@example.com")[0].subject
    assert not hasattr(ctx, "sms")
    case = ctx.casebook().get(tokens.case_id(VEH, "2026-10-20"))
    assert case["status"] == states.ESCALATED and case["next_action"] == "CALL"
    for day in days("2026-10-26", 5):                                    # nothing for the next 5 days
        run_day(ctx, day)
    assert len(sent_to(ctx, "bob@example.com")) == 1
    run_day(ctx, "2026-11-01")                                           # 7 days after the first reminder
    assert len(sent_to(ctx, "bob@example.com")) == 2
    assert (ctx.store.require("ops.case_events").event_type == "CALL_TASK_CREATED").sum() == 1   # one task, not one per reminder


def test_vehicle_with_no_insurance_on_record_is_asked_for_a_first_certificate(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry=None, email="cy@example.com")])
    counts = run_day(ctx, "2026-10-25")
    assert counts["no_insurance"] == 1
    assert "no insurance details on record" in sent_to(ctx, "cy@example.com")[0].body
    assert ctx.casebook().get(tokens.case_id(VEH, None))["case_id"].endswith("-NEW")


def test_drivers_without_an_email_are_put_on_the_call_list_instead_of_being_texted(ctx):
    load_vehicles(ctx, [dict(veh=VEH, expiry="2026-12-01", email=None, mobile="93334444")])
    counts = run_day(ctx, "2026-11-10")
    assert ctx.mailbox.outbox() == [] and counts["call_tasks"] == 1
    case = ctx.casebook().get(tokens.case_id(VEH, "2026-12-01"))
    assert case["status"] == states.ESCALATED and case["next_action"] == "CALL" and "NO_EMAIL" in case["exception_codes"]
    events = ctx.store.require("ops.case_events")
    assert (events.event_type == "REMINDER_FAILED").sum() == 1 and (events.event_type == "CALL_TASK_CREATED").sum() == 1
    run_day(ctx, "2026-11-11")
    assert (ctx.store.require("ops.case_events").event_type == "CALL_TASK_CREATED").sum() == 1            # one task, not one per day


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
    parsed = [tokens.parse_token(m.subject)[0] for m in ctx.mailbox.outbox()]
    assert len(parsed) == len(set(parsed)) == 6
