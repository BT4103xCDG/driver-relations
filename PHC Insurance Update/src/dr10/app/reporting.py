"""INS-10: materialise the tables the officer app and the dashboard read (gold cases, FMS export, daily snapshot)."""
from __future__ import annotations

import pandas as pd

from ..context import Context
from ..ingestion.cases import build_gold

FMS_POLICIES = "dr10.fms_insurance_policies"
SNAPSHOT = "dr10.daily_snapshot"
OPEN = ("NEW", "REMINDED", "DOC_RECEIVED", "AUTO_VERIFIED", "NEEDS_REVIEW", "RESUBMISSION_REQUESTED", "INTERIM_COVER", "ESCALATED")


def export_fms(ctx: Context) -> pd.DataFrame:
    """Copy FMS's insurance records (plus driver name, IC masked) to a table so SQL dashboards can see them."""
    frame = ctx.fms.export_insurance_records()
    ctx.store.write(FMS_POLICIES, frame)
    return frame


def snapshot(ctx: Context) -> pd.DataFrame:
    """Today's number of cases per status (one row per status per day): the backlog trend."""
    gold = ctx.store.read("dr10.gold_insurance_cases")
    day = ctx.run_date.isoformat()
    if gold is None or gold.empty:                                  # nothing loaded yet (the daily run before setup)
        return pd.DataFrame(columns=["status", "cases", "snapshot_date", "is_open"])
    counts = gold.groupby("status").size().reset_index(name="cases").assign(snapshot_date=day)
    counts["is_open"] = counts["status"].isin(OPEN)
    existing = ctx.store.read(SNAPSHOT, default=pd.DataFrame(columns=["status", "cases", "snapshot_date", "is_open"]))
    ctx.store.write(SNAPSHOT, pd.concat([existing[existing["snapshot_date"] != day], counts], ignore_index=True)[["snapshot_date", "status", "cases", "is_open"]])
    return counts


def refresh(ctx: Context) -> dict[str, int]:
    gold = build_gold(ctx)
    export_fms(ctx)
    snap = snapshot(ctx)
    return {"cases": len(gold), "open_cases": int(snap.loc[snap["is_open"], "cases"].sum())}
