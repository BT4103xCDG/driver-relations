"""Explicit DR-13 processing. Screens load a prepared batch instead of rerunning it."""
from datetime import date
import hashlib
import copy
from functools import lru_cache
from contextlib import nullcontext
import json
from pathlib import Path
import uuid

import pandas as pd
from .activity_steps import (prepare_fms_worklist, verify_worklist, check_tpp_worklist,
                            evaluate_combined_worklist, persist_workflow_history)
from .portal_parser import parse_onemotoring_response
from .tpp_parser import parse_tpp_response
from .runtime import local_table_store, audit_now_iso
from .performance import traced_call
persist_workflow_history = traced_call("save verification observations", persist_workflow_history)

RESULTS_TABLE = 'dr13.workflow_results'
FMS_EXPORT_TABLE = 'dr13.fms_licence_records'
COLUMNS = ['scope_key','run_id','run_date','prepared_at','source_signature','payload']


def scope_key(day, days, entities):
    return hashlib.sha256(json.dumps([day.isoformat(),days,sorted(entities)]).encode()).hexdigest()


def source_signature(worklist):
    return hashlib.sha256(worklist.to_json(date_format='iso').encode()).hexdigest()


def run_workflow(project_root: Path, data_root: Path, day: date, days: int, entities, config):
    """Retrieve, parse, evaluate and save once. No messages or FMS updates are sent."""
    # Prepare both entities and all supported windows once; UI filters are local.
    days, entities = max(60,days), ['Comfort','CityCab']
    records, worklist, _ = prepare_fms_worklist(project_root,day,days,entities,data_root=data_root)
    om = verify_worklist(worklist,day,scenario_database=data_root/'analytics'/'demo_scenarios.sqlite3')
    tp = check_tpp_worklist(worklist,day)
    from .storage_access import backend_for_root
    backend=backend_for_root(data_root)
    # One lease covers the complete explicit save, rather than releasing and
    # reacquiring the same remote lock for each reporting table.
    with backend.lock() if backend is not None else nullcontext():
        if not worklist.empty:
            combined = evaluate_combined_worklist(worklist,om,tp,day,config)
            persist_workflow_history(data_root/'analytics'/'case_history.sqlite3',worklist,om,tp,combined,day,config)
        def serialise(rows):
            return [{k:v for k,v in row.items() if k!='parsed'} for row in rows]
        from .approvals import fingerprint
        payload = json.dumps({'onemotoring':serialise(om),'tpp':serialise(tp),
                              'fingerprints':{row['driver_id']:fingerprint(row) for row in worklist.to_dict('records')}},default=str)
        run_id = uuid.uuid4().hex
        scope = scope_key(day,days,entities)
        batch = pd.DataFrame([[scope,run_id,day.isoformat(),audit_now_iso(),source_signature(worklist),payload]],columns=COLUMNS)
        store = local_table_store(data_root)
        # Like DR-10 reporting.export_fms: publish a reporting copy, while the
        # local simulator remains the operational external-system stand-in.
        from .warehouse_backend import normal
        def reporting_signature(frame):
            if frame is None: return None
            values=[[normal(value) for value in row] for row in frame.itertuples(index=False,name=None)]
            values.sort(key=lambda row:json.dumps(row))
            return json.dumps({'columns':list(frame.columns),'rows':values},sort_keys=True)
        previous=store.read(FMS_EXPORT_TABLE)
        if reporting_signature(previous)!=reporting_signature(records):
            traced_call("publish FMS reporting copy",store.write)(FMS_EXPORT_TABLE,records)
        existing = store.read(RESULTS_TABLE,pd.DataFrame(columns=COLUMNS))
        # A small prepared batch per date/filter scope. Detailed observations remain
        # in the separately persisted case history, including every changed result.
        traced_call('save prepared results',store.write)(RESULTS_TABLE,pd.concat([existing.loc[existing['scope_key']!=scope],batch],ignore_index=True))
        return {'run_id':run_id,'drivers':len(worklist)}


