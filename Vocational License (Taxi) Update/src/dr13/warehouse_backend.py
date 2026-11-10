"""Databricks storage with shared TableStore and versioned transactional histories.

SQLite is used in memory to preserve the existing transaction semantics. Every
committed history is stored as relational Delta rows; a manifest pointer switches
all its tables together. Local SQLite/Parquet files are not used in remote mode.
A namespace-wide lock serialises writes across app instances. Failed staging
writes remain invisible until the manifest changes. No lock is stolen on timeout.
"""
from contextlib import contextmanager
from datetime import date, datetime
import hashlib
import copy
import base64
import json
import math
from pathlib import Path
import re
import sqlite3
import threading
import time
import uuid

import pandas as pd
from cdg_common.storage import TableStore
from .performance import trace_query


def ident(value):
    return '`'+str(value).replace('`','``')+'`'


def literal(value):
    if value is None or (not isinstance(value,(str,bytes)) and pd.isna(value)): return 'NULL'
    encoded=base64.b64encode(str(value).encode("utf-8")).decode("ascii")
    return "CAST(unbase64('"+encoded+"') AS STRING)"


def normal(value):
    if value is None or pd.isna(value): return None
    return str(value)


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str,separators=(',',':')).encode()).hexdigest()


def sqlite_state(connection):
    tables=[]
    for name,ddl in connection.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        columns=[row[1] for row in connection.execute('PRAGMA table_info('+ident(name)+')')]
        rows=[list(row) for row in connection.execute('SELECT '+','.join(map(ident,columns))+' FROM '+ident(name))]
        rows.sort(key=lambda row:json.dumps(row,default=str,sort_keys=True))
        tables.append({'name':name,'ddl':ddl,'columns':columns,'rows':rows})
    return tables


