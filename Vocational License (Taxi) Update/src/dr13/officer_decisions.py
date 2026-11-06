"""Audited local PoC decisions with recoverable approved updates and case closure."""
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

import pandas as pd
from cdg_common.cases import CaseBook, EVENTS_TABLE
from .runtime import local_table_store
from .approvals import propose_vl_update, approve_vl_update, MACHINE, WORKFLOW, SingaporeClock
from .clients import create_fms_client
from .fms_updates import apply_expiry_update


from .runtime import audit_now_iso

from .storage_access import connect_database, database_exists, read_sql_frame

def decision_history(data_root: Path) -> pd.DataFrame:
    path=data_root/'analytics'/'officer_decisions.sqlite3'
    if not database_exists(path): return pd.DataFrame()
    with connect_database(path) as db:
        return read_sql_frame('SELECT operation_id,driver_id,old_expiry,new_expiry,decision,officer,note,status,recorded_at FROM decisions ORDER BY recorded_at',db)


def submit_decision(data_root: Path, driver_id: str, old_expiry: str, new_expiry: str,
                    run_date: date, config, *, decision: str, officer: str, note: str,
                    evidence_confirmed: bool, medical_confirmed: bool = False) -> dict:
    from .activity_steps import verify_worklist, check_tpp_worklist, officer_review_cases, persist_workflow_history, evaluate_combined_worklist
    officer,note=officer.strip(),note.strip()
    if decision not in {'APPROVE','REJECT'}: raise ValueError('Choose Approve or Reject')
    if not officer or officer.casefold() in {'system','bot'} or not note:
        raise ValueError('Officer name and review notes are required')
    op=hashlib.sha256(f'{driver_id}|{old_expiry}|{new_expiry}|{decision}'.encode()).hexdigest()
    analytics=data_root/'analytics'
    analytics.mkdir(parents=True,exist_ok=True)
    database=analytics/'officer_decisions.sqlite3'
    with connect_database(database,timeout=30) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS decisions (
            operation_id TEXT PRIMARY KEY, driver_id TEXT,old_expiry TEXT,new_expiry TEXT,
            decision TEXT,officer TEXT,note TEXT,status TEXT,recorded_at TEXT,
            evidence_uri TEXT,proposal_id TEXT,approval_id TEXT)''')
        db.execute('BEGIN IMMEDIATE')
        prior=db.execute('SELECT status,evidence_uri,proposal_id,approval_id,officer FROM decisions WHERE operation_id=?',(op,)).fetchone()
        if prior and prior[0] in {'UPDATED','REJECTED'}:
            return {'status':prior[0],'duplicate':True}
        if prior:
            if prior[4] != officer: raise ValueError('Resume this pending decision using its original officer name')
            evidence_path=Path(prior[1])
        else:
            records=create_fms_client(data_root).list_drivers()
            driver=records.loc[records['driver_id']==driver_id].copy()
            if len(driver)!=1: raise ValueError('Driver no longer exists in FMS')
            if pd.Timestamp(driver.iloc[0]['VL_Expiry_Date']).date().isoformat()!=old_expiry:
                raise ValueError('FMS expiry changed; refresh and review again')
            om=verify_worklist(driver,run_date,scenario_database=analytics/'demo_scenarios.sqlite3')
            tp=check_tpp_worklist(driver,run_date)
            review=officer_review_cases(driver,om,tp,run_date,config)[0]
            if not review['ready'] or review['new_expiry'].isoformat()!=new_expiry:
                raise ValueError('Fresh portal or age/class checks no longer support this proposed update')
            if decision=='APPROVE' and not evidence_confirmed:
                raise ValueError('Confirm inspection of both portal responses')
            if decision=='APPROVE' and review['medical_required'] and not medical_confirmed:
                raise ValueError('Confirm review of the simulated medical requirements')
            combined=evaluate_combined_worklist(driver,om,tp,run_date,config)
            persist_workflow_history(analytics/'case_history.sqlite3',driver,om,tp,combined,run_date,config)
            payload={'simulated':True,'officer':officer,'note':note,'decision':decision,
                'run_date':run_date.isoformat(),'old_expiry':old_expiry,'new_expiry':new_expiry,
                'evidence_confirmed':evidence_confirmed,'medical_confirmed':medical_confirmed,
                'onemotoring_html':om[0]['html'],'tpp_html':tp[0]['html'],
                'combined':combined.to_dict('records')}
            from .storage_access import write_review_evidence
            evidence_path=write_review_evidence(data_root,op,payload)
            status='REJECTED' if decision=='REJECT' else 'PENDING'
            db.execute('INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                (op,driver_id,old_expiry,new_expiry,decision,officer,note,status,
                 audit_now_iso(),str(evidence_path),None,None))
            db.commit()  # Durable intent before FMS writes; retry resumes the same operation.
            if decision=='REJECT': return {'status':'REJECTED','duplicate':False}
            db.execute('BEGIN IMMEDIATE')
        store=local_table_store(data_root)
        proposal_id=prior[2] if prior else None
        approval_id=prior[3] if prior else None
        if not proposal_id:
            proposal_id=propose_vl_update(store,driver_id,new_expiry,str(evidence_path),vl_status='VALID',dl_status='VALID')
        book=CaseBook(store,WORKFLOW,MACHINE,SingaporeClock())
        state=book.get(proposal_id)['status']
        if not approval_id:
            if state=='PROPOSED':
                approval_id=approve_vl_update(store,proposal_id,officer)
            elif state in {'APPROVED','UPDATED'}:
                events=store.require(EVENTS_TABLE)
                approved=events.loc[(events['case_id']==proposal_id)&(events['event_type']=='APPROVED')]
                if len(approved)!=1: raise ValueError('Approval audit is ambiguous; inspect before retrying')
                approval_id=approved.iloc[0]['approval_id']
            else: raise ValueError('Proposal is not available for approval')
        db.execute('UPDATE decisions SET proposal_id=?,approval_id=? WHERE operation_id=?',(proposal_id,approval_id,op))
        db.commit()
        db.execute('BEGIN IMMEDIATE')
        apply_expiry_update(store,driver_id,new_expiry,approval_id,actor=officer)
        # Closure follows a successful update only; retry safely completes an interrupted closure.
        case_id='DR13-'+hashlib.sha256(f'{driver_id}|{old_expiry}'.encode()).hexdigest()[:24]
        with connect_database(analytics/'case_history.sqlite3') as history:
            history.execute("UPDATE cases SET lifecycle='CLOSED' WHERE case_id=?",(case_id,))
        db.execute("UPDATE decisions SET status='UPDATED' WHERE operation_id=?",(op,))
    return {'status':'UPDATED','duplicate':False}
