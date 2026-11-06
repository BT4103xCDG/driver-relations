"""DR-10 storage pattern: local mock FMS and ordinary Delta workflow tables.

The SQLite bridge retains the existing tested business functions, but only changed
history tables are overwritten. A durable pending intent makes interrupted
multi-table saves detectable and explicitly recoverable; reads never repair data.
Legacy generation tables remain untouched during transition.
"""
import copy
import json
from pathlib import Path
import uuid
import time

import pandas as pd
from cdg_common.storage import LocalTableStore
from .warehouse_backend import WarehouseBackend, RemoteTableStore, ident, literal, digest, normal

FMS_PREFIX = 'cdg_sim.fms_vl.'


def table_digest(item):
    if item is None: return None
    rows = [[normal(value) for value in row] for row in item['rows']]
    rows.sort(key=lambda row:json.dumps(row))
    return digest(dict(item,rows=rows))


class Dr10Backend(WarehouseBackend):
    def __init__(self, settings, client=None):
        super().__init__(settings, client)
        self.cache_seconds = 300
        self.known_tables=set()

    def clear_read_cache(self):
        super().clear_read_cache()
        self.known_tables.clear()

    def bootstrap_direct(self):
        self.query('CREATE TABLE IF NOT EXISTS '+self.table('_workflow_state')+
                   ' (resource STRING,version STRING,metadata STRING,checksum STRING) USING DELTA')

    def state(self, key, *, fresh=False):
        manifest = self.query('SELECT resource,version,metadata,checksum FROM '+self.table('_workflow_state'), fresh=fresh)
        rows = manifest.loc[manifest['resource'].eq(key)] if not manifest.empty else manifest
        if len(rows) > 1:
            raise RuntimeError('Duplicate workflow state entries')
        return None if rows.empty else rows.iloc[0].to_dict()

    def connect(self,key):
        from .direct_actions import enabled, ActionConnection, RESOURCES
        if enabled(self) and getattr(self._thread,'direct_action',None) is not None:
            if key not in RESOURCES:
                raise RuntimeError('This resource is not a routine direct action')
            return ActionConnection(self,key)
        from .atomic_history import atomic_enabled, AtomicHistoryConnection
        if atomic_enabled(self): return AtomicHistoryConnection(self,key)
        return super().connect(key)

    def remember_validation(self,key,version,current):
        if getattr(self._thread,'depth',0):
            self._thread.history_versions[(key,version)]=copy.deepcopy(current)

    def _set_state(self, key, version, metadata, checksum):
        manifest_sql='SELECT resource,version,metadata,checksum FROM '+self.table('_workflow_state')
        cached_manifest=self.read_cache.get(manifest_sql)
        manifest=cached_manifest[1].copy(deep=True) if cached_manifest else None
        columns = ['resource', 'version', 'metadata', 'checksum']
        values = [key, version, json.dumps(metadata), checksum]
        self.query('MERGE INTO '+self.table('_workflow_state')+' t USING (SELECT '+
                   ','.join(literal(value)+' AS '+ident(column) for column,value in zip(columns,values))+
                   ') s ON t.resource=s.resource WHEN MATCHED THEN UPDATE SET * WHEN NOT MATCHED THEN INSERT *')
        # We hold the namespace writer lease. The successful MERGE is already
        # the acknowledgement; update our exact manifest snapshot instead of
        # issuing another SELECT immediately after this save.
        if manifest is not None:
            remaining=manifest.loc[manifest['resource']!=key]
            updated=pd.concat([remaining,pd.DataFrame([values],columns=columns)],ignore_index=True)
            entry=(time.monotonic(),updated)
            self._read_cache[manifest_sql]=entry
            self.read_cache[manifest_sql]=entry

    def load_database(self, key):
        version,tables=self._load_checkpoint(key)
        from .direct_actions import enabled, materialize
        if enabled(self):
            tables=materialize(self,key,tables)
        return version,tables

    def _load_checkpoint(self, key):
        state = self.state(key)
        if state is None:
            return None, []
        if state['version'].startswith('pending:'):
            raise RuntimeError('An interrupted workflow save needs recovery. Stop the app and run tools/use_dr10_storage.py --recover. No partial history will be displayed.')
        cached = self._database_cache.get(key)
        if cached and cached[0] == state['version']:
            return state['version'], copy.deepcopy(cached[1])
        version,tables = self._read_snapshot(key,json.loads(state['metadata']))
        if version!=state['version'] or version.startswith('pending:'):
            raise RuntimeError('History changed while loading; refresh before continuing')
        self._database_cache[key] = (state['version'],copy.deepcopy(tables))
        return state['version'], tables

    def _read_snapshot(self,key,definitions):
        # Read the resource's tables AND its current version in one statement.
        # The version fence detects a pending/completed writer without a second
        # metadata round trip. All branches share one warehouse query snapshot.
        branches=["SELECT '_manifest' AS item, to_json(struct(version)) AS payload FROM "+
                  self.table('_workflow_state')+' WHERE resource='+literal(key)]
        for item in definitions:
            columns=','.join(map(ident,item['columns']))
            branches.append('SELECT '+literal(item['name'])+" AS item, to_json(struct("+columns+
                            "),map('ignoreNullFields','false')) AS payload FROM "+
                            self.table('workflow_'+key+'_'+item['name']))
        frame=self.query(' UNION ALL '.join(branches),fresh=True)
        versions=frame.loc[frame['item']=='_manifest','payload']
        if len(versions)!=1:
            raise RuntimeError('Workflow state missing or ambiguous while loading history')
        version=json.loads(versions.iloc[0])['version']
        tables=copy.deepcopy(definitions)
        for item in tables:
            records=[json.loads(value) for value in frame.loc[frame['item']==item['name'],'payload']]
            item['rows']=[[record.get(column) for column in item['columns']] for record in records]
        return version,tables

    def write_plain(self, name, frame, *, exists=False, mode='overwrite'):
        """DR-10's direct table write, without per-save staging tables or views."""
        if mode not in {'overwrite','append'}:
            raise ValueError('Unsupported write mode')
        if not exists:
            self.query('CREATE TABLE IF NOT EXISTS '+self.table(name)+' ('+
                       ','.join(ident(c)+' STRING' for c in frame.columns)+') USING DELTA')
        rows = frame.astype(object).where(frame.notna(),None).values.tolist()
        if not rows:
            if mode == 'overwrite': self.query('DELETE FROM '+self.table(name))
            return
        # One atomic statement per table. Never split an OVERWRITE into batches.
        values = ','.join('('+','.join(literal(v) for v in row)+')' for row in rows)
        statement = 'INSERT '+('OVERWRITE' if mode=='overwrite' else 'INTO')+' '+self.table(name)+\
                    ' ('+','.join(map(ident,frame.columns))+') VALUES '+values
        if len(statement.encode()) > 12_000_000:
            raise RuntimeError('Workflow write is too large for this PoC adapter; no partial table overwrite was attempted')
        self.query(statement)
        self.known_tables.add(name)

    def save_database(self, key, tables, expected):
        validated=getattr(self._thread,'history_versions',{}) if getattr(self._thread,'depth',0) else {}
        current=validated[(key,expected)] if (key,expected) in validated else self.state(key,fresh=True)
        if (current['version'] if current else None) != expected:
            raise RuntimeError('History changed in another session; retry the operation')
        # In direct-action mode the loaded history includes replayed actions.
        # Compare against the actual checkpoint so new replay markers get their
        # own table and every included action is checkpointed with the approval.
        _, before = self._load_checkpoint(key) if current else (None, [])
        old = {item['name']:item for item in before}
        changed = [item for item in tables if table_digest(item) != table_digest(old.get(item['name']))]
        if not changed:
            return expected
        # Persist exact intended contents before changing any domain table.
        version = uuid.uuid4().hex
        pending = {'tables':tables,'changed':[item['name'] for item in changed],
                   'existing':list(old),'version':version}
        self._set_state(key,'pending:'+version,pending,digest(tables))
        return self._finish(key,pending)

    def _finish(self, key, pending):
        for item in pending['tables']:
            if item['name'] in pending['changed']:
                self.write_plain('workflow_'+key+'_'+item['name'],
                                 pd.DataFrame(item['rows'],columns=item['columns']),
                                 exists=item['name'] in pending['existing'])
        definitions = [{k:item[k] for k in ('name','ddl','columns')} for item in pending['tables']]
        self._set_state(key,pending['version'],definitions,digest(pending['tables']))
        self._database_cache[key] = (pending['version'],copy.deepcopy(pending['tables']))
        return pending['version']

    def recover(self, key):
        with self.lock():
            current = self.state(key,fresh=True)
            if current and current['version'].startswith('pending:'):
                return self._finish(key,json.loads(current['metadata']))
        return None


class Dr10TableStore(RemoteTableStore):
    """Only the external FMS simulator is local; cases/results stay in Delta."""
    def __init__(self, backend, root):
        super().__init__(backend)
        self.local = LocalTableStore(Path(root))

    def exists(self, name):
        if name.startswith(FMS_PREFIX): return self.local.exists(name)
        physical=self._name(name)
        if physical in self.backend.known_tables: return True
        present=super().exists(name)
        if present: self.backend.known_tables.add(physical)
        return present

    def read(self, name, default=None):
        return self.local.read(name,default) if name.startswith(FMS_PREFIX) else super().read(name,default)

    def read_many(self, names):
        return {name:self.read(name) for name in names}

    def write(self, name, frame, mode='overwrite'):
        if name.startswith(FMS_PREFIX):
            from .approvals import atomic_write
            if mode == 'append':
                frame = pd.concat([self.local.read(name,pd.DataFrame(columns=frame.columns)),frame],ignore_index=True)
            elif mode != 'overwrite':
                raise ValueError('Unsupported write mode')
            with self.backend.lock():
                atomic_write(self.local,name,frame)
            return
        with self.backend.lock():
            self.backend.write_plain(self._name(name),frame,exists=self.exists(name),mode=mode)
