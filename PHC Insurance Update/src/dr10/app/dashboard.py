"""INS-10: dashboard tiles. Every tile is a documented SQL query (Spark SQL on Databricks, run unchanged in DuckDB for the tests)
with a pandas twin; tests assert the two return identical numbers.

Table placeholders ({gold}, {routes}, ...) are filled with `cdg_dr.dr10.<table>` names on Databricks. `{run_date}` is the report date.
`datediff(a, b)` is Spark's function; DuckDB gets an equivalent macro in `run_duckdb`.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

import pandas as pd

from cdg_common.buckets import DISPLAY_NAME, LABEL_ORDER

from ..ingestion.reminders import pending_reminder_drafts

TABLES = {
    "gold": "dr10.gold_insurance_cases", "routes": "dr10.routes", "docs": "dr10.inbound_docs",
    "events": "ops.case_events", "snapshot": "dr10.daily_snapshot", "fms": "dr10.fms_insurance_policies", "metrics": "ops.run_metrics",
}
OPEN = "('NEW','REMINDED','DOC_RECEIVED','AUTO_VERIFIED','NEEDS_REVIEW','RESUBMISSION_REQUESTED','INTERIM_COVER','ESCALATED')"
OPEN_SET = {"NEW", "REMINDED", "DOC_RECEIVED", "AUTO_VERIFIED", "NEEDS_REVIEW", "RESUBMISSION_REQUESTED", "INTERIM_COVER", "ESCALATED"}
NO_DOC_YET = {"NEW", "REMINDED", "RESUBMISSION_REQUESTED", "ESCALATED", "DOC_RECEIVED"}
REMINDER_OFFSETS = (30, 14, 7)
REMINDER_COLUMNS = ["Sent at", "Case", "Vehicle", "Driver", "Email", "Expiry"]
SENT_REMINDER_COLUMNS = ["Sent at", "Reminder", *REMINDER_COLUMNS[1:]]


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value:
        return json.loads(value)
    return {}


def sent_reminders_in_range(events: pd.DataFrame, cases: pd.DataFrame, start: str, end: str) -> pd.DataFrame:
    """Return reminders sent between two inclusive dates, labeled by offset or reminder kind."""
    if events.empty:
        return pd.DataFrame(columns=SENT_REMINDER_COLUMNS)

    sent_dates = events["ts"].astype(str).str[:10]
    sent = events[
        (events["event_type"] == "REMINDER_SENT") & sent_dates.between(start, end, inclusive="both")
    ].copy()
    if sent.empty:
        return pd.DataFrame(columns=SENT_REMINDER_COLUMNS)
    sent["payload_data"] = sent["payload"].map(_mapping)
    sent["offset_days"] = sent["payload_data"].map(lambda payload: payload.get("offset_days"))
    sent["email_to"] = sent["payload_data"].map(lambda payload: payload.get("email_to", ""))
    sent["kind"] = sent["payload_data"].map(lambda payload: payload.get("kind", ""))
    sent["driver_name"] = sent["payload_data"].map(lambda payload: payload.get("driver_name"))
    sent["vehicle"] = sent["payload_data"].map(lambda payload: payload.get("vehicle"))
    sent["expiry"] = sent["payload_data"].map(lambda payload: payload.get("expiry"))
    sent["offset_days"] = pd.to_numeric(sent["offset_days"], errors="coerce")

    def reminder_label(row: pd.Series) -> str:
        if row["offset_days"] in REMINDER_OFFSETS:
            return f"D-{int(row['offset_days'])}"
        return {"overdue": "Overdue", "no_insurance": "No insurance"}.get(
            row["kind"], str(row["kind"]).replace("_", " ").title()
        )

    sent["Reminder"] = sent.apply(reminder_label, axis=1)
    case_columns = ["case_id", "subject_key", "expiry_date", "attrs"]
    case_data = cases[case_columns].copy() if not cases.empty else pd.DataFrame(columns=case_columns)
    attrs = case_data["attrs"].map(_mapping)
    case_data["case_driver_name"] = attrs.map(lambda value: value.get("driver_name", ""))
    sent = sent.merge(case_data, on="case_id", how="left")
    sent["driver_name"] = sent["driver_name"].fillna(sent["case_driver_name"])
    sent["vehicle"] = sent["vehicle"].fillna(sent["subject_key"])
    sent["expiry"] = sent["expiry"].fillna(sent["expiry_date"])
    return (
        sent.rename(columns={"ts": "Sent at", "case_id": "Case", "vehicle": "Vehicle", "driver_name": "Driver",
                             "email_to": "Email", "expiry": "Expiry"})
        .reindex(columns=SENT_REMINDER_COLUMNS)
        .sort_values(["Sent at", "Vehicle"], na_position="last")
        .reset_index(drop=True)
    )


def sent_reminders_for_day(events: pd.DataFrame, cases: pd.DataFrame, day: str) -> pd.DataFrame:
    """Return all reminders sent on a date, labeled by scheduled offset or reminder kind."""
    return sent_reminders_in_range(events, cases, day, day)


def reminders_for_day(events: pd.DataFrame, cases: pd.DataFrame, day: str) -> dict[int, pd.DataFrame]:
    """Scheduled reminder emails sent on a date, grouped by days before expiry."""
    grouped = {offset: pd.DataFrame(columns=REMINDER_COLUMNS) for offset in REMINDER_OFFSETS}
    sent = sent_reminders_for_day(events, cases, day)
    for offset in REMINDER_OFFSETS:
        grouped[offset] = sent.loc[sent["Reminder"] == f"D-{offset}", REMINDER_COLUMNS].reset_index(drop=True)
    return grouped


@dataclass
class Tile:
    name: str
    title: str
    sql: str
    pandas: Callable[[dict[str, pd.DataFrame], str], pd.DataFrame]


def _open(gold: pd.DataFrame) -> pd.DataFrame:
    return gold[gold["status"].isin(OPEN_SET)]


GROUP_OPTIONS = ("status", DISPLAY_NAME, "both")
SORT_OPTIONS = (DISPLAY_NAME, "cases")


def open_cases_view(gold: pd.DataFrame, group_by: str = DISPLAY_NAME, sort_by: str = DISPLAY_NAME) -> pd.DataFrame:
    """Open cases counted by bucket (days to expiry), by status or by both. Sorted by bucket in day order (EXPIRED, 0-1, 2-7, ... >60) by
    default, or by number of cases. A status group is placed where its most urgent bucket is."""
    if group_by not in GROUP_OPTIONS or sort_by not in SORT_OPTIONS:
        raise ValueError(f"group_by must be one of {GROUP_OPTIONS} and sort_by one of {SORT_OPTIONS}")
    g = _open(gold).assign(**{DISPLAY_NAME: lambda d: d["bucket"].fillna("no expiry")})
    order = {label: i for i, label in enumerate([*LABEL_ORDER, "no expiry"])}
    cols = {"status": ["status"], DISPLAY_NAME: [DISPLAY_NAME], "both": [DISPLAY_NAME, "status"]}[group_by]
    out = g.groupby(cols).size().reset_index(name="cases")
    rank = g.assign(_r=g[DISPLAY_NAME].map(order)).groupby("status")["_r"].min()
    if sort_by == "cases":
        return out.sort_values(["cases", *cols], ascending=[False, *[True] * len(cols)]).reset_index(drop=True)
    key = out[DISPLAY_NAME].map(order) if DISPLAY_NAME in cols else out["status"].map(rank)
    return out.assign(_k=key).sort_values(["_k", *cols]).drop(columns="_k").reset_index(drop=True)


def _t_open_by_bucket(t, run_date):
    g = _open(t["gold"])
    return g.groupby(["bucket", "status"], dropna=False).size().reset_index(name="cases")


def _t_overdue(t, run_date):
    g = _open(t["gold"])
    return pd.DataFrame({"overdue_cases": [int(g["exception_codes"].fillna("").str.contains("OVERDUE").sum())]})


def _t_inbound(t, run_date):
    d = t["docs"]
    d = d[~d["status"].isin(["DUPLICATE", "IGNORED_NOISE"])]
    return d.assign(day=d["received_ts"].str[:10]).groupby("day").size().reset_index(name="documents")


def _t_straight_through(t, run_date):
    r = t["routes"]
    r = r[r["route"] != "UNMATCHED"]
    auto = int((r["route"] == "AUTO_VERIFIED").sum())
    return pd.DataFrame({"documents": [len(r)], "auto_verified": [auto], "straight_through_pct": [round(100.0 * auto / len(r), 2) if len(r) else None]})


def _t_reasons(t, run_date):
    x = t["routes"]
    x = x[x["route"].isin(["NEEDS_REVIEW", "RESUBMISSION_REQUESTED"])].rename(columns={"primary_reason": "reason"})
    return x.groupby(["route", "reason"]).size().reset_index(name="documents")


def _t_at_risk(t, run_date):
    g = t["gold"]
    g = g[g["status"].isin(NO_DOC_YET) & (g["days_to_expiry"].fillna(10**6) <= 7)]
    return g[["VEH_REGN", "DRV_NM", "status", "INS_EXPIRY", "days_to_expiry"]].sort_values(["days_to_expiry", "VEH_REGN"]).reset_index(drop=True)


def _t_sla(t, run_date):
    e = t["events"]
    got = e[e["event_type"] == "DOC_RECEIVED"].groupby("case_id")["ts"].min().rename("received")
    done = e[e["event_type"] == "FMS_UPDATED"].groupby("case_id")["ts"].min().rename("updated")
    j = pd.concat([got, done], axis=1).dropna()
    days = (pd.to_datetime(j["updated"].str[:10]) - pd.to_datetime(j["received"].str[:10])).dt.days
    return pd.DataFrame({"cases": [len(j)], "avg_days": [round(float(days.mean()), 2) if len(j) else None],
                         "within_5_days": [int((days <= 5).sum())], "within_5_days_pct": [round(100.0 * float((days <= 5).mean()), 2) if len(j) else None]})


def _t_backlog(t, run_date):
    s = t["snapshot"]
    return s[s["is_open"].astype(bool)].groupby("snapshot_date")["cases"].sum().reset_index(name="open_cases")


def _t_vehicle_status(t, run_date):
    f, g = t["fms"].copy(), t["gold"]
    validity = pd.Series("VALID", index=f.index)
    validity[f["INS_EXPIRY"] < run_date] = "EXPIRED"
    validity[f["interim_flag"].fillna(0).astype(int) == 1] = "INTERIM_COVER"
    validity[f["INS_EXPIRY"].isna()] = "NO_RECORD"
    f["document_validity"] = validity
    latest = g[["VEH_REGN", "status"]].rename(columns={"status": "case_status"})
    out = f.merge(latest, on="VEH_REGN", how="left")
    mapping = {"NEW": "awaiting document", "REMINDED": "awaiting document", "DOC_RECEIVED": "document received", "AUTO_VERIFIED": "routed: awaiting approval",
               "NEEDS_REVIEW": "routed: awaiting approval", "RESUBMISSION_REQUESTED": "resubmission requested", "INTERIM_COVER": "interim cover",
               "ESCALATED": "escalated", "FMS_UPDATED": "FMS updated", "CLOSED": "FMS updated"}
    out["processing_status"] = out["case_status"].map(mapping).fillna("no case")
    return out.groupby(["document_validity", "processing_status"]).size().reset_index(name="vehicles")


TILES = [
    Tile("open_by_bucket", "Open cases by bucket (days to expiry) and status",
         f"SELECT bucket, status, COUNT(*) AS cases FROM {{gold}} WHERE status IN {OPEN} GROUP BY bucket, status", _t_open_by_bucket),
    Tile("overdue", "Overdue vehicles (insurance already expired)",
         f"SELECT COUNT(*) AS overdue_cases FROM {{gold}} WHERE status IN {OPEN} AND exception_codes LIKE '%OVERDUE%'", _t_overdue),
    Tile("inbound_per_day", "Inbound documents per day",
         "SELECT substr(received_ts, 1, 10) AS day, COUNT(*) AS documents FROM {docs} WHERE status NOT IN ('DUPLICATE','IGNORED_NOISE') GROUP BY substr(received_ts, 1, 10)",
         _t_inbound),
    Tile("straight_through", "Straight-through rate (share of documents auto-verified)",
         "SELECT COUNT(*) AS documents, SUM(CASE WHEN route = 'AUTO_VERIFIED' THEN 1 ELSE 0 END) AS auto_verified, "
         "ROUND(100.0 * SUM(CASE WHEN route = 'AUTO_VERIFIED' THEN 1 ELSE 0 END) / COUNT(*), 2) AS straight_through_pct FROM {routes} WHERE route <> 'UNMATCHED'",
         _t_straight_through),
    Tile("review_reasons", "Main reason a document needs review or resubmission",
         "SELECT route, primary_reason AS reason, COUNT(*) AS documents FROM {routes} WHERE route IN ('NEEDS_REVIEW','RESUBMISSION_REQUESTED') "
         "GROUP BY route, primary_reason", _t_reasons),
    Tile("at_risk", "At-risk vehicles: 7 days or less to expiry and no valid document yet",
         "SELECT VEH_REGN, DRV_NM, status, INS_EXPIRY, days_to_expiry FROM {gold} "
         "WHERE status IN ('NEW','REMINDED','RESUBMISSION_REQUESTED','ESCALATED','DOC_RECEIVED') AND days_to_expiry <= 7 ORDER BY days_to_expiry, VEH_REGN", _t_at_risk),
    Tile("sla", "Document received to FMS updated (SLA 3-5 days)",
         "SELECT COUNT(*) AS cases, ROUND(AVG(datediff(substr(u.ts, 1, 10), substr(r.ts, 1, 10))), 2) AS avg_days, "
         "SUM(CASE WHEN datediff(substr(u.ts, 1, 10), substr(r.ts, 1, 10)) <= 5 THEN 1 ELSE 0 END) AS within_5_days, "
         "ROUND(100.0 * SUM(CASE WHEN datediff(substr(u.ts, 1, 10), substr(r.ts, 1, 10)) <= 5 THEN 1 ELSE 0 END) / COUNT(*), 2) AS within_5_days_pct "
         "FROM (SELECT case_id, MIN(ts) AS ts FROM {events} WHERE event_type = 'DOC_RECEIVED' GROUP BY case_id) r "
         "JOIN (SELECT case_id, MIN(ts) AS ts FROM {events} WHERE event_type = 'FMS_UPDATED' GROUP BY case_id) u ON u.case_id = r.case_id", _t_sla),
    Tile("backlog_trend", "Backlog: open cases per day",
         "SELECT snapshot_date, SUM(cases) AS open_cases FROM {snapshot} WHERE is_open = true GROUP BY snapshot_date", _t_backlog),
    Tile("vehicle_status", "Updated insurance information: document validity x processing status per vehicle",
         "SELECT f.document_validity, "
         "CASE g.status WHEN 'NEW' THEN 'awaiting document' WHEN 'REMINDED' THEN 'awaiting document' WHEN 'DOC_RECEIVED' THEN 'document received' "
         "WHEN 'AUTO_VERIFIED' THEN 'routed: awaiting approval' WHEN 'NEEDS_REVIEW' THEN 'routed: awaiting approval' WHEN 'RESUBMISSION_REQUESTED' THEN 'resubmission requested' "
         "WHEN 'INTERIM_COVER' THEN 'interim cover' WHEN 'ESCALATED' THEN 'escalated' WHEN 'FMS_UPDATED' THEN 'FMS updated' WHEN 'CLOSED' THEN 'FMS updated' ELSE 'no case' END AS processing_status, "
         "COUNT(*) AS vehicles FROM (SELECT VEH_REGN, CASE WHEN INS_EXPIRY IS NULL THEN 'NO_RECORD' WHEN COALESCE(interim_flag, 0) = 1 THEN 'INTERIM_COVER' "
         "WHEN INS_EXPIRY < '{run_date}' THEN 'EXPIRED' ELSE 'VALID' END AS document_validity FROM {fms}) f "
         "LEFT JOIN (SELECT VEH_REGN, status FROM {gold}) g ON g.VEH_REGN = f.VEH_REGN GROUP BY 1, 2", _t_vehicle_status),
]


def render_sql(tile: Tile, names: dict[str, str], run_date: str) -> str:
    return tile.sql.format(run_date=run_date, **names)


def view_ddl(catalog: str = "cdg_dr", run_date_expr: str = "date_format(current_date(), 'yyyy-MM-dd')", schema_suffix: str = "") -> list[str]:
    """CREATE VIEW statements for a Lakeview (AI/BI) dashboard. The vehicle view uses today's date instead of a parameter.
    `schema_suffix` ("_test") points the views at the test copy of the tables and creates them there."""
    def qualified(table: str) -> str:
        schema, name = table.split(".")
        return f"{catalog}.{schema}{schema_suffix}.{name}"
    names = {k: qualified(v) for k, v in TABLES.items()}
    out = []
    for tile in TILES:
        sql = tile.sql.format(run_date="__RUN_DATE__", **names)
        sql = sql.replace("'__RUN_DATE__'", run_date_expr)
        out.append(f"CREATE OR REPLACE VIEW {catalog}.dr10{schema_suffix}.v_{tile.name} AS {sql}")
    return out


def run_pandas(tile: Tile, tables: dict[str, pd.DataFrame], run_date: str) -> pd.DataFrame:
    return tile.pandas(tables, run_date)


def run_duckdb(tile: Tile, tables: dict[str, pd.DataFrame], run_date: str) -> pd.DataFrame:
    import duckdb
    con = duckdb.connect()
    con.execute("CREATE MACRO datediff(a, b) AS date_diff('day', CAST(b AS DATE), CAST(a AS DATE))")
    for name, frame in tables.items():
        con.register(name, frame)
    return con.execute(render_sql(tile, {k: k for k in TABLES}, run_date)).df()


# ---- the overview at the top of the Dashboard tab (same layout as DR-13's Insights) ----------------------------------------------------------------------
#: plain names for the statuses, as officers read them; the codes stay the same everywhere else
STATUS_LABELS = {"NEW": "New", "REMINDED": "Reminded, awaiting document", "DOC_RECEIVED": "Document being checked", "AUTO_VERIFIED": "Ready to approve",
                 "NEEDS_REVIEW": "Needs officer review", "RESUBMISSION_REQUESTED": "Asked to resend", "INTERIM_COVER": "On a cover note",
                 "ESCALATED": "On the call list", "FMS_UPDATED": "FMS updated", "CLOSED": "Closed", "SUPERSEDED": "Superseded"}
#: the tone each status is drawn in: ready for an officer (good), waiting on the driver or the system (warning), needs a person now (critical)
STATUS_TONES = {"AUTO_VERIFIED": "good", "NEEDS_REVIEW": "good", "ESCALATED": "critical"}
BUCKET_LABELS = {"EXPIRED": "Expired", "0-1": "0–1 days", "2-7": "2–7 days", "8-14": "8–14 days", "15-30": "15–30 days", "31-60": "31–60 days", ">60": "Over 60 days"}
BUCKET_TONES = {"EXPIRED": "critical", "0-1": "warning", "2-7": "warning", ">60": "neutral"}
READY = {"AUTO_VERIFIED", "NEEDS_REVIEW"}


def status_label(status: str | None) -> str:
    return STATUS_LABELS.get(status or "", status or "")


def overview(tables: dict[str, pd.DataFrame], run_date: str) -> dict:
    """The numbers and chart data the Dashboard tab shows first. Pure: tables in, plain values and small frames out."""
    gold = tables.get("gold", pd.DataFrame())
    opened = _open(gold) if len(gold) else pd.DataFrame(columns=["status", "bucket", "days_to_expiry"])
    docs, routes, events = (tables.get(k, pd.DataFrame()) for k in ("docs", "routes", "events"))
    unmatched = 0
    if len(routes):
        unmatched = int((routes["route"] == "UNMATCHED").sum())
    if len(docs):
        unmatched += int((docs["status"] == "UNMATCHED").sum())
    at_risk = len(_t_at_risk(tables, run_date)) if len(gold) else 0
    escalated = int((opened["status"] == "ESCALATED").sum())

    statuses = opened.groupby("status").size().reset_index(name="Cases") if len(opened) else pd.DataFrame(columns=["status", "Cases"])
    statuses = statuses.assign(Status=statuses["status"].map(status_label), tone=statuses["status"].map(STATUS_TONES).fillna("warning"))
    statuses = statuses.sort_values("Cases", ascending=False)[["Status", "Cases", "tone"]].reset_index(drop=True)

    buckets = opened["bucket"].value_counts() if len(opened) else pd.Series(dtype=int)
    expiry = pd.DataFrame({"Period": [BUCKET_LABELS[b] for b in LABEL_ORDER], "Cases": [int(buckets.get(b, 0)) for b in LABEL_ORDER],
                           "tone": [BUCKET_TONES.get(b, "info") for b in LABEL_ORDER]})

    kinds = events["event_type"].value_counts() if len(events) else pd.Series(dtype=int)
    waiting = len(pending_reminder_drafts(events)) if len(events) else 0           # drafts an officer has not sent yet (auto-send off)
    replies = docs[docs["status"] != "IGNORED_AUTO_REPLY"]["message_id"].nunique() if len(docs) and "message_id" in docs else 0
    straight = _t_straight_through(tables, run_date).iloc[0] if len(routes) else None
    sla = _t_sla(tables, run_date).iloc[0] if len(events) else None
    backlog = _t_backlog(tables, run_date) if len(tables.get("snapshot", pd.DataFrame())) else pd.DataFrame(columns=["snapshot_date", "open_cases"])
    return {
        "cards": [("Open cases", len(opened), "Vehicles with a renewal in progress", "info"),
                  ("Ready for officer", int(opened["status"].isin(READY).sum()), "Auto-verified, or flagged for a review", "good"),
                  ("Needs attention", escalated + unmatched, f"{escalated} on the call list · {unmatched} unmatched email(s)", "critical"),
                  ("At risk", at_risk, "7 days or less to expiry, no valid document yet", "warning")],
        "statuses": statuses,
        "expiry": expiry,
        "followups": {"Reminders sent": int(kinds.get("REMINDER_SENT", 0)), "Reminders waiting": waiting, "Asked to resend": int(kinds.get("RESUBMISSION_SENT", 0)),
                      "Driver emails received": int(replies), "Call tasks created": int(kinds.get("CALL_TASK_CREATED", 0))},
        "performance": {"Auto-verified": None if straight is None or pd.isna(straight["straight_through_pct"]) else f"{straight['straight_through_pct']:.0f}%",
                        "Avg days to FMS update": None if sla is None or pd.isna(sla["avg_days"]) else f"{sla['avg_days']:.1f}",
                        "Within 5-day SLA": None if sla is None or pd.isna(sla["within_5_days_pct"]) else f"{sla['within_5_days_pct']:.0f}%"},
        "backlog": backlog,
    }
