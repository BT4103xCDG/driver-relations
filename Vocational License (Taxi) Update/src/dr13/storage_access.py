"""Switchable storage boundary. Remote errors never silently fall back to local data."""
import json
import os
from pathlib import Path
import sqlite3

import pandas as pd

PROJECT=Path(__file__).resolve().parents[2]      # the DR-13 folder; its work/ holds local settings
DATABASE_KEYS={'case_history.sqlite3':'cases','followups.sqlite3':'followups',
               'messages.sqlite3':'sms','officer_decisions.sqlite3':'decisions','demo_scenarios.sqlite3':'scenarios'}
_BACKENDS={}


def remote_settings():
    if os.environ.get('DR13_STORAGE_BACKEND')=='local': return None
    path=Path(os.environ.get('DR13_STORAGE_CONFIG',str(PROJECT/'work'/'databricks_storage.json')))
    if not path.exists():
        if os.environ.get('DR13_STORAGE_BACKEND')=='databricks':
            raise RuntimeError('Databricks storage has not been migrated and verified')
        return None
    settings=json.loads(path.read_text())
    active=settings.get('active') or os.environ.get('DR13_STORAGE_BACKEND')=='databricks'
    if not active: return None
    if not settings.get('verified'):
        raise RuntimeError('Databricks storage migration has not been verified')
    return settings


def backend_for_root(root=None):
    settings=remote_settings()
    if settings is None: return None
    key=json.dumps(settings,sort_keys=True)
    if key not in _BACKENDS:
        from .warehouse_backend import WarehouseBackend
        if settings.get('history_layout') == 'tables':
            from .dr10_storage import Dr10Backend
            _BACKENDS[key]=Dr10Backend(settings)
        else:
            _BACKENDS[key]=WarehouseBackend(settings)
    return _BACKENDS[key]


def database_key(path):
    name=Path(path).name
    if name not in DATABASE_KEYS: raise ValueError('Unknown DR-13 history database')
    return DATABASE_KEYS[name]


def database_exists(path):
    backend=backend_for_root()
    if backend is None:
        return Path(path).exists()
    key=database_key(path)
    if backend.state(key) is not None:
        return True
    from .direct_actions import enabled, action_rows
    return enabled(backend) and any(json.loads(payload).get(key)
        for payload in action_rows(backend)['payload'])


def connect_database(path,**kwargs):
    backend=backend_for_root()
    return sqlite3.connect(path,**kwargs) if backend is None else backend.connect(database_key(path))


def read_sql_frame(statement,connection):
    cursor=connection.execute(statement)
    return pd.DataFrame(cursor.fetchall(),columns=[column[0] for column in cursor.description])


def write_review_evidence(root,operation_id,payload):
    text=json.dumps(payload,default=str,indent=2)
    backend=backend_for_root(root)
    if backend is None:
        path=root/'analytics'/'review_evidence'/f'{operation_id}.json'
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(text)
        return str(path)
    return backend.put_artifact(operation_id,text)
