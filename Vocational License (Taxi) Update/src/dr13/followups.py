"""Read-only follow-up plans from the configured DR-13 calendar."""
from datetime import date, timedelta
import hashlib

import pandas as pd
from cdg_common.dates import parse_any

COLUMNS = ['Plan ID', 'driver_id', 'Driver', 'Entity', 'Driver type', 'FMS expiry',
           'Action', 'Due date', 'Timing', 'Reason', 'Review note']
ACTIONS = {'CALL': 'Call driver', 'CONTACT_RELIEF_NOK': 'Contact relief driver / next of kin',
           'RECOVERY': 'Officer recovery review'}


def plan_followups(worklist: pd.DataFrame, combined: pd.DataFrame, run_date: date, config) -> pd.DataFrame:
    """Show planned actions, not completed tasks or assumed missed contacts.

    Only active pending-renewal cases receive the routine calendar. Other cases
    keep their evaluation-specific review routes. Relationship contacts and
    completed-action history are not available in this increment.
    """
    if worklist.empty:
        return pd.DataFrame(columns=COLUMNS)
    if not worklist['driver_id'].is_unique or not combined['driver_id'].is_unique:
        raise ValueError('Duplicate follow-up driver IDs')
    evaluations = combined.set_index('driver_id').to_dict('index')
    if set(evaluations) != set(worklist['driver_id']):
        raise ValueError('Every selected driver needs a combined evaluation')
    steps = config.reminder_steps('dr13', config.get('dr13.reminder_profile'))
    rows = []
    for driver in worklist.to_dict('records'):
        evaluation = evaluations[driver['driver_id']]
        if evaluation['Combined result'] != 'PENDING_RENEWAL' or str(driver.get('Status', '')).strip().upper() != 'ACTIVE':
            continue
        expiry = parse_any(driver['VL_Expiry_Date'])
        if expiry is None:
            continue
        for step in steps:
            name = step['step']
            if name not in ACTIONS:
                continue
            due = expiry - timedelta(days=int(step['offset_days']))
            if name == 'RECOVERY':                      # same date as the P7 vehicle return (weekend / PH rule)
                from .vehicle_returns import exit_deadline
                due = exit_deadline(expiry, config)
            timing = 'Due today' if due == run_date else 'Upcoming' if due > run_date else 'Date passed — completion unknown'
            if name == 'CONTACT_RELIEF_NOK':
                note = 'Relief/NOK relationships and contact details are not provided; officer must identify the contact.'
            elif name == 'RECOVERY':
                note = 'Exit deadline: record the vehicle return or handover in Outstanding cases.'
            else:
                mobile = driver.get('MOBILE1_N')
                note = ('Confirm contact details before calling.' if mobile is None or pd.isna(mobile) or not str(mobile).strip()
                        else 'Call is planned only; no call outcome has been recorded.')
            key = f"{driver['driver_id']}|{expiry.isoformat()}|{name}"
            rows.append({'Plan ID': hashlib.sha256(key.encode()).hexdigest()[:24], 'driver_id': driver['driver_id'],
                'Driver': driver['Name'], 'Entity': driver['Entity'], 'Driver type': driver.get('Driver_Type'),
                'FMS expiry': expiry, 'Action': ACTIONS[name], 'Due date': due, 'Timing': timing,
                'Reason': evaluation['Reason'], 'Review note': note})
    return pd.DataFrame(rows, columns=COLUMNS).sort_values(['Due date', 'Entity', 'Driver'], kind='stable').reset_index(drop=True)
