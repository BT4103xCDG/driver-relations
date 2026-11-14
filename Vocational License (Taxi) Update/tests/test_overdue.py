"""Past-expiry drivers stay on the worklist while their renewal case is open, and the portal shows them as expired."""
from contextlib import closing
from datetime import date
from pathlib import Path
import sqlite3
import sys

import pandas as pd

ACTIVITY = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ACTIVITY.parent / 'Common'), str(ACTIVITY / 'src')]   # repo Common/ before any vendored copy

from cdg_common.dates import parse_any  # noqa: E402
from dr13.activity_steps import prepare_fms_worklist  # noqa: E402
from dr13.fms_input import seed_source  # noqa: E402
from dr13.fms_setup import initialise_local_fms  # noqa: E402
from dr13.mock_onemotoring import pending_demo_fixture, render_result  # noqa: E402

SEEDED_ON, LATER = date(2026, 10, 25), date(2026, 11, 5)


def open_cases(root: Path, rows: list[tuple[str, str, str]]):
    """rows: (driver_id, cycle_expiry, lifecycle), written with the app's case table layout."""
    path = root / 'analytics' / 'case_history.sqlite3'
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.execute('''CREATE TABLE cases (case_id TEXT PRIMARY KEY, driver_id TEXT NOT NULL, cycle_expiry TEXT NOT NULL,
                      entity TEXT, first_observed_on TEXT NOT NULL, last_observed_on TEXT NOT NULL,
                      current_outcome TEXT NOT NULL, renewal_first_observed_on TEXT, lifecycle TEXT NOT NULL DEFAULT 'OPEN')''')
        db.execute('''CREATE TABLE observations (event_id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL,
                      observed_on TEXT NOT NULL, captured_at TEXT NOT NULL, event_type TEXT NOT NULL, payload TEXT NOT NULL)''')
        db.executemany("INSERT INTO cases VALUES (?, ?, ?, 'Comfort', '2026-10-25', '2026-10-25', 'PENDING_RENEWAL', NULL, ?)",
                       [(f'DR13-{i}', driver, expiry, lifecycle) for i, (driver, expiry, lifecycle) in enumerate(rows)])
        db.commit()


def test_only_open_past_expiry_cases_join_the_worklist(tmp_path):
    initialise_local_fms(seed_source(ACTIVITY), tmp_path, run_date=SEEDED_ON)
    records, _, _ = prepare_fms_worklist(ACTIVITY.parent, SEEDED_ON, 60, data_root=tmp_path)
    expiry = records['VL_Expiry_Date'].map(parse_any)
    expired = records.loc[expiry.map(lambda d: d is not None and SEEDED_ON <= d < LATER)]
    chased, closed, never_chased = expired.iloc[0], expired.iloc[1], expired.iloc[2]
    open_cases(tmp_path, [(chased['driver_id'], parse_any(chased['VL_Expiry_Date']).isoformat(), 'OPEN'),
                          (closed['driver_id'], parse_any(closed['VL_Expiry_Date']).isoformat(), 'CLOSED')])

    _, worklist, _ = prepare_fms_worklist(ACTIVITY.parent, LATER, 7, data_root=tmp_path)
    ids = set(worklist['driver_id'])
    assert chased['driver_id'] in ids
    assert closed['driver_id'] not in ids and never_chased['driver_id'] not in ids
    row = worklist.loc[worklist['driver_id'] == chased['driver_id']].iloc[0]
    assert row['DAYS_TO_EXPIRY'] < 0
    assert worklist.iloc[0]['DAYS_TO_EXPIRY'] < 0          # the most overdue come first


def test_portal_shows_a_passed_expiry_as_expired():
    driver = {'NRIC': 'S1234567D', 'DOB': '1970-01-01', 'VL_Expiry_Date': '2026-10-28', 'driver_id': 'DRV_1'}
    fixture = pending_demo_fixture(driver)
    assert '<td>Valid</td>' in render_result(fixture, date(2026, 10, 28))
    assert '<td>Expired</td>' in render_result(fixture, date(2026, 10, 29))


