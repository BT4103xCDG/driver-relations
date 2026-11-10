"""Explicit fictional portal progression, scoped to driver and FMS expiry cycle."""
from datetime import datetime
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from cdg_common.dates import parse_any
from .mock_onemotoring import scenario_for_driver

SCENARIOS = {'pending_renewal': 'Valid, unchanged expiry', 'renewed': 'Valid, extended expiry',
             'expired_not_eligible': 'Valid, unchanged expiry, not eligible'}


from .runtime import audit_now_iso

from .storage_access import connect_database, database_exists, read_sql_frame
from .direct_actions import routine_action

def scenario_settings(database: Path) -> dict:
    if not database_exists(database):
        return {}
    with connect_database(database) as db:
        return {(driver, expiry): scenario for driver, expiry, scenario in
                db.execute('SELECT driver_id,cycle_expiry,scenario FROM portal_scenarios')}


def selected_scenario(driver: dict, settings: dict) -> str:
    expiry = parse_any(driver['VL_Expiry_Date'])
    return settings.get((driver['driver_id'], expiry.isoformat()), scenario_for_driver(driver))


@routine_action
def set_demo_scenario(database: Path, driver: dict, scenario: str):
    if scenario not in SCENARIOS:
        raise ValueError('Unknown demo scenario')
    expiry = parse_any(driver['VL_Expiry_Date'])
    if expiry is None:
        raise ValueError('A valid FMS expiry is needed to identify the demo cycle')
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    with connect_database(database) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS portal_scenarios (
            driver_id TEXT, cycle_expiry TEXT, scenario TEXT, changed_at TEXT,
            PRIMARY KEY(driver_id,cycle_expiry))''')
        db.execute('INSERT INTO portal_scenarios VALUES (?,?,?,?) ON CONFLICT(driver_id,cycle_expiry) DO UPDATE SET scenario=excluded.scenario,changed_at=excluded.changed_at',
                   (driver['driver_id'],expiry.isoformat(),scenario,audit_now_iso()))