def load_prepared(data_root, day, days, entities):
    frame = local_table_store(data_root).read(RESULTS_TABLE,pd.DataFrame(columns=COLUMNS))
    rows = frame.loc[frame['scope_key']==scope_key(day,max(60,days),['Comfort','CityCab'])]
    if rows.empty:
        return None
    if len(rows)!=1:
        raise RuntimeError('Ambiguous prepared workflow batch')
    result = rows.iloc[0].to_dict()
    result.update(copy.deepcopy(_parse_prepared(result.pop('payload'))))
    return result


def ensure_prepared(project_root, data_root, day, config, *, force=False):
    """Automatically prepare missing/stale results, never resend or approve."""
    prepared = load_prepared(data_root,day,60,['Comfort','CityCab'])
    _, current, _ = prepare_fms_worklist(project_root,day,60,['Comfort','CityCab'],data_root=data_root)
    from .approvals import fingerprint
    # Drivers who leave the window after approval can simply disappear from the
    # displayed batch. Do not rerun a bulk save just to remove completed cases.
    stale = prepared is not None and any(
        prepared['fingerprints'].get(row['driver_id']) != fingerprint(row)
        for row in current.to_dict('records'))
    if force or prepared is None or stale:
        run_workflow(project_root,data_root,day,60,['Comfort','CityCab'],config)
        prepared = load_prepared(data_root,day,60,['Comfort','CityCab'])
        if prepared is None:
            raise RuntimeError('Prepared verification results were not saved; refresh to retry')
    return prepared


@lru_cache(maxsize=8)
def _parse_prepared(encoded):
    # Saved payloads are immutable for a run. Widget changes need not parse every
    # driver's HTML again; callers receive copies because UI filters mutate lists.
    payload=json.loads(encoded)
    result={}
    result['fingerprints'] = payload.get('fingerprints',{})
    result['responses'] = [dict(row,parsed=parse_onemotoring_response(row['html']) if row['html'] else None)
                           for row in payload['onemotoring']]
    result['tpp_responses'] = [dict(row,queried_on=date.fromisoformat(row['queried_on']),
                                  parsed=parse_tpp_response(row['html']) if row['html'] else None)
                               for row in payload['tpp']]
    return result



def latest_review_results(data_root,worklist,responses,tpp_responses,day):
    """Officer review consumes saved individual rechecks without a bulk rerun."""
    from .case_history import read_history
    from cdg_common.dates import parse_any
    cases,events=read_history(data_root/'analytics'/'case_history.sqlite3')
    if cases.empty or events.empty:
        return responses,tpp_responses
    om={row['driver_id']:row for row in responses}
    tp={row['driver_id']:row for row in tpp_responses}
    latest=events.sort_values('event_id').drop_duplicates('case_id',keep='last').set_index('case_id')
    for driver in worklist.to_dict('records'):
        expiry=parse_any(driver['VL_Expiry_Date'])
        matching=cases.loc[(cases['driver_id']==driver['driver_id']) & (cases['cycle_expiry']==expiry.isoformat())]
        if len(matching)!=1 or matching.iloc[0]['case_id'] not in latest.index:
            continue
        event=latest.loc[matching.iloc[0]['case_id']]
        if event['observed_on']!=day.isoformat():
            continue
        payload=json.loads(event['payload'])
        for portal,index,parser in [('onemotoring',om,parse_onemotoring_response),('tpp',tp,parse_tpp_response)]:
            saved=payload[portal]
            row={'driver_id':driver['driver_id'],'Name':driver['Name'],'Entity':driver['Entity'],
                 'enquiry_status':saved['enquiry_status'],'html':saved.get('html'),
                 'parsed':parser(saved['html']) if saved.get('html') else None}
            if portal=='tpp': row['queried_on']=parse_any(saved.get('queried_on'))
            else: row['demo_scenario']=saved.get('demo_scenario')
            index[driver['driver_id']]=row
    return [om[row['driver_id']] for row in responses],[tp[row['driver_id']] for row in tpp_responses]