def test_an_expired_licence_means_return_the_vehicle(tmp_path):
    from dr13.activity_steps import check_tpp_worklist, evaluate_combined_worklist, verify_worklist
    from dr13.runtime import build_runtime
    initialise_local_fms(seed_source(ACTIVITY), tmp_path, run_date=SEEDED_ON)
    records, _, _ = prepare_fms_worklist(ACTIVITY.parent, SEEDED_ON, 60, data_root=tmp_path)
    expiry = records['VL_Expiry_Date'].map(parse_any)
    expired = records.loc[expiry.map(lambda d: d is not None and SEEDED_ON <= d < LATER)]
    open_cases(tmp_path, [(r['driver_id'], parse_any(r['VL_Expiry_Date']).isoformat(), 'OPEN') for r in expired.to_dict('records')])
    _, worklist, _ = prepare_fms_worklist(ACTIVITY.parent, LATER, 0, data_root=tmp_path)
    worklist = worklist.loc[worklist['DAYS_TO_EXPIRY'] < 0]
    om = verify_worklist(worklist, LATER, scenario_database=tmp_path / 'analytics' / 'demo_scenarios.sqlite3')
    tp = check_tpp_worklist(worklist, LATER)
    combined = evaluate_combined_worklist(worklist, om, tp, LATER, build_runtime(ACTIVITY.parent).config)
    results = set(combined['Combined result'])
    # Each one either returns the vehicle, or renewed in time and only FMS is behind.
    assert results <= {'EXPIRED_NOT_RENEWED', 'READY_FOR_OFFICER_REVIEW', 'DL_INVALID', 'DL_MANUAL_REVIEW',
                       'DL_CLASS_REVIEW_REQUIRED', 'AGE_LIMIT_EXIT', 'MANUAL_REVIEW'}
    renewed = {r['driver_id'] for r in om if r['parsed'] and any(l.status == 'Valid' and l.expiry_date and l.expiry_date > LATER
                                                                    for l in r['parsed'].licences)}
    by_id = combined.set_index('driver_id')['Combined result']
    assert all(by_id[d] == 'EXPIRED_NOT_RENEWED' for d in set(by_id.index) - renewed)
    assert 'urgent' in combined.loc[combined['Combined result'] == 'EXPIRED_NOT_RENEWED', 'Next action'].iloc[0].lower()


def test_when_a_vehicle_return_is_due():
    from dr13.vehicle_returns import OVERDUE, P6, P7, P8, return_due
    today, expiry = date(2026, 10, 25), date(2026, 12, 24)
    assert return_due('DL_INVALID', expiry, '1970-01-01', today) == (P6, today)          # immediately
    assert return_due('VL_INVALID', expiry, '1970-01-01', today).route == P6
    assert return_due('PENDING_RENEWAL', expiry, '1970-01-01', today) == (P7, date(2026, 12, 23))   # 1 day before expiry
    assert return_due('NOT_ELIGIBLE_RENEWAL', expiry, '1970-01-01', today).route == P7
    assert return_due('AGE_LIMIT_EXIT', expiry, '1951-11-30', today) == (P8, date(2026, 11, 30))    # turns 75 first
    assert return_due('AGE_LIMIT_EXIT', expiry, '1951-12-30', today) == (P8, expiry)               # licence ends first
    assert return_due('EXPIRED_NOT_RENEWED', date(2026, 10, 20), '1970-01-01', today) == (OVERDUE, date(2026, 10, 20))
    assert return_due('READY_FOR_OFFICER_REVIEW', expiry, '1970-01-01', today) is None              # renewed: keeps the car
    assert return_due('MANUAL_REVIEW', expiry, '1970-01-01', today) is None


