"""Persistent simulated case observations for later dashboard analysis.

An observation date is not a renewal date. Cases are not closed by a changed
portal result or by disappearing from a filtered worklist. FMS is never written.
"""
from dataclasses import asdict
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

import pandas as pd
from cdg_common.dates import parse_any
from .evaluation import age_on


from .runtime import audit_now_iso

from .storage_access import connect_database, database_exists, read_sql_frame

def _json(value):
    return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False, allow_nan=False)


def save_observations(database: Path, worklist: pd.DataFrame, responses: list[dict],
                      tpp_responses: list[dict], combined: pd.DataFrame, run_date: date,
                      policy: dict | None = None) -> int:
    """Append changed observations, or the first observation on a new business day.

    Same-day identical UI reruns are ignored, while A -> B -> A remains three
    observations. One transaction saves the batch and current case summaries.
    """
    if worklist.empty:
        return 0
    ids = list(worklist["driver_id"])
    indexes = []
    for rows in (responses, tpp_responses, combined.to_dict("records")):
        index = {row["driver_id"]: row for row in rows}
        if len(index) != len(rows) or set(index) != set(ids) or len(set(ids)) != len(ids):
            raise ValueError("History requires exactly one result per driver from both portals and evaluation")
        indexes.append(index)
    prepared = []
    captured_at = audit_now_iso()
    for driver in worklist.to_dict("records"):
        driver_id = driver["driver_id"]
        expiry = parse_any(driver["VL_Expiry_Date"])
        if expiry is None:
            raise ValueError("A licence cycle requires the FMS expiry date")
        case_id = "DR13-" + hashlib.sha256(f"{driver_id}|{expiry.isoformat()}".encode()).hexdigest()[:24]
        dob = parse_any(driver.get("DOB"))
        age = age_on(dob, run_date) if dob and dob <= run_date else None
        age_band = "Unknown" if age is None else "Under 65" if age < 65 else "65–74" if age < 75 else "75+"
        def clean(key):
            value = driver.get(key)
            return None if value is None or pd.isna(value) else str(value)
        characteristics = {"entity": clean("Entity"), "name": clean("Name"),
                           "driver_type": clean("Driver_Type"), "engagement_status": clean("Status"),
                           "rental_type": clean("RENTAL_TYPE_C"), "age": age, "age_band": age_band}
        def portal(row):
            return {"enquiry_status": row["enquiry_status"], "html": row.get("html"),
                    "parsed": asdict(row["parsed"]) if row.get("parsed") is not None else None,
                    "queried_on": row.get("queried_on"), "demo_scenario": row.get("demo_scenario")}
        evaluation = indexes[2][driver_id]
        payload = _json({"schema_version": 1, "simulated": True, "characteristics": characteristics,
                         "onemotoring": portal(indexes[0][driver_id]), "tpp": portal(indexes[1][driver_id]),
                         "evaluation": evaluation, "policy": policy or {}})
        prepared.append((case_id, driver_id, expiry.isoformat(), characteristics["entity"], payload,
                         evaluation["Combined result"], evaluation["TDVL result"] == "POSSIBLE_RENEWAL"))
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    with connect_database(database) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS cases (
            case_id TEXT PRIMARY KEY, driver_id TEXT NOT NULL, cycle_expiry TEXT NOT NULL,
            entity TEXT, first_observed_on TEXT NOT NULL, last_observed_on TEXT NOT NULL,
            current_outcome TEXT NOT NULL, renewal_first_observed_on TEXT,
            lifecycle TEXT NOT NULL DEFAULT 'OPEN')''')
        db.execute('''CREATE TABLE IF NOT EXISTS observations (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL,
            observed_on TEXT NOT NULL, captured_at TEXT NOT NULL,
            event_type TEXT NOT NULL, payload TEXT NOT NULL)''')
        db.execute("CREATE INDEX IF NOT EXISTS observation_case ON observations(case_id, event_id)")
        db.execute("BEGIN IMMEDIATE")
        added = 0
        for case_id, driver_id, expiry, entity, payload, outcome, renewed in prepared:
            previous = db.execute("SELECT observed_on, payload FROM observations WHERE case_id=? ORDER BY event_id DESC LIMIT 1", (case_id,)).fetchone()
            # Historical replays must not overwrite today's current summary.
            if previous and run_date.isoformat() < previous[0]:
                raise ValueError("History cannot append an observation earlier than the latest saved business date")
            if previous == (run_date.isoformat(), payload):
                continue
            renewal_date = run_date.isoformat() if renewed else None
            db.execute('''INSERT INTO cases (case_id,driver_id,cycle_expiry,entity,first_observed_on,
                       last_observed_on,current_outcome,renewal_first_observed_on) VALUES (?,?,?,?,?,?,?,?)
                       ON CONFLICT(case_id) DO UPDATE SET entity=excluded.entity,
                       last_observed_on=excluded.last_observed_on,current_outcome=excluded.current_outcome,
                       renewal_first_observed_on=COALESCE(cases.renewal_first_observed_on,excluded.renewal_first_observed_on)''',
                       (case_id, driver_id, expiry, entity, run_date.isoformat(), run_date.isoformat(), outcome, renewal_date))
            db.execute("INSERT INTO observations(case_id,observed_on,captured_at,event_type,payload) VALUES (?,?,?,?,?)",
                       (case_id, run_date.isoformat(), captured_at, "SIMULATED_LICENCE_OBSERVED", payload))
            added += 1
    return added


def read_history(database: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    if not database_exists(database):
        return pd.DataFrame(), pd.DataFrame()
    with connect_database(database) as db:
        cases = read_sql_frame("SELECT * FROM cases ORDER BY first_observed_on, case_id", db)
        events = read_sql_frame("SELECT * FROM observations ORDER BY event_id", db)
    return cases, events
