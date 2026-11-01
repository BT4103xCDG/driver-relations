"""INS-5, the ingestion step.

    run_fms_query    ask the FMS API for the vehicles whose insurance is expiring / overdue / missing  (a JSON list)
                     -> clean -> open or refresh one case per vehicle -> gold view
    then             reminders.run_reminders (email reminders, call list)  and  mail_ingest.ingest_mail (new driver emails)
Supporting files: clean.py, cases.py, reminders.py, mail_ingest.py.
"""
from __future__ import annotations

from typing import Any

import pandas as pd

from ..context import Context
from .cases import build_gold, open_cases
from .clean import clean_report

REPORT_FIELDS = ["DRV_NM", "DRV_IC_N", "VEH_REGN", "MOBILE1_N", "EMAIL", "INS_EFFECTIVE", "INS_EXPIRY"]      # the schema of one FMS record


def run_fms_query(ctx: Context) -> dict[str, Any]:
    """The daily job: ask FMS for the expiry report, clean it, open / refresh cases, rebuild the gold view."""
    window = int(ctx.config.threshold("report_window_days", 60))
    with ctx.metrics.step(f"report:{ctx.run_date}", "dr10", "fetch_report"):
        records = ctx.fms.get_expiring_insurance(ctx.run_date.isoformat(), window)
    report = pd.DataFrame(records, columns=REPORT_FIELDS)
    if report.empty:
        return {"rows": 0, "cases": {}}
    silver = clean_report(report, ctx.run_date, ctx.config)
    summary = open_cases(ctx, silver)
    build_gold(ctx)
    ctx.metrics.flush()
    return {"rows": len(silver), "cases": summary, "report_date": ctx.run_date.isoformat()}
