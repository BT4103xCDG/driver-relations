"""Business value (AR3 / INS-11): officer time per case with the pipeline vs the manual process, from what a scenario run recorded.
Per CASE (the brief's unit); document checking and phone calls are shown apart, because calls dominate what is left.

    compute(ctx)            the numbers: documents handled, how they were routed, officer minutes per document (pipeline) against the manual
                            range, officer-hours a day at 300 and 500 cases, turnaround from document to FMS update, backlog per day
    write_report(ctx, dir)  the same numbers as baseline_report.md plus CSVs for slides

Every input that is not measured is in ASSUMPTIONS and printed in the report:
    manual       2 officers x 8 h for 300-500 cases a day (the brief)                 -> 1.9-3.2 officer-minutes per case
    review       45 s per reviewed case, 4 s per case in a bulk approval              (the pipeline's config.yml, logged in ops.run_metrics)
    phone call   3 min per case put on the call list                                  (ours: the pipeline does not time calls)
All counts come from synthetic data: they show the shape of the gain, not production performance.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from dr10 import WORKFLOW, states
from dr10.app.reporting import SNAPSHOT
from dr10.context import Context
from dr10.validate_insurance.main import ROUTES

ASSUMPTIONS = {
    "manual_officers": 2, "manual_hours_per_officer": 8, "manual_cases_per_day_low": 300, "manual_cases_per_day_high": 500,
    "call_minutes_per_call_task": 3.0,
    "volumes_per_day": (300, 500),
}
SOURCES = {
    "manual_*": "the brief: two officers spend 8 h/day each on 300-500 PHC insurance cases",
    "officer review / bulk seconds": "the pipeline's config.yml (review_seconds_per_case, bulk_approve_seconds_per_case), logged per action in ops.run_metrics",
    "call_minutes_per_call_task": "our assumption: the pipeline creates call tasks but does not time the calls",
}


def _manual_minutes(a: dict[str, Any]) -> tuple[float, float]:
    minutes = a["manual_officers"] * a["manual_hours_per_officer"] * 60
    return minutes / a["manual_cases_per_day_high"], minutes / a["manual_cases_per_day_low"]


def compute(ctx: Context, assumptions: dict[str, Any] | None = None) -> dict[str, Any]:
    a = {**ASSUMPTIONS, **(assumptions or {})}
    routes = ctx.store.read(ROUTES, default=pd.DataFrame(columns=["doc_key", "route"]))
    routes = routes[routes["route"].isin(states.ROUTES)]
    metrics = ctx.store.read("ops.run_metrics", default=pd.DataFrame(columns=["workflow", "step", "officer_seconds"]))
    metrics = metrics[metrics["workflow"] == WORKFLOW]
    events = ctx.store.read("ops.case_events", default=pd.DataFrame(columns=["workflow", "case_id", "ts", "event_type"]))
    events = events[events["workflow"] == WORKFLOW]

    docs = len(routes)
    route_share = (routes["route"].value_counts(normalize=True).reindex(list(states.ROUTES), fill_value=0)).round(3).to_dict()
    officer = metrics.groupby("step")["officer_seconds"].sum()
    calls = int((events["event_type"] == "CALL_TASK_CREATED").sum())
    seconds = {"review": float(officer.get("officer_review", 0)), "bulk_approve": float(officer.get("officer_bulk_approve", 0)),
               "phone_calls": calls * a["call_minutes_per_call_task"] * 60}
    total_minutes = sum(seconds.values()) / 60
    cases = int(events.loc[events["event_type"] == "CASE_OPENED", "case_id"].nunique())          # the brief counts cases, not documents
    per_case = total_minutes / cases if cases else None
    paperwork = (seconds["review"] + seconds["bulk_approve"]) / 60
    low, high = _manual_minutes(a)
    out: dict[str, Any] = {
        "cases": cases, "documents_handled": docs, "routes": route_share, "straight_through": route_share.get(states.AUTO_VERIFIED, 0.0),
        "officer_minutes": {k: round(v / 60, 1) for k, v in seconds.items()} | {"total": round(total_minutes, 1)},
        "call_tasks": calls, "call_task_share": round(calls / cases, 3) if cases else None,
        "minutes_per_case": {"pipeline": None if per_case is None else round(per_case, 2),
                             "pipeline_documents_only": round(paperwork / cases, 2) if cases else None,
                             "manual_low": round(low, 2), "manual_high": round(high, 2)},
    }
    if per_case is not None:
        out["time_saved"] = {"vs_manual_low": round(1 - per_case / low, 3), "vs_manual_high": round(1 - per_case / high, 3)}
        out["officer_hours_per_day"] = {str(v): {"pipeline": round(per_case * v / 60, 1), "manual": round(a["manual_officers"] * a["manual_hours_per_officer"], 1)}
                                        for v in a["volumes_per_day"]}
    received = events[events["event_type"] == "DOC_RECEIVED"].groupby("case_id")["ts"].min()
    updated = events[events["event_type"].isin(["FMS_UPDATED", "INTERIM_APPROVED"])].groupby("case_id")["ts"].min()
    both = pd.concat([received.rename("received"), updated.rename("updated")], axis=1).dropna()
    if len(both):
        days = (pd.to_datetime(both["updated"]) - pd.to_datetime(both["received"])).dt.total_seconds() / 86400
        out["turnaround_days"] = {"median": round(float(days.median()), 2), "p90": round(float(days.quantile(0.9)), 2),
                                  "within_sla_5_days": round(float((days <= 5).mean()), 3), "cases": len(both)}
    out["assumptions"] = {k: v for k, v in a.items()}
    return out


def backlog(ctx: Context) -> pd.DataFrame:
    """Open cases per day (from the pipeline's daily snapshot)."""
    snap = ctx.store.read(SNAPSHOT, default=pd.DataFrame(columns=["snapshot_date", "status", "cases", "is_open"]))
    if snap.empty:
        return pd.DataFrame(columns=["day", "open_cases"])
    return snap[snap["is_open"].astype(bool)].groupby("snapshot_date")["cases"].sum().rename_axis("day").reset_index(name="open_cases")


def write_report(ctx: Context, folder: str | Path) -> Path:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    r = compute(ctx)
    m, h = r["minutes_per_case"], r.get("officer_hours_per_day", {})
    lines = ["# DR-10 business value: officer time with the pipeline vs the manual process", "",
             "**All numbers come from a simulated run on synthetic data.** They show the shape of the gain, not production performance.", "",
             "## Headline", "",
             "| | Manual | With the pipeline |", "|---|---|---|",
             f"| Officer-minutes per case | {m['manual_low']}-{m['manual_high']} | {m['pipeline']} |",
             f"| of which checking documents | (all of it) | {m['pipeline_documents_only']} |"]
    for volume, row in h.items():
        lines.append(f"| Officer-hours per day at {volume} cases | {row['manual']} | {row['pipeline']} |")
    if "time_saved" in r:
        lines += ["", f"Officer time saved per case: **{r['time_saved']['vs_manual_low']:.0%} to {r['time_saved']['vs_manual_high']:.0%}**.", "",
                  f"Checking documents is nearly automated; most of the remaining time is **phone calls**: {r['call_tasks']} of {r['cases']} cases "
                  f"({r['call_task_share']:.0%}) went on the call list (no email on record, overdue or uninsured, or 7 days left without a document). "
                  "That share comes from the mock fleet, which has many overdue and email-less vehicles: real call volume decides the real saving."]
    lines += ["", "## How documents were routed", "", f"Cases: {r['cases']} · documents handled: {r['documents_handled']}", "", "| Route | Share |", "|---|---|"]
    lines += [f"| {k} | {v:.0%} |" for k, v in r["routes"].items()]
    lines += ["", "## Where the remaining officer time goes", "", "| Activity | Minutes |", "|---|---|"]
    lines += [f"| {k.replace('_', ' ')} | {v} |" for k, v in r["officer_minutes"].items()]
    if "turnaround_days" in r:
        t = r["turnaround_days"]
        lines += ["", "## Turnaround (document received to FMS updated)", "",
                  f"Median {t['median']} days, 90th percentile {t['p90']} days; {t['within_sla_5_days']:.0%} within the 3-5 day SLA ({t['cases']} cases)."]
    lines += ["", "## Assumptions", "", "| Input | Value | Source |", "|---|---|---|",
              f"| Manual effort | {r['assumptions']['manual_officers']} officers x {r['assumptions']['manual_hours_per_officer']} h for "
              f"{r['assumptions']['manual_cases_per_day_low']}-{r['assumptions']['manual_cases_per_day_high']} cases/day | {SOURCES['manual_*']} |",
              f"| Officer review / bulk approval | 45 s / 4 s per case | {SOURCES['officer review / bulk seconds']} |",
              f"| Phone call per call task | {r['assumptions']['call_minutes_per_call_task']} min | {SOURCES['call_minutes_per_call_task']} |",
              "| Volume | the run's case mix scaled to 300 and 500 cases a day | per-case figures multiplied up |"]
    path = folder / "baseline_report.md"
    path.write_text("\n".join(lines) + "\n")
    pd.DataFrame([{"activity": k, "minutes": v} for k, v in r["officer_minutes"].items()]).to_csv(folder / "officer_minutes.csv", index=False)
    pd.DataFrame([{"route": k, "share": v} for k, v in r["routes"].items()]).to_csv(folder / "routes.csv", index=False)
    backlog(ctx).to_csv(folder / "backlog.csv", index=False)
    return path
