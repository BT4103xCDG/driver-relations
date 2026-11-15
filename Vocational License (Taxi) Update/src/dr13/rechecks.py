"""Recheck recorded renewal claims, preserving original officer statements."""
from contextlib import nullcontext
from datetime import date, datetime
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

import pandas as pd

from cdg_common.dates import parse_any
from .followup_history import read_followup_history


from .runtime import audit_now_iso

from .storage_access import connect_database, database_exists, read_sql_frame
from .direct_actions import routine_action

def read_rechecks(database: Path) -> pd.DataFrame:
    if not database_exists(database):
        return pd.DataFrame()
    with connect_database(database) as db:
        if not db.execute("SELECT name FROM sqlite_master WHERE name='rechecks'").fetchone():
            return pd.DataFrame()
        return read_sql_frame('SELECT * FROM rechecks ORDER BY recheck_id', db)


def pending_rechecks(database: Path) -> pd.DataFrame:
    history = read_followup_history(database)
    if history.empty:
        return history
    latest = history.drop_duplicates('plan_id', keep='last')
    claims = latest.loc[latest['status'] == 'RECHECK_REQUIRED']
    checks = read_rechecks(database)
    if not checks.empty:
        latest_checks = checks.drop_duplicates('claim_event_id', keep='last')
        resolved = latest_checks.loc[latest_checks['outcome'].isin(['READY_FOR_OFFICER_REVIEW', 'EXPIRED_NOT_RENEWED', 'AGE_LIMIT_EXIT', 'NOT_ELIGIBLE_RENEWAL', 'VL_INVALID', 'DL_INVALID'])]
        claims = claims.loc[~claims['event_id'].isin(resolved['claim_event_id'])]
    return claims


@routine_action
def recheck_claim(data_root: Path, records: pd.DataFrame, event_id: int, run_date: date, config) -> dict:
    from .activity_steps import verify_worklist, check_tpp_worklist, evaluate_combined_worklist, persist_workflow_history
    database = data_root / 'analytics' / 'followups.sqlite3'
    claims = pending_rechecks(database)
    if claims.empty:
        raise ValueError('No outstanding renewal claim to recheck')
    selected = claims.loc[claims['event_id'] == event_id]
    if len(selected) != 1:
        raise ValueError('Select an outstanding renewal claim')
    claim = selected.iloc[0]
    if claim['recorded_on'] > run_date.isoformat():
        raise ValueError('Cannot recheck a future claim')
    driver = records.loc[records['driver_id'] == claim['driver_id']].copy()
    expiry = parse_any(driver.iloc[0]['VL_Expiry_Date']) if len(driver) == 1 else None
    if expiry is None or expiry.isoformat() != claim['cycle_expiry']:
        raise ValueError('Driver or licence cycle has changed; review this claim manually')
    om = verify_worklist(driver, run_date, scenario_database=data_root/'analytics'/'demo_scenarios.sqlite3')
    tp = check_tpp_worklist(driver, run_date)
    combined = evaluate_combined_worklist(driver, om, tp, run_date, config)
    from .storage_access import backend_for_root
    backend=backend_for_root(data_root)
    # Save the observation and recheck under one lease, not two acquisitions.
    from .atomic_history import history_batch
    with history_batch(backend) if backend is not None else nullcontext():
        persist_workflow_history(data_root/'analytics'/'case_history.sqlite3',driver,om,tp,combined,run_date,config)
        outcome = combined.iloc[0]['Combined result']
        reason = combined.iloc[0]['Reason']
        with connect_database(database) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS rechecks (
                recheck_id INTEGER PRIMARY KEY AUTOINCREMENT, claim_event_id INTEGER,
                driver_id TEXT, cycle_expiry TEXT, checked_on TEXT, checked_at TEXT,
                outcome TEXT, reason TEXT)''')
            # Upgrade the original one-check-per-claim schema without losing past attempts.
            schema = db.execute("SELECT sql FROM sqlite_master WHERE name='rechecks'").fetchone()[0]
            if 'UNIQUE' in schema.upper():
                db.execute('ALTER TABLE rechecks RENAME TO rechecks_legacy')
                db.execute('''CREATE TABLE rechecks (
                    recheck_id INTEGER PRIMARY KEY AUTOINCREMENT, claim_event_id INTEGER,
                    driver_id TEXT,cycle_expiry TEXT,checked_on TEXT,checked_at TEXT,outcome TEXT,reason TEXT)''')
                db.execute('INSERT INTO rechecks SELECT * FROM rechecks_legacy')
                db.execute('DROP TABLE rechecks_legacy')
            db.execute('INSERT INTO rechecks(claim_event_id,driver_id,cycle_expiry,checked_on,checked_at,outcome,reason) VALUES (?,?,?,?,?,?,?)',
                       (int(event_id),claim['driver_id'],claim['cycle_expiry'],run_date.isoformat(),
                        audit_now_iso(),outcome,reason))
    return {'outcome':outcome,'reason':reason}
