"""Single-request history commits using Databricks native atomic transactions.

No tables or table features are modified by this module. Activation requires an
explicit compatibility report for every table the transaction may write.
"""
import copy
from contextlib import contextmanager
import json
import sqlite3
import time
import uuid

import pandas as pd
from .warehouse_backend import HistoryConnection, sqlite_state, digest, ident, literal, normal
from .dr10_storage import table_digest


def atomic_enabled(backend):
    return backend.settings.get('history_write_mode') == 'atomic'


def _plan_history(backend,key,tables,expected):
    cached=backend._database_cache.get(key)
    if expected is None:
        before=[]
    elif cached is None or cached[0]!=expected:
        raise RuntimeError('History snapshot unavailable; refresh before saving')
    else:
        before=cached[1]
    old={item['name']:item for item in before}
    changed=[item for item in tables if table_digest(item)!=table_digest(old.get(item['name']))]
    if not changed: return None
    required={'_workflow_state','_write_lock'} | {'workflow_'+key+'_'+item['name'] for item in changed}
    verified=set(backend.settings.get('atomic_verified_tables',[]))
    if not required.issubset(verified):
        raise RuntimeError('The single-request save path has not been verified for these tables. Run tools/check_dr13_atomic_saves.py before activation.')
    version=uuid.uuid4().hex
    state_table=backend.table('_workflow_state')
    lock_table=backend.table('_write_lock')
    condition='resource='+literal(key)
    expected_condition='version='+literal(expected)
    if expected is None:
        guard='(SELECT COUNT(*) FROM '+state_table+' WHERE '+condition+') <> 0'
    else:
        guard='(SELECT COUNT(*) FROM '+state_table+' WHERE '+condition+' AND '+expected_condition+') <> 1'
    owned=getattr(backend._thread,'depth',0)>0
    owner=getattr(backend._thread,'owner',None) if owned else None
    if owned and not owner:
        raise RuntimeError('Writer identity unavailable; refresh before saving')
    lock_guard='(SELECT COUNT(*) FROM '+lock_table+' WHERE lock_id=1 AND '+(
        'owner='+literal(owner) if owned else 'owner IS NULL')+') <> 1'
    resource_statements=["IF "+guard+" THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'History changed; refresh before saving'; END IF"]
    parameters=[]
    def row_source(item,rows,columns,label):
        name='_dr13_rows_'+key+'_'+str(len(parameters))+'_'+label
        values=[[normal(value) for value in row] for row in rows]
        parameters.append({'name':name,'type':'STRING','value':json.dumps(values,separators=(',',':'))})
        projection=','.join('payload_row['+str(i)+'] AS '+ident(column) for i,column in enumerate(columns))
        return 'SELECT '+projection+' FROM (SELECT explode(from_json(:'+name+               ", 'ARRAY<ARRAY<STRING>>', map('mode','FAILFAST'))) AS payload_row) AS input_rows"
    for item in changed:
        target=backend.table('workflow_'+key+'_'+item['name'])
        # SQLite's schema is the existing source of truth for primary keys.
        with sqlite3.connect(':memory:') as schema:
            schema.execute(item['ddl'])
            info=schema.execute('PRAGMA table_info('+ident(item['name'])+')').fetchall()
        keys=[column[1] for column in sorted(info,key=lambda column:column[5]) if column[5]]
        previous=old.get(item['name'])
        if previous and previous['columns']!=item['columns']:
            raise RuntimeError('History schema changed; update table setup before saving')
        if not keys:
            # Old schemas without a primary key retain full replacement semantics.
            resource_statements.append('DELETE FROM '+target)
            if item['rows']:
                resource_statements.append('INSERT INTO '+target+' ('+','.join(map(ident,item['columns']))+') '+
                                           row_source(item,item['rows'],item['columns'],'replace'))
            continue
        positions=[item['columns'].index(column) for column in keys]
        def keyed(rows):
            result={}
            for row in rows:
                values=tuple(normal(value) for value in row)
                identity=tuple(values[index] for index in positions)
                if None in identity or identity in result:
                    raise RuntimeError('History keys are missing or duplicated; no write attempted')
                result[identity]=values
            return result
        before_rows=keyed(previous['rows'] if previous else [])
        after_rows=keyed(item['rows'])
        upserts=[row for identity,row in after_rows.items() if before_rows.get(identity)!=row]
        removed=[list(identity) for identity in before_rows if identity not in after_rows]
        condition=' AND '.join('t.'+ident(column)+'=s.'+ident(column) for column in keys)
        if upserts:
            resource_statements.append('MERGE INTO '+target+' t USING ('+
                row_source(item,upserts,item['columns'],'upsert')+') s ON '+condition+
                ' WHEN MATCHED THEN UPDATE SET * WHEN NOT MATCHED THEN INSERT *')
        if removed:
            resource_statements.append('MERGE INTO '+target+' t USING ('+
                row_source(item,removed,keys,'delete')+') s ON '+condition+' WHEN MATCHED THEN DELETE')
    definitions=[{field:item[field] for field in ('name','ddl','columns')} for item in tables]
    columns=['resource','version','metadata','checksum']
    values=[key,version,json.dumps(definitions),digest(tables)]
    resource_statements.append('MERGE INTO '+state_table+' t USING (SELECT '+
                      ','.join(literal(v)+' AS '+ident(c) for c,v in zip(columns,values))+
                      ') s ON t.resource=s.resource WHEN MATCHED THEN UPDATE SET * WHEN NOT MATCHED THEN INSERT *')
    return {'key':key,'version':version,'tables':copy.deepcopy(tables),
            'values':values,'columns':columns,'statements':resource_statements,
            'lock_guard':lock_guard,'owned':owned,'parameters':parameters}