class WarehouseBackend:
    def __init__(self,settings,client=None):
        self.settings=settings
        self.catalog=settings['catalog']; self.schema=settings['schema']
        if not re.fullmatch(r'dr13_[a-z0-9_]+',self.schema):
            raise ValueError('Databricks schema must be a dedicated dr13_ namespace')
        self.namespace=ident(self.catalog)+'.'+ident(self.schema)
        self._client=client
        self._mutex=threading.RLock(); self._thread=threading.local()
        self._read_cache={}
        self._database_cache={}
        self.cache_seconds=300
        self._cache_epoch=0

    @property
    def client(self):
        if self._client is None:
            from databricks.sdk import WorkspaceClient
            from databricks.sdk.core import Config
            # SDK credentials remain in the normal Databricks provider/keychain.
            self._client=WorkspaceClient(config=Config(profile=self.settings['profile'],host=self.settings['workspace'],auth_type='databricks-cli',databricks_cli_path=self.settings.get('cli_path')))
        return self._client

    @property
    def read_cache(self):
        # A writer reads a new protected snapshot, never the UI's browsing cache.
        if getattr(self._thread,'depth',0):
            return self._thread.write_reads
        return self._read_cache

    def clear_read_cache(self):
        """Explicit refresh; writes also invalidate reads and conflict checks bypass cache."""
        with self._mutex:
            self._read_cache.clear()
            self._database_cache.clear()
            self._cache_epoch+=1

    def _invalidate_write(self, sql):
        # A history save must not evict unrelated FMS data. Lock bookkeeping is
        # deliberately excluded: every actual protected read still uses fresh=True.
        if self.table('_write_lock') in sql and sql.lstrip().upper().startswith(('UPDATE','SELECT')):
            return
        with self._mutex:
            self._cache_epoch+=1
            targets = re.findall(r'`[^`]*(?:``[^`]*)*`\.`[^`]*(?:``[^`]*)*`\.`[^`]*(?:``[^`]*)*`', sql)
            caches=[self._read_cache]
            if getattr(self._thread,'depth',0): caches.append(self._thread.write_reads)
            for cache in caches:
                for cached in list(cache):
                    if any(target in cached for target in targets) or (sql.lstrip().upper().startswith(('CREATE','DROP','ALTER')) and cached.startswith('SHOW')):
                        cache.pop(cached,None)

    @trace_query
    def query(self,sql,*,fresh=False,parameters=None):
        read=sql.lstrip().upper().startswith(('SELECT','SHOW')) and '_write_lock' not in sql
        hit=self.read_cache.get(sql)
        if read and not parameters and not fresh and hit and time.monotonic()-hit[0]<self.cache_seconds:
            return hit[1].copy(deep=True)
        if not read:
            self._invalidate_write(sql)
        epoch=self._cache_epoch
        api=self.client.api_client
        body={'warehouse_id':self.settings['warehouse_id'],'statement':sql,'wait_timeout':'10s'}
        if parameters:
            body['parameters']=parameters
        response=api.do('POST','/api/2.0/sql/statements',body=body)
        deadline=time.monotonic()+180
        while response.get('status',{}).get('state') in {'PENDING','RUNNING'}:
            if time.monotonic()>deadline:
                raise RuntimeError('Databricks statement is still running; storage has not been switched')
            time.sleep(1)
            response=api.do('GET','/api/2.0/sql/statements/'+response['statement_id'])
        if response.get('status',{}).get('state')!='SUCCEEDED':
            raise RuntimeError(response.get('status',{}).get('error',{}).get('message','Databricks statement failed'))
        manifest=response.get('manifest') or {}
        if manifest.get('truncated'): raise RuntimeError('Databricks result was truncated; refusing a partial read')
        columns=[c['name'] for c in (manifest.get('schema') or {}).get('columns',[])]
        result=response.get('result') or {}
        rows=list(result.get('data_array') or [])
        while result.get('next_chunk_internal_link'):
            path=result['next_chunk_internal_link']
            if not path.startswith('/api/2.0/sql/statements/'):
                raise RuntimeError('Unexpected result chunk URL')
            result=api.do('GET',path)
            rows.extend(result.get('data_array') or [])
        frame=pd.DataFrame(rows,columns=columns)
        if not read:
            self._invalidate_write(sql)
        if read and not parameters and epoch==self._cache_epoch:
            if len(self.read_cache)>128: self.read_cache.clear()
            self.read_cache[sql]=(time.monotonic(),frame.copy(deep=True))
        return frame

    def table(self,name):
        return self.namespace+'.'+ident(name)

    def bootstrap(self):
        self.query('CREATE SCHEMA IF NOT EXISTS '+self.namespace)
        self.query('CREATE TABLE IF NOT EXISTS '+self.table('_state')+' (resource STRING, version STRING, metadata STRING, checksum STRING) USING DELTA')
        self.query('CREATE TABLE IF NOT EXISTS '+self.table('_write_lock')+' (lock_id INT, owner STRING) USING DELTA')
        existing=self.query('SELECT * FROM '+self.table('_write_lock'))
        if existing.empty:
            self.query('INSERT INTO '+self.table('_write_lock')+' VALUES (1,NULL)')
        elif len(existing)!=1:
            raise RuntimeError('Storage lock table is ambiguous; inspect the namespace')

    @contextmanager
    def lock(self):
        with self._mutex:
            depth=getattr(self._thread,'depth',0)
            if depth:
                self._thread.depth+=1
                try: yield
                finally: self._thread.depth-=1
                return
            owner=uuid.uuid4().hex
            self.query('UPDATE '+self.table('_write_lock')+' SET owner='+literal(owner)+' WHERE lock_id=1 AND owner IS NULL')
            rows=self.query('SELECT owner FROM '+self.table('_write_lock')+' WHERE lock_id=1')
            if len(rows)!=1 or rows.iloc[0]['owner']!=owner:
                raise RuntimeError('Databricks storage is busy, or an interrupted writer still holds the lock. No write was applied. Retry or inspect the lock.')
            self._thread.depth=1
            self._thread.owner=owner
            self._thread.write_reads={}
            self._thread.history_versions={}
            try: yield
            finally:
                self._thread.depth=0
                self._thread.owner=None
                self._thread.write_reads={}
                self.query('UPDATE '+self.table('_write_lock')+' SET owner=NULL WHERE lock_id=1 AND owner='+literal(owner))

    def state(self,key,*,fresh=False):
        manifest=self.query('SELECT resource,version,metadata,checksum FROM '+self.table('_state'),fresh=fresh)
        rows=manifest.loc[manifest['resource'].eq(key)] if not manifest.empty else manifest
        if len(rows)>1: raise RuntimeError('Duplicate storage manifest entries')
        return None if rows.empty else rows.iloc[0].to_dict()

    def _insert_rows(self,name,columns,rows,mode='INTO'):
        batch=[]; size=0
        def flush():
            if batch:
                self.query('INSERT '+mode+' '+self.table(name)+' ('+','.join(map(ident,columns))+') VALUES '+','.join(batch))
                batch.clear()
        for row in rows:
            values='('+','.join(literal(v) for v in row)+')'
            if batch and size+len(values)>180000:
                flush(); size=0
            batch.append(values);size+=len(values)
        flush()

    def load_database(self,key):
        state=self.state(key)
        if state is None: return None,[]
        cached=self._database_cache.get(key)
        if cached and cached[0]==state['version']:
            return state['version'],copy.deepcopy(cached[1])
        tables=json.loads(state['metadata'])
        for item in tables:
            physical='history_'+key+'_'+item['name']
            frame=self.query('SELECT '+','.join(map(ident,item['columns']))+' FROM '+self.table(physical)+' WHERE _generation='+literal(state['version']))
            # Data stored as strings; SQLite column affinity restores numeric types.
            item['rows']=frame.where(frame.notna(),None).values.tolist()
        self._database_cache[key]=(state['version'],copy.deepcopy(tables))
        return state['version'],tables

    def save_database(self,key,tables,expected):
        current=self.state(key,fresh=True)
        if (current['version'] if current else None)!=expected:
            raise RuntimeError('History changed in another session; retry the operation')
        version=uuid.uuid4().hex
        metadata=[]
        previous={item['name']:item for item in json.loads(current['metadata'])} if current else {}
        changed_schema=set()
        for item in tables:
            name='history_'+key+'_'+item['name']
            columns=item['columns']
            definition={k:item[k] for k in ('name','ddl','columns')}
            if previous.get(item['name'])!=definition:
                changed_schema.add(item['name'])
                self.query('CREATE TABLE IF NOT EXISTS '+self.table(name)+' ('+','.join(ident(c)+' STRING' for c in columns)+',_generation STRING) USING DELTA')
            self._insert_rows(name,columns+['_generation'],[list(row)+[version] for row in item['rows']])
            metadata.append({k:item[k] for k in ('name','ddl','columns')})
        checksum=digest(tables)
        row=[key,version,json.dumps(metadata),checksum]
        # The pointer changes only after every table's new generation is complete.
        self.query('MERGE INTO '+self.table('_state')+' AS t USING (SELECT '+','.join(literal(v)+' AS '+ident(c) for c,v in zip(['resource','version','metadata','checksum'],row))+') AS s ON t.resource=s.resource WHEN MATCHED THEN UPDATE SET * WHEN NOT MATCHED THEN INSERT *')
        self._database_cache[key]=(version,copy.deepcopy(tables))
        for item in metadata:
            if item['name'] not in changed_schema:
                continue
            # Stable current views are directly queryable by a future merged dashboard.
            physical='history_'+key+'_'+item['name']
            self.query('CREATE OR REPLACE VIEW '+self.table('current_'+key+'_'+item['name'])+' AS SELECT '+','.join('d.'+ident(c) for c in item['columns'])+' FROM '+self.table(physical)+' d JOIN '+self.table('_state')+" s ON s.resource="+literal(key)+' AND d._generation=s.version')
        return version


    def put_artifact(self,key,text,source_uri=None):
        uri=f"{self.catalog}.{self.schema}.review_evidence#{key}"
        self.query('CREATE TABLE IF NOT EXISTS '+self.table('review_evidence')+' (uri STRING,content STRING,source_uri STRING) USING DELTA')
        self.query('MERGE INTO '+self.table('review_evidence')+' t USING (SELECT '+literal(uri)+' AS uri,'+literal(text)+' AS content,'+literal(source_uri or uri)+' AS source_uri) s ON t.uri=s.uri WHEN NOT MATCHED THEN INSERT *')
        check=self.query('SELECT content FROM '+self.table('review_evidence')+' WHERE uri='+literal(uri))
        if len(check)!=1 or check.iloc[0]['content']!=text: raise RuntimeError('Evidence read-back failed')
        return uri

    def connect(self,key):
        return HistoryConnection(self,key)


