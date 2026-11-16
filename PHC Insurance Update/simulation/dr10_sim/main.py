"""The scenario runner: weeks of the department <-> driver email exchange, replayed day by day on the simulated clock.

    new_scenario(build, start, seed=7, test_pack=False) -> ctx
                     clear DR-10, load the mock FMS (+ the nine test documents if test_pack), open the cases; `build` makes a context
                     (called again after the clear, which deletes the mock FMS and mailbox the old context points at)
    run(ctx, days, officers=True)
                     carry on from the day after the last simulated day (the demo: one day per command)
        each day     09:00 daily run (FMS query, reminders, read mail, OCR, LLM, checks, route)
                     12:00 drivers read what was sent to them and send the replies that are due (read by tomorrow's daily run)
                     16:00 officers work the queue (unless officers=False: then a person does it in the app)
                     17:00 weekly follow-up on Mondays
    report(ctx)      how the cases ended, the emails each way, how the generated documents were routed against what they should get,
                     false accepts (a faulty document AUTO_VERIFIED: must be 0) and compliance gaps

Build the context with `llm=TruthReader(root)` for long runs (no tokens) or the real client for a live demo.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from cdg_common.dates import parse_any

from dr10 import pipeline, states
from dr10.context import Context
from dr10.ingestion.mail_ingest import BRONZE_DOCS
from dr10.validate_insurance.main import ROUTES

from .drivers import DriverSim, reaction
from .officers import work_queue
from .state import ScenarioState


def new_scenario(build: Callable[[], Context], start: str | date, seed: int = 7, test_pack: bool = False,
                 auto_reminders: bool = True, unmatched_examples: bool = False) -> Context:
    """auto_reminders: switch on automatic sending (the Reminders tab toggle), so simulated drivers receive their reminders;
    with it off, reminders stay drafts until someone sends them from the app."""
    from dr10.ingestion.reminders import set_automatic_reminders
    from dr10.synthesise_mock_data.main import load_mock_fms, load_test_documents, seed_cases
    pipeline.clear(build())
    ctx = build()
    ctx.clock.set_date(parse_any(start), 8)
    load_mock_fms(ctx, reset=True)
    if test_pack:
        load_test_documents(ctx)
    set_automatic_reminders(ctx, auto_reminders, "sim")
    seed_cases(ctx)
    state = ScenarioState(ctx.root, ctx.config.get("sim.folder", "sim"))
    state.data["seed"], state.data["last_day"] = seed, (parse_any(start) - timedelta(days=1)).isoformat()
    if unmatched_examples:
        deliver_unmatched_examples(ctx, state)
    state.save()
    return ctx


def deliver_unmatched_examples(ctx: Context, state: ScenarioState) -> int:
    """Three driver emails no case can be found for, so the Unmatched mail tab has work in it: a blurry photo from an unknown address,
    a question with no attachment, and a renewal from a driver whose cover runs out in more than 90 days (no case is open yet)."""
    import random

    from cdg_common.adapters import Attachment, EmailMessage
    from dr10.synthesise_mock_data.test_documents import TEST_DOCUMENTS

    from .documents import make_spec, render
    rng, today = random.Random(f"unmatched-{state.data.get('seed')}"), ctx.run_date
    at = f"{today.isoformat()}T{{}}:00"
    blurry = next(d for d in TEST_DOCUMENTS if d.file == "Small_Blurry.png")
    mail = [EmailMessage("", "kopi.uncle88@example.com", [], "insurance", "Hi, here is my insurance. Thank you", at.format("10:12"),
                         [Attachment("IMG_2041.png", "image/png", Path(blurry.path).read_bytes())]),
            EmailMessage("", "ahmad.drives@example.com", [], "Question about my insurance",
                         "Hello, when do I need to send my new insurance? My car is the white Toyota. Thanks", at.format("11:40"))]
    records = ctx.fms.export_insurance_records()
    later = records[pd.to_datetime(records["INS_EXPIRY"], errors="coerce") > pd.Timestamp(today + timedelta(days=120))].sort_values("VEH_REGN")
    if len(later):
        far = later.iloc[0]
        spec = make_spec(rng, state.next_doc_id(), far["VEH_REGN"], far.get("policy_holder") or far.get("DRV_NM") or "DRIVER", far.get("insurer"),
                         far["INS_EXPIRY"], today, photo_rate=0.0)
        state.documents[spec.filename] = spec.to_dict() | {"case_id": None, "sent_on": today.isoformat()}
        mail.append(EmailMessage("", "renewed.early@example.com", [], "Renewed insurance", "Hi, I renewed my insurance early, please update. Thanks",
                                 at.format("15:05"), [Attachment(spec.filename, spec.content_type, render(spec, rng))]))
    for message in mail:
        ctx.mailbox.deliver(message)
    return len(mail)


def run_day(ctx: Context, state: ScenarioState, day: date, officers: bool = True, review_examples: bool = False) -> dict[str, Any]:
    clock = ctx.clock
    out: dict[str, Any] = {"day": day.isoformat()}
    clock.set_date(day, 9)
    daily = pipeline.run_daily(ctx)
    out["routed"] = {k: v for k, v in daily["3_route"].items() if k in states.ROUTES and v}
    clock.set_date(day, 12)
    out["drivers"] = DriverSim(ctx, state, state.data["seed"]).step(day)
    if review_examples:                                            # documents for an officer to judge, waiting in tomorrow's queue
        out["review_examples"] = len(DriverSim(ctx, state, state.data["seed"]).send_review_example(day))
    if officers:
        clock.set_date(day, 16)
        out["officers"] = {k: v for k, v in work_queue(ctx, state).items() if v}
    if day.weekday() == 0:
        clock.set_date(day, 17)
        out["weekly"] = {"compliance_gaps": pipeline.run_weekly(ctx)["compliance_gaps"]}
    state.data["last_day"] = day.isoformat()
    state.save()
    return out


def run(ctx: Context, days: int, officers: bool = True, progress: Callable[[dict[str, Any]], None] | None = None,
        review_examples_on: date | None = None) -> dict[str, Any]:
    state = ScenarioState(ctx.root, ctx.config.get("sim.folder", "sim"))
    if not state.data.get("last_day"):
        raise ValueError("no scenario to continue: start one with new_scenario()")
    first, log = parse_any(state.data["last_day"]) + timedelta(days=1), []
    for n in range(days):
        day = first + timedelta(days=n)
        entry = run_day(ctx, state, day, officers, review_examples=day == review_examples_on)
        log.append(entry)
        if progress:
            progress(entry)
    return {"days": log, "report": report(ctx, state)}


def report(ctx: Context, state: ScenarioState | None = None) -> dict[str, Any]:
    state = state or ScenarioState(ctx.root, ctx.config.get("sim.folder", "sim"))
    cases = [c for c in ctx.casebook().all()]
    out: dict[str, Any] = {"last_day": state.data.get("last_day"), "cases": dict(Counter(c["status"] for c in cases))}
    sent = Counter(reaction(ctx.config, m.subject) for m in ctx.mailbox.outbox())
    out["emails"] = {"department_to_drivers": dict(sent), "drivers_to_department": ctx.mailbox.count("in")}
    out["driver_profiles"] = dict(Counter(d["profile"] for d in state.drivers.values()))
    out["call_list"] = sum(1 for c in cases if c["status"] == states.ESCALATED)

    docs = ctx.store.read(BRONZE_DOCS, default=pd.DataFrame(columns=["doc_key", "filename"]))
    routes = ctx.store.read(ROUTES, default=pd.DataFrame(columns=["doc_key", "route", "primary_reason"]))
    routed = routes.merge(docs[["doc_key", "filename"]], on="doc_key", how="left")
    rows = []
    for r in routed.itertuples():
        truth = state.documents.get(r.filename)
        if truth:
            from .documents import DocSpec
            spec = DocSpec(**{k: truth[k] for k in DocSpec.__dataclass_fields__})
            rows.append(dict(fault=spec.fault, form=spec.form, route=r.route, ok=r.route in spec.expected_routes,
                             false_accept=spec.fault != "clean" and r.route == states.AUTO_VERIFIED))
    if rows:
        df = pd.DataFrame(rows)
        out["generated_documents"] = {
            "routed": len(df), "route_as_expected": round(float(df.ok.mean()), 3), "false_accepts": int(df.false_accept.sum()),
            "by_fault": {f: {"n": len(g), "as_expected": int(g.ok.sum()), "routes": dict(Counter(g.route))} for f, g in df.groupby("fault")},
        }
    from dr10.actions.followup import compliance_gaps
    out["compliance_gaps"] = len(compliance_gaps(ctx))
    return out
