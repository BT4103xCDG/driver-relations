"""The DR-10 commands. Three steps you can run one at a time (the demo), and one pipeline that runs all of them (the scheduled one).

    clear(ctx)       CLEAR        empty everything DR-10 wrote (demo only)
    load_data(ctx)   LOAD         load the mock FMS records, the existing cases and the 9 unread documents (what setup does)
    setup(ctx)       SETUP        load the mock FMS records and the test documents (once; nothing to do on later runs)
    run_daily(ctx)   DAILY        0. finish any officer approval that stopped part-way (actions.reconcile)
                                  1. query the FMS API: a JSON list of vehicles whose insurance is expiring / overdue / missing
                                  2. open or refresh one case per vehicle; draft reminders for officer review; cases that need a phone call go on the call list
                                  3. check the PENDING cases: read new driver emails -> OCR -> markdown -> LLM fields -> 5 checks -> route
                                     (drivers whose document was rejected are emailed)
                                     Day 0: mark the vehicles due to be de-associated from FMS (insurance expired and no cover note running);
                                     nothing is removed: an officer de-associates them in the app, one at a time or in bulk
                                  4. refresh the dashboard tables
    run_weekly(ctx)  WEEKLY       chase unanswered rejections, build the officer call list, watch cover notes about to lapse,
                                  and count compliance gaps (a lapsed vehicle nobody is handling: must be 0)
    run_all(ctx)     SCHEDULED    setup (skipped when done) -> daily -> weekly (on Mondays) : what the cron / Databricks job calls

Every step is idempotent (events carry idempotency keys), so running it every 30 minutes is safe: the FMS query only creates what is new,
reminder drafts are created once per step, and the LLM is only called for documents that have not been read yet.
"""
from __future__ import annotations

from typing import Any

from .context import Context


def setup(ctx: Context, reset: bool = False) -> dict[str, Any]:
    from .synthesise_mock_data.main import setup as _setup
    return _setup(ctx, reset)


def clear(ctx: Context) -> dict[str, Any]:
    from .synthesise_mock_data.main import clear as _clear
    return _clear(ctx)


def load_data(ctx: Context) -> dict[str, Any]:
    from .synthesise_mock_data.main import load_data as _load
    return _load(ctx)


def run_daily(ctx: Context) -> dict[str, Any]:
    from .app import reporting
    from .actions.main import reconcile
    from .ocr_extraction.main import extract_pending
    from .ingestion.mail_ingest import ingest_mail
    from .ingestion.deassociation import mark_day0
    from .ingestion.main import run_fms_query
    from .ingestion.reminders import run_reminders
    from .validate_insurance.main import route_pending

    out: dict[str, Any] = {"run_date": ctx.run_date.isoformat()}
    with ctx.metrics.step(f"daily:{ctx.run_date}", "dr10", "daily"):
        out["0_reconcile"] = reconcile(ctx)
        out["1_fms_query"] = run_fms_query(ctx)
        out["2_reminders"] = run_reminders(ctx)
        out["3_ingest"] = ingest_mail(ctx)
        out["3_extract"] = extract_pending(ctx)
        out["3_route"] = route_pending(ctx)
        out["3_day0"] = mark_day0(ctx)
        out["4_reporting"] = reporting.refresh(ctx)
    ctx.metrics.flush()
    return out


def run_weekly(ctx: Context) -> dict[str, Any]:
    from .actions.followup import compliance_gaps, run_weekly_followup
    from .app import reporting
    out: dict[str, Any] = {"followup": run_weekly_followup(ctx)}
    out["compliance_gaps"] = len(compliance_gaps(ctx))              # vehicles already lapsed with no open case handling them: must be 0
    out["reporting"] = reporting.refresh(ctx)
    return out


def run_all(ctx: Context, weekly: bool | None = None) -> dict[str, Any]:
    """weekly=None runs the weekly step on Mondays only; True / False forces it."""
    out: dict[str, Any] = {"setup": setup(ctx), "daily": run_daily(ctx)}
    if weekly if weekly is not None else ctx.run_date.weekday() == 0:
        out["weekly"] = run_weekly(ctx)
    return out