class HistoryConnection:
    def __init__(self,backend,key):
        self.backend=backend;self.key=key;self.lease=None
        self.version,tables=backend.load_database(key)
        self.connection=sqlite3.connect(':memory:')
        for item in tables:
            self.connection.execute(item['ddl'])
            if item['rows']:
                self.connection.executemany('INSERT INTO '+ident(item['name'])+' ('+','.join(map(ident,item['columns']))+') VALUES ('+','.join('?' for _ in item['columns'])+')',item['rows'])
        self.connection.commit()
        self.original=digest(sqlite_state(self.connection))

    def __enter__(self): return self
    def __getattr__(self,name): return getattr(self.connection,name)

    def execute(self,sql,parameters=()):
        read=sql.lstrip().upper().startswith(('SELECT','PRAGMA','EXPLAIN'))
        existing=re.match(r'\s*CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+(\w+)',sql,re.I)
        if existing and self.connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(existing[1],)).fetchone():
            return self.connection.execute(sql,parameters)
        if not read and self.lease is None:
            self.lease=self.backend.lock();self.lease.__enter__()
            current=self.backend.state(self.key,fresh=True)
            if (current['version'] if current else None)!=self.version:
                self.lease.__exit__(None,None,None);self.lease=None
                raise RuntimeError('History changed during this operation; retry')
            if hasattr(self.backend,'remember_validation'):
                self.backend.remember_validation(self.key,self.version,current)
        return self.connection.execute(sql,parameters)

    def commit(self):
        self.connection.commit()
        tables=sqlite_state(self.connection)
        if digest(tables)!=self.original:
            if self.lease is None: raise RuntimeError('History write needs an exclusive storage lease')
            self.version=self.backend.save_database(self.key,tables,self.version)
            self.original=digest(tables)

    def rollback(self): self.connection.rollback()
    def __exit__(self,kind,error,traceback):
        try:
            if kind is None: self.commit()
            else: self.rollback()
        finally:
            self.connection.close()
            if self.lease is not None: self.lease.__exit__(kind,error,traceback)


