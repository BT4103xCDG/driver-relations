"""Saved open renewal cycles, independent of the current expiry-window query."""
from datetime import date, timedelta
import json
from pathlib import Path

import pandas as pd
from cdg_common.dates import parse_any
from .case_history import read_history
from .fms_setup import ENTITIES
from .followup_history import read_followup_history
from .mock_moobicast import MockMoobicastGateway
from .rechecks import pending_rechecks
from .vehicle_returns import ACTIONS, return_due

COLUMNS = ['Case ID', 'driver_id', 'Driver', 'Entity', 'Cycle expiry', 'Latest result', 'First observed',
           'Last checked', 'Freshness', 'Window position', 'Days to cycle expiry', 'Next action',
           'Review note', 'Return route', 'Return due', 'Renewal reported', 'Scheduled SMS count', 'Demo SMS count', 'Follow-up entries', 'Latest follow-up']


def outstanding_cases(data_root: Path, records: pd.DataFrame, run_date: date,
                       days_ahead: int = 7, entities=ENTITIES, config=None) -> pd.DataFrame:
    """View only: no FMS writes, automatic closure or automatic portal rechecks.

    A saved case is a driver + old FMS expiry cycle. If FMS changes, keep the case
    for reconciliation rather than silently attaching it to the new cycle.
    """
    if days_ahead < 0:
        raise ValueError('Expiry window cannot be negative')
    cases, events = read_history(data_root/'analytics'/'case_history.sqlite3')
    if cases.empty:
        return pd.DataFrame(columns=COLUMNS)
    if not records['driver_id'].is_unique:
        raise ValueError('Duplicate FMS driver IDs')
    drivers = records.set_index('driver_id').to_dict('index')
    latest = events.drop_duplicates('case_id', keep='last').set_index('case_id').to_dict('index')
    followups = read_followup_history(data_root/'analytics'/'followups.sqlite3')
    claims = pending_rechecks(data_root/'analytics'/'followups.sqlite3')
    messages = MockMoobicastGateway(data_root/'moobicast'/'messages.sqlite3').all_messages()
    sms_counts = {}
    for message in messages:
        tag = json.loads(message.tag)
        key = (tag['driver_id'],tag['expiry'])
        counts = sms_counts.setdefault(key, {'scheduled':0,'demo':0})
        counts['demo' if message.status == 'SIMULATED_DEMO_SENT' else 'scheduled'] += 1
    from .officer_decisions import decision_history
    decisions=decision_history(data_root)
    rejections={} if decisions.empty else {(r['driver_id'],r['old_expiry']):r['note'] for r in decisions.to_dict('records') if r['status']=='REJECTED'}
    rows=[]
    for case in cases.to_dict('records'):
        if case['lifecycle'] != 'OPEN' or case['entity'] not in entities:
            continue
        event = latest.get(case['case_id'])
        if event is None:
            continue
        snapshot = json.loads(event['payload'])
        characteristics = snapshot['characteristics']
        evaluation = snapshot['evaluation']
        expiry = parse_any(case['cycle_expiry'])
        driver = drivers.get(case['driver_id'])
        next_action = evaluation['Next action']
        review = ''
        if driver is None:
            review = 'Driver no longer available in the current FMS selection; reconcile manually.'
        elif parse_any(driver['VL_Expiry_Date']) != expiry:
            review = 'FMS expiry changed since this cycle was opened; reconcile before closing or updating.'
        elif str(driver.get('Status', '')).strip().upper() != 'ACTIVE':
            review = 'Current FMS engagement status is not ACTIVE; officer review needed.'
        checked = parse_any(case['last_observed_on'])
        freshness = 'Checked today' if checked == run_date else 'Recheck needed' if checked < run_date else 'Future observation — review demo date'
        # Once a vehicle return is due (P6, P7, P8 or overdue), that is the next action; other notes stay in the Review note column.
        due = return_due(case['current_outcome'], expiry, driver.get('DOB') if driver else None, run_date, config)
        urgent = due is not None and due.due <= run_date
        if urgent:
            next_action = ACTIONS[due.route]
        elif review:
            next_action = review
        elif freshness != 'Checked today':
            next_action = 'Obtain a current portal check before relying on the saved result. ' + next_action
        key=(case['driver_id'],case['cycle_expiry'])
        cycle_followups = (followups.loc[(followups['driver_id']==key[0]) & (followups['cycle_expiry']==key[1])]
                           if not followups.empty else followups)
        cycle_claims = (claims.loc[(claims['driver_id']==key[0]) & (claims['cycle_expiry']==key[1])]
                        if not claims.empty else claims)
        # A renewal claim is rechecked automatically when recorded, and the regular portal checks continue
        # (the As-Is "repeat check" loop). An unconfirmed claim keeps the normal next step; it is only flagged.
        latest_result=case['current_outcome']
        if key in rejections:
            latest_result='OFFICER_REJECTED'
            next_action='Review officer rejection before proposing another FMS change.'
            review='Officer rejection: '+rejections[key]
        counts=sms_counts.get(key,{'scheduled':0,'demo':0})
        position = 'Past expiry' if expiry < run_date else 'Within selected window' if expiry <= run_date+timedelta(days=days_ahead) else 'Beyond selected window'
        rows.append({'Case ID':case['case_id'],'driver_id':case['driver_id'],
            'Driver':characteristics['name'],'Entity':case['entity'],'Cycle expiry':expiry,
            'Latest result':latest_result,'First observed':case['first_observed_on'],
            'Last checked':case['last_observed_on'],'Freshness':freshness,'Window position':position,
            'Days to cycle expiry':(expiry-run_date).days,'Next action':next_action,'Review note':review,
            'Return route':due.route if due else '','Return due':due.due if due else None,
            'Renewal reported':'Yes' if not cycle_claims.empty else 'No',
            'Scheduled SMS count':counts['scheduled'],'Demo SMS count':counts['demo'],
            'Follow-up entries':len(cycle_followups),
            'Latest follow-up':cycle_followups.iloc[-1]['outcome'] if not cycle_followups.empty else 'None recorded'})
    return pd.DataFrame(rows,columns=COLUMNS).sort_values(['Cycle expiry','Entity','Driver'],kind='stable').reset_index(drop=True)
