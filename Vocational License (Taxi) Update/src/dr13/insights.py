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


def dashboard_data(data_root: Path, entities=ENTITIES) -> dict:
    cases, events = read_history(data_root/'analytics'/'case_history.sqlite3')
    empty = {'cases':pd.DataFrame(), 'drivers':pd.DataFrame(), 'observations':pd.DataFrame(),
             'sms':pd.DataFrame(), 'followups':pd.DataFrame(), 'exceptions':pd.DataFrame(columns=['Flag','Cases'])}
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
    return {'cases':case_frame,'drivers':drivers,'observations':events,
            'sms':pd.DataFrame(message_rows),'followups':followups,
            'exceptions':counts(pd.DataFrame(flags),'Flag','Cases')}