class RemoteTableStore(TableStore):
    def __init__(self,backend): self.backend=backend
    def _name(self,name):
        return 'fms_'+name.replace('.','_')
    def exists(self,name):
        # SHOW ... LIKE accepts a grammar literal, not a general SQL expression.
        # List this dedicated schema and compare exact names, avoiding patterns.
        result=self.backend.query('SHOW TABLES IN '+self.backend.namespace)
        if result.empty:
            return False
        column=next((c for c in result.columns if c.casefold()=='tablename'),None)
        if column is None:
            raise RuntimeError('Unexpected SHOW TABLES result: no tableName column')
        return bool(result[column].eq(self._name(name)).any())
    def read(self,name,default=None):
        statement='SELECT * FROM '+self.backend.table(self._name(name))
        hit=self.backend.read_cache.get(statement)
        if hit and time.monotonic()-hit[0]<self.backend.cache_seconds:
            return hit[1].copy(deep=True)
        if not self.exists(name): return default
        return self.backend.query(statement)
    def read_many(self,names):
        selects=['SELECT * FROM '+self.backend.table(self._name(name)) for name in names]
        now=time.monotonic()
        cached=[self.backend.read_cache.get(sql) for sql in selects]
        if all(hit and now-hit[0]<self.backend.cache_seconds for hit in cached):
            return {name:hit[1].copy(deep=True) for name,hit in zip(names,cached)}
        # JSON preserves field names and null values while different tables have
        # different column counts. All three come from one warehouse request.
        statement=' UNION ALL '.join(
            "SELECT "+literal(name)+" AS source_table, to_json(struct(*), map('ignoreNullFields','false')) AS payload FROM "+self.backend.table(self._name(name))
            for name in names)
        epoch=self.backend._cache_epoch
        rows=self.backend.query(statement)
        frames={}
        for name,sql in zip(names,selects):
            values=rows.loc[rows['source_table'].eq(name),'payload']
            frame=pd.DataFrame([json.loads(value) for value in values])
            # Empty FMS tables need their column metadata; retain the regular read.
            if frame.empty:
                frame=self.backend.query(sql)
            if epoch==self.backend._cache_epoch:
                self.backend.read_cache[sql]=(time.monotonic(),frame.copy(deep=True))
            frames[name]=frame
        return frames

    def write(self,name,frame,mode='overwrite'):
        if mode not in {'overwrite','append'}: raise ValueError('Unsupported write mode')
        with self.backend.lock():
            table=self._name(name)
            self.backend.query('CREATE TABLE IF NOT EXISTS '+self.backend.table(table)+' ('+','.join(ident(c)+' STRING' for c in frame.columns)+') USING DELTA')
            if mode=='overwrite':
                # Stage full contents before the atomic single-table overwrite.
                temporary=table+'_stage_'+uuid.uuid4().hex
                self.backend.query('CREATE TABLE '+self.backend.table(temporary)+' LIKE '+self.backend.table(table))
                try:
                    self.backend._insert_rows(temporary,list(frame.columns),frame.astype(object).where(frame.notna(),None).values.tolist())
                    self.backend.query('INSERT OVERWRITE '+self.backend.table(table)+' SELECT * FROM '+self.backend.table(temporary))
                finally:
                    self.backend.query('DROP TABLE IF EXISTS '+self.backend.table(temporary))
            else:
                self.backend._insert_rows(table,list(frame.columns),frame.astype(object).where(frame.notna(),None).values.tolist())

