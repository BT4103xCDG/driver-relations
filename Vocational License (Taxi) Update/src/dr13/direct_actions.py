"""Append a complete routine action once; replay it over existing history.

Existing tables are checkpoints, never replaced during activation. Each action
contains row changes for all its history resources, so a portal recheck cannot
save its outcome without its evidence. Approval uses the existing recovery path.
"""
from contextlib import contextmanager
from functools import wraps
import json
import sqlite3
import time
import uuid

import pandas as pd

from .warehouse_backend import HistoryConnection, ident, normal, sqlite_state

TABLE = 'workflow_actions'
MARKER = '_direct_applied'
RESOURCES = {'cases','followups','sms','scenarios'}


def enabled(backend):
    return backend is not None and getattr(backend,'settings',{}).get('routine_write_mode') == 'direct'


def action_rows(backend):
    return backend.query('SELECT action_id,payload FROM '+backend.table(TABLE)+
                         ' ORDER BY saved_at,action_id')


def materialize(backend, key, tables):
    """Replay immutable actions not yet included in this resource's checkpoint."""
    if key not in RESOURCES:
        return tables
    rows=[row for row in action_rows(backend).to_dict('records')
          if json.loads(row['payload']).get(key)]
    if not tables and not rows:
        return []
    with sqlite3.connect(':memory:') as db:
        for item in tables:
            db.execute(item['ddl'])
            if item['rows']:
                db.executemany('INSERT INTO '+ident(item['name'])+' VALUES ('+
                               ','.join('?' for _ in item['columns'])+')',item['rows'])
        db.execute('CREATE TABLE IF NOT EXISTS '+ident(MARKER)+' (action_id TEXT PRIMARY KEY)')
        for row in rows:
            if db.execute('SELECT 1 FROM '+ident(MARKER)+' WHERE action_id=?',
                          (row['action_id'],)).fetchone():
                continue
            changes=json.loads(row['payload']).get(key,[])
            for item in changes:
                db.execute(item['ddl'].replace('CREATE TABLE ', 'CREATE TABLE IF NOT EXISTS ',1))
                for values in item['inserts']:
                    db.execute('INSERT OR IGNORE INTO '+ident(item['name'])+' ('+
                               ','.join(map(ident,item['columns']))+') VALUES ('+
                               ','.join('?' for _ in values)+')',values)
                for update in item['updates']:
                    columns=list(update['values'])
                    db.execute('UPDATE '+ident(item['name'])+' SET '+
                               ','.join(ident(c)+'=?' for c in columns)+' WHERE '+
                               ' AND '.join(ident(c)+'=?' for c in item['keys']),
                               list(update['values'].values())+update['key'])
            if changes:
                db.execute('INSERT INTO '+ident(MARKER)+' VALUES (?)',(row['action_id'],))
        return sqlite_state(db)


def changes(before, after):
    old={item['name']:item for item in before}
    result=[]
    for item in after:
        if item['name']==MARKER:
            continue
        previous=old.get(item['name'])
        if previous and previous['columns']!=item['columns']:
            raise RuntimeError('Set up history schema changes before using direct actions')
        with sqlite3.connect(':memory:') as db:
            db.execute(item['ddl'])
            info=db.execute('PRAGMA table_info('+ident(item['name'])+')').fetchall()
        keys=[c[1] for c in sorted(info,key=lambda c:c[5]) if c[5]]
        if not keys:
            raise RuntimeError('Direct action history requires primary keys')
        positions=[item['columns'].index(c) for c in keys]
        def index(rows):
            return {tuple(normal(row[p]) for p in positions):row for row in rows}
        prior=index(previous['rows'] if previous else [])
        current=index(item['rows'])
        if prior.keys()-current.keys():
            raise RuntimeError('Direct actions cannot delete history')
        inserts=[];updates=[]
        for identity,row in current.items():
            if identity not in prior:
                inserts.append(row)
            else:
                values={c:row[i] for i,c in enumerate(item['columns'])
                        if normal(row[i])!=normal(prior[identity][i])}
                if values:
                    updates.append({'key':list(identity),'values':values})
        if inserts or updates:
            result.append(dict(name=item['name'],ddl=item['ddl'],columns=item['columns'],
                               keys=keys,inserts=inserts,updates=updates))
    return result


class ActionConnection(HistoryConnection):
    def __init__(self, backend, key):
        super().__init__(backend,key)
        self.before=sqlite_state(self.connection)

    def execute(self, sql, parameters=()):
        was_in_transaction=self.connection.in_transaction
        cursor=self.connection.execute(sql,parameters)
        # Allocate INTEGER ids from nanosecond time instead of each client's
        # cached AUTOINCREMENT maximum. They remain compatible with int() callers.
        if sql.lstrip().upper().startswith('CREATE TABLE') or sql.lstrip().upper().startswith('BEGIN'):
            if self.connection.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
                for name, in self.connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE '%AUTOINCREMENT%'").fetchall():
                    seed=max(time.time_ns(),getattr(self.backend._thread,'action_sequence',0)+1)
                    self.backend._thread.action_sequence=seed
                    self.connection.execute('UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name=?',(seed,name))
                    if not self.connection.execute('SELECT 1 FROM sqlite_sequence WHERE name=?',(name,)).fetchone():
                        self.connection.execute('INSERT INTO sqlite_sequence(name,seq) VALUES (?,?)',(name,seed))
                if not was_in_transaction and not sql.lstrip().upper().startswith('BEGIN'):
                    self.connection.commit()
        return cursor

    def commit(self):
        self.connection.commit()
        after=sqlite_state(self.connection)
        delta=changes(self.before,after)
        if delta:
            pending=self.backend._thread.direct_action
            if self.key in pending:
                raise RuntimeError('A routine action must commit each resource only once')
            pending[self.key]=delta


@contextmanager
def action(backend):
    if not enabled(backend) or getattr(backend._thread,'direct_action',None) is not None:
        yield
        return
    # Serializes sessions in this app process. Other processes append their own
    # immutable actions; they never overwrite an existing resource snapshot.
    with backend._mutex:
        backend._thread.direct_action={}
        try:
            yield
            payload=backend._thread.direct_action
            if not payload:
                return
            serialized=json.dumps(payload,separators=(',',':'),default=str)
            if len(serialized.encode())>8_000_000:
                raise RuntimeError('Routine action is too large; no write attempted')
            action_id=uuid.uuid4().hex
            read_sql='SELECT action_id,payload FROM '+backend.table(TABLE)+' ORDER BY saved_at,action_id'
            hit=backend.read_cache.get(read_sql)
            frame=hit[1].copy(deep=True) if hit else None
            backend.query('INSERT INTO '+backend.table(TABLE)+
                          ' (action_id,saved_at,payload) VALUES (:id,current_timestamp(),:payload)',
                          parameters=[{'name':'id','type':'STRING','value':action_id},
                                      {'name':'payload','type':'STRING','value':serialized}])
            if frame is not None:
                entry=(time.monotonic(),pd.concat([frame,pd.DataFrame([
                    {'action_id':action_id,'payload':serialized}])],ignore_index=True))
                backend._read_cache[read_sql]=entry
                backend.read_cache[read_sql]=entry
        except BaseException:
            # An interrupted acknowledgement may still have committed remotely.
            # The next attempt must reload rather than repeat from a stale cache.
            backend.clear_read_cache()
            raise
        finally:
            backend._thread.direct_action=None


def routine_action(function):
    @wraps(function)
    def wrapped(*args,**kwargs):
        from .storage_access import backend_for_root
        with action(backend_for_root()):
            return function(*args,**kwargs)
    return wrapped