def _execute_plans(backend,plans):
    if not plans: return
    lock_table=backend.table('_write_lock')
    owned=plans[0]['owned']
    statements=["IF "+plans[0]['lock_guard']+" THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Workflow writer is busy'; END IF"]
    if not owned:
        statements.append('UPDATE '+lock_table+' SET owner='+literal(uuid.uuid4().hex)+' WHERE lock_id=1')
    for plan in plans:
        statements.extend(plan['statements'])
    if not owned:
        statements.append('UPDATE '+lock_table+' SET owner=NULL WHERE lock_id=1')
    sql='BEGIN ATOMIC\n'+';\n'.join(statements)+';\nEND;'
    parameters=[parameter for plan in plans for parameter in plan['parameters']]
    # SQL scripting expands bound literals too; enforce a conservative combined
    # character budget before submission, not just the template length.
    expanded_characters=len(sql)+sum(2*len(parameter['value']) for parameter in parameters)
    if expanded_characters>900_000:
        raise RuntimeError('Bulk history changes exceed the atomic script size budget; no write was attempted')
    if len(sql.encode())+len(json.dumps(parameters).encode())>12_000_000:
        raise RuntimeError('History request payload is too large; no write was attempted')
    manifest_sql='SELECT resource,version,metadata,checksum FROM '+backend.table('_workflow_state')
    hit=backend.read_cache.get(manifest_sql)
    manifest=hit[1].copy(deep=True) if hit else None
    backend.query(sql,parameters=parameters)
    # Publish cached results only after the complete transaction succeeds.
    for plan in plans:
        if manifest is not None:
            manifest=pd.concat([manifest.loc[manifest['resource']!=plan['key']],
                                pd.DataFrame([plan['values']],columns=plan['columns'])],ignore_index=True)
        backend._database_cache[plan['key']]=(plan['version'],copy.deepcopy(plan['tables']))
    if manifest is not None:
        entry=(time.monotonic(),manifest)
        backend._read_cache[manifest_sql]=entry
        backend.read_cache[manifest_sql]=entry


def commit_history(backend,key,tables,expected):
    batch=getattr(backend._thread,'atomic_batch',None)
    if batch is not None:
        if key in batch:
            raise RuntimeError('Multiple explicit commits for one resource cannot be deferred')
        if key=='decisions':
            raise RuntimeError('Approval intent must be committed before external FMS updates')
    plan=_plan_history(backend,key,tables,expected)
    if plan is None: return expected
    if batch is not None: batch[key]=plan
    else: _execute_plans(backend,[plan])
    return plan['version']


@contextmanager
def history_batch(backend):
    if getattr(backend._thread,'direct_action',None) is not None:
        yield
        return
    if not atomic_enabled(backend):
        with backend.lock(): yield
        return
    if getattr(backend._thread,'atomic_batch',None) is not None:
        yield
        return
    backend._thread.atomic_batch={}
    try:
        yield
        _execute_plans(backend,list(backend._thread.atomic_batch.values()))
    finally:
        backend._thread.atomic_batch=None


class AtomicHistoryConnection(HistoryConnection):
    def execute(self,sql,parameters=()):
        # Approval intent spans external FMS operations. Retain its outer lease
        # and fresh validation; ordinary history saves use atomic conflict checks.
        if self.key=='decisions':
            return super().execute(sql,parameters)
        return self.connection.execute(sql,parameters)

    def commit(self):
        self.connection.commit()
        tables=sqlite_state(self.connection)
        if digest(tables)!=self.original:
            self.version=commit_history(self.backend,self.key,tables,self.version)
            self.original=digest(tables)
