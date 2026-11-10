"""Saved officer-entered simulated follow-up outcomes; never verifies renewal."""
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

import pandas as pd

OUTCOMES = {
    'Call driver': ['Reached driver', 'No answer', 'Driver says renewed', 'Driver needs help'],
    'Contact relief driver / next of kin': ['Contacted relevant person', 'No answer', 'Driver says renewed', 'Contact details unavailable'],
    'Officer recovery review': ['Reviewed — further action needed', 'Reviewed — no recovery action taken', 'Driver says renewed'],
}


from .runtime import audit_now_iso

from .storage_access import connect_database, database_exists, read_sql_frame
from .direct_actions import routine_action

def read_followup_history(database: Path) -> pd.DataFrame:
    if not database_exists(database):
        return pd.DataFrame()
    with connect_database(database) as db:
        return read_sql_frame('SELECT * FROM followup_events ORDER BY event_id', db)


@routine_action
def record_outcome(database: Path, plans: pd.DataFrame, plan_id: str, run_date: date,
                   officer: str, outcome: str, note: str) -> bool:
    matched = plans.loc[plans['Plan ID'] == plan_id]
    if len(matched) != 1:
        raise ValueError('Select a current eligible follow-up plan')
    row = matched.iloc[0]
    if row['Due date'] > run_date:
        raise ValueError('Future actions cannot be recorded as performed yet')
    officer, note = officer.strip(), note.strip()
    if not officer or officer.casefold() in {'system', 'bot'}:
        raise ValueError('Enter the officer name')
    if not note:
        raise ValueError('Enter a short note describing the simulated follow-up')
    if outcome not in OUTCOMES.get(row['Action'], []):
        raise ValueError('Choose an outcome valid for this action')
    status = 'RECHECK_REQUIRED' if outcome == 'Driver says renewed' else 'FOLLOW_UP_REQUIRED'
    # Exact double submissions on the same business date are ignored.
    key = hashlib.sha256(json.dumps([plan_id, run_date.isoformat(), officer, outcome, note]).encode()).hexdigest()
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    with connect_database(database) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS followup_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT, submission_key TEXT UNIQUE NOT NULL,
            plan_id TEXT NOT NULL, driver_id TEXT NOT NULL, driver TEXT NOT NULL, entity TEXT NOT NULL,
            cycle_expiry TEXT NOT NULL, action TEXT NOT NULL, due_date TEXT NOT NULL,
            recorded_on TEXT NOT NULL, recorded_at TEXT NOT NULL, officer TEXT NOT NULL,
            outcome TEXT NOT NULL, note TEXT NOT NULL, status TEXT NOT NULL, simulated INTEGER NOT NULL)''')
        cursor = db.execute('''INSERT OR IGNORE INTO followup_events
            (submission_key,plan_id,driver_id,driver,entity,cycle_expiry,action,due_date,recorded_on,
             recorded_at,officer,outcome,note,status,simulated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (key,plan_id,row['driver_id'],row['Driver'],row['Entity'],row['FMS expiry'].isoformat(),
             row['Action'],row['Due date'].isoformat(),run_date.isoformat(),
             audit_now_iso(),officer,outcome,note,status,1))
        return cursor.rowcount == 1


def with_recorded_outcomes(plans: pd.DataFrame, history: pd.DataFrame) -> pd.DataFrame:
    result = plans.copy()
    if history.empty:
        result['Latest outcome'] = 'Not recorded'
        return result
    latest = history.drop_duplicates('plan_id', keep='last').set_index('plan_id')
    result['Latest outcome'] = result['Plan ID'].map(latest['outcome']).fillna('Not recorded')
    past_recorded = (result['Timing'] == 'Date passed — completion unknown') & (result['Latest outcome'] != 'Not recorded')
    result.loc[past_recorded,'Timing'] = 'Date passed — outcome recorded'
    result.loc[result['Latest outcome'] != 'Not recorded','Review note'] = 'See recorded outcome below; further action or verification may still be required.'
    return result
