"""Read-only aggregates from saved synthetic PoC history, not current UI rows."""
import json
from pathlib import Path

import pandas as pd
from .case_history import read_history
from .fms_setup import ENTITIES
from .followup_history import read_followup_history
from .mock_moobicast import MockMoobicastGateway


def counts(frame, column, label='Count'):
    if frame.empty:
        return pd.DataFrame(columns=[column,label])
    return frame.groupby(column,dropna=False).size().reset_index(name=label)


RETURN_COLUMNS = ['Driver', 'Entity', 'Route', 'Outcome', 'Returned on', 'Officer', 'Note', 'Recorded at', 'Licence expiry']


def dashboard_data(data_root: Path, entities=ENTITIES, run_date=None, config=None) -> dict:
    cases, events = read_history(data_root/'analytics'/'case_history.sqlite3')
    empty = {'cases':pd.DataFrame(), 'drivers':pd.DataFrame(), 'observations':pd.DataFrame(),
             'sms':pd.DataFrame(), 'followups':pd.DataFrame(), 'exceptions':pd.DataFrame(columns=['Flag','Cases']),
             'returns':pd.DataFrame(columns=RETURN_COLUMNS), 'returns_due':0, 'returns_overdue':0}
    if cases.empty:
        return empty
    cases=cases.loc[cases['entity'].isin(entities)].copy()
    events=events.loc[events['case_id'].isin(cases['case_id'])].copy()
    latest=events.drop_duplicates('case_id',keep='last').set_index('case_id').to_dict('index')
    rows=[]
    for case in cases.to_dict('records'):
        observation=latest[case['case_id']]
        payload=json.loads(observation['payload'])
        features=payload['characteristics']
        rows.append({**case,'event_id':observation['event_id'],'Driver':features['name'],
            'Age band':features['age_band'],'Driver type':features['driver_type'] or 'Unknown',
            'Engagement status':features['engagement_status'] or 'Unknown',
            'Flags':payload['evaluation'].get('Flags',''),
            'OneMotoring outcome':payload['onemotoring']['enquiry_status'],
            'TPP outcome':payload['tpp']['enquiry_status']})
    from .officer_decisions import decision_history
    decisions=decision_history(data_root)
    if not decisions.empty:
        rejected={(r['driver_id'],r['old_expiry']) for r in decisions.to_dict('records') if r['status']=='REJECTED'}
        for row in rows:
            if (row['driver_id'],row['cycle_expiry']) in rejected and row['lifecycle']=='OPEN':
                row['current_outcome']='OFFICER_REJECTED'
    case_frame=pd.DataFrame(rows)
    if case_frame.empty:
        return empty
    # Profile counts each driver once, using their latest saved characteristics.
    drivers=case_frame.sort_values('event_id').drop_duplicates('driver_id',keep='last')
    cycle_keys={(row['driver_id'],row['cycle_expiry']) for row in rows}
    message_rows=[]
    for message in MockMoobicastGateway(data_root/'moobicast'/'messages.sqlite3').all_messages():
        tag=json.loads(message.tag)
        if (tag['driver_id'],tag['expiry']) in cycle_keys:
            message_rows.append({'driver_id':tag['driver_id'],'Cycle expiry':tag['expiry'],
                'Send type':'Demo override' if message.status=='SIMULATED_DEMO_SENT' else 'Scheduled simulation',
                'Sent at':message.sent_ts,'Outcome':message.status})
    followups=read_followup_history(data_root/'analytics'/'followups.sqlite3')
    if not followups.empty:
        followups=followups.loc[[ (r['driver_id'],r['cycle_expiry']) in cycle_keys for r in followups.to_dict('records')]]
    flags=[]
    for row in rows:
        for flag in set(part.strip() for part in row['Flags'].split(',') if part.strip()):
            flags.append({'Flag':flag})
    due, overdue = returns_due(data_root, case_frame, run_date, config)
    return {'cases':case_frame,'drivers':drivers,'observations':events,
            'sms':pd.DataFrame(message_rows),'followups':followups,
            'exceptions':counts(pd.DataFrame(flags),'Flag','Cases'),
            'returns':recorded_returns(data_root, case_frame), 'returns_due':due, 'returns_overdue':overdue}


def recorded_returns(data_root: Path, case_frame: pd.DataFrame) -> pd.DataFrame:
    """Vehicle returns recorded from Outstanding cases (ops.cases / ops.case_events), for the selected entities, newest first."""
    from .runtime import local_table_store
    from .vehicle_returns import OUTCOMES, WORKFLOW
    store = local_table_store(data_root)
    audit = store.read('ops.cases')
    if audit is None or audit.empty:
        return pd.DataFrame(columns=RETURN_COLUMNS)
    audit = audit.loc[(audit['workflow'] == WORKFLOW) & audit['status'].isin(list(OUTCOMES))]
    trail = store.read('ops.case_events')
    notes = {} if trail is None else trail.loc[trail['event_type'].isin(list(OUTCOMES))].set_index('case_id')['reason'].to_dict()
    renewals = case_frame.set_index('case_id').to_dict('index')
    rows = []
    for record in audit.to_dict('records'):
        attrs = json.loads(record['attrs'] or '{}')
        renewal = renewals.get(attrs.get('renewal_case_id'))
        if renewal is None:                      # another entity, or a case outside the saved history
            continue
        rows.append({'Driver': renewal['Driver'], 'Entity': renewal['entity'], 'Route': attrs.get('route'),
                     'Outcome': OUTCOMES[record['status']], 'Returned on': attrs.get('returned_on'),
                     'Officer': record['assigned_officer'], 'Note': notes.get(record['case_id'], ''),
                     'Recorded at': record['updated_at'], 'Licence expiry': attrs.get('cycle_expiry')})
    return pd.DataFrame(rows, columns=RETURN_COLUMNS).sort_values('Recorded at', ascending=False, kind='stable')


def returns_due(data_root: Path, case_frame: pd.DataFrame, run_date, config) -> tuple[int, int]:
    """Open cases whose vehicle return is due today or earlier, by the same rule as Outstanding cases; and how many are overdue."""
    if run_date is None:
        return 0, 0
    from .clients import create_fms_client
    from .vehicle_returns import OVERDUE, return_due
    drivers = create_fms_client(data_root).list_drivers().set_index('driver_id')['DOB'].to_dict()
    due = [return_due(case['current_outcome'], case['cycle_expiry'], drivers.get(case['driver_id']), run_date, config)
           for case in case_frame.loc[case_frame['lifecycle'] == 'OPEN'].to_dict('records')]
    due = [item for item in due if item is not None and item.due <= run_date]
    return len(due), sum(item.route == OVERDUE for item in due)