def test_recording_a_vehicle_return_closes_the_case(tmp_path):
    import pytest
    from dr13.vehicle_returns import record_vehicle_return
    initialise_local_fms(seed_source(ACTIVITY), tmp_path, run_date=SEEDED_ON)
    records, _, _ = prepare_fms_worklist(ACTIVITY.parent, SEEDED_ON, 60, data_root=tmp_path)
    expiry = records['VL_Expiry_Date'].map(parse_any)
    expired = records.loc[expiry.map(lambda d: d is not None and SEEDED_ON <= d < LATER)]
    later = records.loc[expiry.map(lambda d: d is not None and d > LATER + pd.Timedelta(days=5))]
    driver, handed, renewing = expired.iloc[0], expired.iloc[1], later.iloc[0]
    open_cases(tmp_path, [(r['driver_id'], parse_any(r['VL_Expiry_Date']).isoformat(), 'OPEN') for r in (driver, handed, renewing)])
    database = tmp_path / 'analytics' / 'case_history.sqlite3'
    with closing(sqlite3.connect(database)) as db:
        db.execute("UPDATE cases SET current_outcome='EXPIRED_NOT_RENEWED' WHERE case_id='DR13-0'")
        db.execute("UPDATE cases SET current_outcome='DL_INVALID' WHERE case_id='DR13-1'")
        db.commit()

    with pytest.raises(ValueError, match='officer'):
        record_vehicle_return(tmp_path, 'DR13-0', LATER, LATER, officer=' ')
    with pytest.raises(ValueError, match='after today'):
        record_vehicle_return(tmp_path, 'DR13-0', date(2026, 11, 6), LATER, officer='officer.tan')
    with pytest.raises(ValueError, match='not due until'):                 # P7, still days before the exit deadline
        record_vehicle_return(tmp_path, 'DR13-2', LATER, LATER, officer='officer.tan')

    assert record_vehicle_return(tmp_path, 'DR13-0', LATER, LATER, officer='officer.tan', note='Ubi depot')['status'] == 'VEHICLE_RETURNED'
    assert record_vehicle_return(tmp_path, 'DR13-0', LATER, LATER, officer='officer.tan')['status'] == 'ALREADY_RECORDED'
    assert record_vehicle_return(tmp_path, 'DR13-1', LATER, LATER, officer='officer.tan', outcome='HANDED_OVER')['route'] == 'P6 invalid licence'
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT case_id, lifecycle FROM cases ORDER BY case_id").fetchall() == [
            ('DR13-0', 'CLOSED'), ('DR13-1', 'CLOSED'), ('DR13-2', 'OPEN')]
    events = pd.read_parquet(tmp_path / 'tables' / 'ops' / 'case_events.parquet')
    assert list(events.loc[events['workflow'] == 'dr13_vehicle_return', 'event_type']) == [
        'CASE_OPENED', 'VEHICLE_RETURNED', 'CASE_OPENED', 'HANDED_OVER']
    _, worklist, _ = prepare_fms_worklist(ACTIVITY.parent, LATER, 0, data_root=tmp_path)
    assert driver['driver_id'] not in set(worklist['driver_id'])      # no more daily portal checks


def test_an_invalid_driving_licence_outranks_an_age_exit():
    from dr13.combined_evaluation import evaluate_combined
    from dr13.evaluation import Evaluation
    from dr13.tpp_parser import ParsedTppResponse
    age_exit = Evaluation('AGE_LIMIT_EXIT', 'Driver is 75 or older.', 'Agree the last driving day.', ('AGE_LIMIT_EXIT',), 75, 75)
    fields = ParsedTppResponse.__dataclass_fields__
    suspended = ParsedTppResponse(**{name: ([] if name in ('classes', 'issues') else None) for name in fields} | {'status': 'Suspended'})
    result = evaluate_combined(age_exit, suspended, LATER, enquiry_status='RESPONSE_RECEIVED', queried_on=LATER, accepted_classes=('3', '3A'))
    assert result.outcome == 'DL_INVALID'


def test_a_suspended_taxi_licence_outranks_an_age_exit():
    from dr13.evaluation import evaluate_vl
    from dr13.portal_parser import ParsedLicence, ParsedResponse
    driver = {'DOB': '1950-01-01', 'VL_Expiry_Date': '2026-12-24'}          # 76: an age exit
    suspended = ParsedResponse((ParsedLicence("Taxi Driver's Vocational Licence (TDVL)", 'Suspended', date(2026, 12, 24), '24-12-2026'),),
                               'Eligible', LATER, ())
    result = evaluate_vl(driver, suspended, LATER)
    assert result.outcome == 'VL_INVALID'
    assert 'AGE_LIMIT_EXIT' in result.flags                                  # the age exit is still recorded as a flag
