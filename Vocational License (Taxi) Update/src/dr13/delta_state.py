"""Databricks App storage: Delta tables through a SQL warehouse, kept out of every officer's wait.

The app keeps working on its local disk. SQLite cannot run on a Unity Catalog volume, and a warehouse round
trip takes 1-3 seconds, which made the earlier warehouse-backed storage too slow to use. A background thread
copies each changed table to an ordinary Delta table in <catalog>.<schema> through the app's SQL warehouse,
the same route DR-10's review app uses. After a restart, the app rebuilds its local files from those tables
before the first page reads anything.

What goes where in Delta:
  Parquet  tables/cdg_sim/fms_vl/drivers.parquet   -> cdg_sim__fms_vl__drivers
  SQLite   analytics/case_history.sqlite3, "cases" -> case_history__cases
  Other files (review evidence JSON)               -> app_files (path, encoding, content)
  _mirror_manifest: one row per table, with its Delta version, row count and how to rebuild it locally.

Each table is replaced in one statement, and the manifest is written last. A restore reads each table at the
version the manifest names (Delta time travel), so a mirror cut off halfway never mixes two states.

Only one app instance may write. Every instance records its own id in the manifest. If an instance finds
another instance's id there, it stops mirroring instead of overwriting newer data.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import date
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from cdg_common.storage import LocalTableStore
from .approvals import local_write_lock
from .runtime import audit_now_iso

MANIFEST = '_mirror_manifest'
FILES_TABLE = 'app_files'
MANIFEST_COLUMNS = ['kind', 'source', 'source_table', 'delta_table', 'delta_version', 'row_count',
                    'digest', 'meta', 'writer', 'mirrored_at']
MANIFEST_TYPES = ['STRING', 'STRING', 'STRING', 'STRING', 'BIGINT', 'BIGINT', 'STRING', 'STRING', 'STRING', 'STRING']
# Local-only folders: earlier cloud copies, and live portal results that hold real licence data.
SKIPPED_DIRS = ('cloud_backup', 'onemotoring_live')
# Lock files, SQLite side files, and the temporary files of a table write in progress (cdg_common's LocalTableStore).
SKIPPED_SUFFIXES = ('-journal', '-wal', '-shm', '.lock', '.tmp')
# The Statement Execution API accepts up to 16 MiB per statement; larger tables are written in parts.
MAX_STATEMENT_BYTES = 8_000_000
PARALLEL_STATEMENTS = 6


class Superseded(RuntimeError):
    """Another app instance has written the mirror since this one did."""


# ---- SQL text --------------------------------------------------------------------------------------------------

def ident(name: str) -> str:
    return '`' + str(name).replace('`', '``') + '`'


def literal(value) -> str:
    """Every value travels as a string literal; the SELECT casts it to the column's Delta type."""
    if value is None:
        return 'NULL'
    return "'" + str(value).replace('\\', '\\\\').replace("'", "\\'") + "'"


def delta_name(*parts: str) -> str:
    return '__'.join(re.sub(r'[^a-z0-9_]', '_', part.lower()) for part in parts)


def delta_columns(columns: list[str]) -> list[str]:
    """Delta refuses spaces and ,;{}()= in column names, and treats names that differ only in case as the same."""
    seen, out = set(), []
    for column in columns:
        base = re.sub(r'[ ,;{}()\n\t=]', '_', str(column)) or 'column'
        name, n = base, 1
        while name.lower() in seen:
            n += 1
            name = f'{base}_{n}'
        seen.add(name.lower())
        out.append(name)
    return out


def _select(columns: list[str], types: list[str], rows: list[list]) -> str:
    if not rows:
        return 'SELECT ' + ', '.join(f'CAST(NULL AS {t}) AS {ident(c)}' for c, t in zip(columns, types)) + ' LIMIT 0'
    aliases = [f'c{i}' for i in range(len(columns))]
    values = ',\n'.join('(' + ', '.join(literal(v) for v in row) + ')' for row in rows)
    casts = ', '.join(f'CAST({ident(a)} AS {t}) AS {ident(c)}' for a, c, t in zip(aliases, columns, types))
    return f'SELECT {casts} FROM VALUES {values} AS v({", ".join(map(ident, aliases))})'


def _chunks(rows: list[list], limit: int) -> list[list[list]]:
    chunks, current, size = [], [], 0
    for row in rows:
        width = sum(len(literal(v)) + 2 for v in row) + 4
        if current and size + width > limit:
            chunks.append(current)
            current, size = [], 0
        current.append(row)
        size += width
    return chunks + [current] if current else chunks or [[]]


def replace_statements(table: str, staging: str, columns: list[str], types: list[str], rows: list[list],
                       limit: int = MAX_STATEMENT_BYTES) -> list[str]:
    """SQL that replaces `table` with exactly these rows. One statement when it fits, so readers never see a
    half-written table; otherwise the rows go to a staging table first and the swap is still one statement."""
    chunks = _chunks(rows, limit)
    if len(chunks) == 1:
        return [f'CREATE OR REPLACE TABLE {table} AS {_select(columns, types, chunks[0])}']
    return ([f'CREATE OR REPLACE TABLE {staging} AS {_select(columns, types, chunks[0])}']
            + [f'INSERT INTO {staging} {_select(columns, types, chunk)}' for chunk in chunks[1:]]
            + [f'CREATE OR REPLACE TABLE {table} AS SELECT * FROM {staging}', f'DROP TABLE IF EXISTS {staging}'])


# ---- the warehouse ---------------------------------------------------------------------------------------------

def _missing(error: Exception) -> bool:
    return any(code in str(error) for code in ('TABLE_OR_VIEW_NOT_FOUND', 'SCHEMA_NOT_FOUND', 'cannot be found'))


class Warehouse:
    """Delta tables in <catalog>.<schema>, through a SQL warehouse (Statement Execution API).

    Inside a Databricks App the client is the app's own service principal. It needs CAN USE on the warehouse
    and USE CATALOG, USE SCHEMA, CREATE TABLE, SELECT and MODIFY on the schema, which must already exist."""

    def __init__(self, warehouse_id: str, catalog: str, schema: str, client=None):
        self.warehouse_id, self.catalog, self.schema = warehouse_id, catalog, schema
        self._client = client

    @classmethod
    def from_environment(cls, config) -> 'Warehouse | None':
        warehouse_id = os.environ.get('DATABRICKS_WAREHOUSE_ID')
        if not warehouse_id:
            return None
        catalog = os.environ.get('DR13_CATALOG') or os.environ.get('CDG_CATALOG') or config.get('databricks.catalog', 'workspace')
        schema = os.environ.get('DR13_SCHEMA') or config.get('databricks.schema', 'dr13')
        return cls(warehouse_id, catalog, schema)

    @property
    def namespace(self) -> str:
        return f'{self.catalog}.{self.schema}'

    @property
    def client(self):
        if self._client is None:
            from databricks.sdk import WorkspaceClient
            self._client = WorkspaceClient()
        return self._client

    def table(self, name: str) -> str:
        return f'{ident(self.catalog)}.{ident(self.schema)}.{ident(name)}'

    def run(self, sql: str) -> tuple[list[str], list[list]]:
        from databricks.sdk.service.sql import Disposition, Format, StatementState
        api = self.client.statement_execution
        res = api.execute_statement(statement=sql, warehouse_id=self.warehouse_id, wait_timeout='50s',
                                    disposition=Disposition.INLINE, format=Format.JSON_ARRAY)
        while res.status.state in (StatementState.PENDING, StatementState.RUNNING):
            time.sleep(0.5)
            res = api.get_statement(res.statement_id)
        if res.status.state != StatementState.SUCCEEDED:
            message = res.status.error.message if res.status.error else res.status.state
            raise RuntimeError(f'{message}  [{sql[:120]}]')
        manifest = res.manifest
        if manifest is not None and manifest.truncated:
            raise RuntimeError('Databricks result was truncated; refusing a partial read')
        columns = [c.name for c in manifest.schema.columns] if manifest and manifest.schema and manifest.schema.columns else []
        rows = list(res.result.data_array or []) if res.result else []
        chunk = res.result.next_chunk_index if res.result else None
        while chunk is not None:
            part = api.get_statement_result_chunk_n(res.statement_id, chunk)
            rows.extend(part.data_array or [])
            chunk = part.next_chunk_index
        return columns, rows

    def replace(self, name: str, columns: list[str], types: list[str], rows: list[list]) -> int:
        """Replace a whole table and return its new Delta version."""
        for statement in replace_statements(self.table(name), self.table(name + '__staging'), columns, types, rows):
            self.run(statement)
        names, history = self.run(f'DESCRIBE HISTORY {self.table(name)} LIMIT 1')
        return int(history[0][names.index('version')])

    def read(self, name: str, columns: list[str], version: int | None = None) -> tuple[list[list], bool]:
        """Rows of a table, at `version` when given. Returns (rows, at_version). Falls back to the latest
        version only when the named one is gone (VACUUM removes versions older than the retention period)."""
        select = 'SELECT ' + ', '.join(map(ident, columns)) + ' FROM ' + self.table(name)
        if version is not None:
            try:
                return self.run(f'{select} VERSION AS OF {int(version)}')[1], True
            except RuntimeError:
                pass
        return self.run(select)[1], version is None

    def read_manifest(self) -> list[dict] | None:
        try:
            columns, rows = self.run(f'SELECT * FROM {self.table(MANIFEST)}')
        except RuntimeError as error:
            if _missing(error):
                return None
            raise
        return [dict(zip(columns, row)) for row in rows]

    def writers(self) -> set[str]:
        try:
            return {row[0] for row in self.run(f'SELECT DISTINCT writer FROM {self.table(MANIFEST)}')[1] if row[0]}
        except RuntimeError as error:
            if _missing(error):
                return set()
            raise


# ---- local files -> text rows ----------------------------------------------------------------------------------

@dataclass
class Item:
    kind: str            # parquet | sqlite | sqlite_db | files
    source: str          # path under the data root, with / separators
    source_table: str    # the SQLite table; '' otherwise
    delta_table: str     # '' for sqlite_db, which only carries the database's schema
    columns: list[str]   # the local column names
    types: list[str]     # Delta SQL types
    rows: list[list]     # text values, or None
    meta: dict

    @property
    def key(self) -> tuple[str, str, str]:
        return self.kind, self.source, self.source_table

    @property
    def digest(self) -> str:
        payload = [self.kind, self.source, self.source_table, self.columns, self.types, self.rows, self.meta]
        return hashlib.sha256(json.dumps(payload, separators=(',', ':')).encode()).hexdigest()

    def manifest_meta(self) -> str:
        return json.dumps(dict(self.meta, columns=self.columns), separators=(',', ':'))


def _arrow_delta_type(t: pa.DataType) -> str:
    if pa.types.is_boolean(t):
        return 'BOOLEAN'
    if pa.types.is_integer(t):
        return 'BIGINT'
    if pa.types.is_floating(t):
        return 'DOUBLE'
    if pa.types.is_timestamp(t) and t.tz is None:
        return 'TIMESTAMP_NTZ'
    if pa.types.is_date(t):
        return 'DATE'
    return 'STRING'


def _arrow_text(value, t: pa.DataType):
    if value is None:
        return None
    if pa.types.is_floating(t):
        return None if value != value else repr(float(value))       # NaN is how pandas stores a missing number
    if pa.types.is_boolean(t):
        return 'true' if value else 'false'
    if pa.types.is_integer(t):
        return str(int(value))
    if pa.types.is_timestamp(t):
        return value.isoformat(sep=' ')
    if pa.types.is_date(t):
        return value.isoformat()
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        return value
    return json.dumps(value, default=str)


def _arrow_value(text, t: pa.DataType):
    if text is None or pa.types.is_null(t):
        return None
    if pa.types.is_floating(t):
        return float(text)
    if pa.types.is_integer(t):
        return int(text)
    if pa.types.is_boolean(t):
        return str(text).lower() == 'true'
    if pa.types.is_timestamp(t):
        return pd.Timestamp(text)
    if pa.types.is_date(t):
        return date.fromisoformat(str(text)[:10])
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        return text
    return json.loads(text)


def _parquet_item(path: Path, source: str) -> Item:
    table = pq.read_table(path)
    schema = table.schema
    columns = [[_arrow_text(v, f.type) for v in table.column(i).to_pylist()] for i, f in enumerate(schema)]
    rows = [list(row) for row in zip(*columns)]
    parts = source.split('/')[1:]                                    # drop the leading tables/
    return Item('parquet', source, '', delta_name(*parts[:-1], Path(parts[-1]).stem), list(schema.names),
                [_arrow_delta_type(f.type) for f in schema], rows,
                {'schema': base64.b64encode(schema.serialize().to_pybytes()).decode()})


def _sqlite_type(declared: str, values: list) -> str:
    kind = (declared or '').upper()
    present = [v for v in values if v is not None]
    if any(isinstance(v, bytes) for v in present):
        raise ValueError('Binary SQLite values are not mirrored')
    if 'INT' in kind and all(isinstance(v, int) for v in present):
        return 'BIGINT'
    if any(k in kind for k in ('REAL', 'FLOA', 'DOUB')) and all(isinstance(v, (int, float)) for v in present):
        return 'DOUBLE'
    return 'STRING'


def _sqlite_items(copy: Path, source: str) -> list[Item]:
    stem = Path(source).stem
    with closing(sqlite3.connect(copy)) as db:
        objects = [list(row) for row in db.execute(
            "SELECT type, sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY rowid")]
        names = [row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name")]
        has_sequence = db.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone()
        sequence = [list(row) for row in db.execute('SELECT name, seq FROM sqlite_sequence ORDER BY name')] if has_sequence else []
        items = [Item('sqlite_db', source, '', '', [], [], [], {'objects': objects, 'sequence': sequence})]
        for name in names:
            info = list(db.execute(f'PRAGMA table_info({ident(name)})'))
            try:
                rows = [list(row) for row in db.execute(f'SELECT * FROM {ident(name)} ORDER BY rowid')]
            except sqlite3.OperationalError:                         # a WITHOUT ROWID table
                rows = [list(row) for row in db.execute(f'SELECT * FROM {ident(name)}')]
            types = [_sqlite_type(column[2], [row[i] for row in rows]) for i, column in enumerate(info)]
            text = [[None if v is None else repr(v) if isinstance(v, float) else str(v) for v in row] for row in rows]
            items.append(Item('sqlite', source, name, delta_name(stem, name), [column[1] for column in info], types, text, {}))
    return items


def _data_files(root: Path):
    for path in sorted(root.rglob('*')):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if relative.parts[0] in SKIPPED_DIRS or path.name.endswith(SKIPPED_SUFFIXES):
            continue
        if path.suffix == '.parquet' and path.name.startswith('tmp'):   # an atomic_write in progress
            continue
        yield path, relative.as_posix()


def signature(root: Path) -> tuple:
    """Cheap change check: names, sizes and modification times."""
    return tuple((source, path.stat().st_size, path.stat().st_mtime_ns) for path, source in _data_files(root))


def collect(root: Path) -> list[Item]:
    """A consistent view of the data root: FMS writers are paused, and SQLite files are read through their
    backup API, so a save in progress is either wholly in or wholly out."""
    root = Path(root)
    items, files = [], []
    with local_write_lock(LocalTableStore(root)), tempfile.TemporaryDirectory() as scratch:
        for path, source in _data_files(root):
            if path.suffix == '.parquet' and source.startswith('tables/'):
                items.append(_parquet_item(path, source))
            elif path.suffix == '.sqlite3':
                copy = Path(scratch) / 'copy.sqlite3'
                with closing(sqlite3.connect(path, timeout=30)) as live, closing(sqlite3.connect(copy)) as target:
                    live.backup(target)
                items.extend(_sqlite_items(copy, source))
                copy.unlink()
            else:
                data = path.read_bytes()
                try:
                    files.append([source, 'utf-8', data.decode('utf-8')])
                except UnicodeDecodeError:
                    files.append([source, 'base64', base64.b64encode(data).decode()])
    items.append(Item('files', '', '', FILES_TABLE, ['path', 'encoding', 'content'], ['STRING'] * 3, files, {}))
    names = [item.delta_table for item in items if item.delta_table]
    if len(names) != len(set(names)):
        raise ValueError('Two local tables map to the same Delta table name')
    return items


# ---- text rows -> local files ----------------------------------------------------------------------------------

def _write_parquet(path: Path, meta: dict, rows: list[list]):
    schema = pa.ipc.read_schema(pa.py_buffer(base64.b64decode(meta['schema'])))
    arrays = [pa.array([_arrow_value(row[i], f.type) for row in rows], type=f.type) for i, f in enumerate(schema)]
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_arrays(arrays, schema=schema), path)


def _write_sqlite(path: Path, meta: dict, tables: list[tuple[str, list[str], list[list]]]):
    """Tables first, then their rows, then indexes, triggers and views, so no trigger fires on restored rows.
    SQLite's column affinity turns the text values back into integers and reals."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        for kind, sql in meta['objects']:
            if kind == 'table':
                db.execute(sql)
        for name, columns, rows in tables:
            db.executemany(f'INSERT INTO {ident(name)} ({", ".join(map(ident, columns))}) VALUES ({", ".join("?" * len(columns))})', rows)
        for kind, sql in meta['objects']:
            if kind != 'table':
                db.execute(sql)
        if meta['sequence']:
            db.execute('DELETE FROM sqlite_sequence')
            db.executemany('INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)', meta['sequence'])
        db.commit()


# ---- the app's storage -----------------------------------------------------------------------------------------

class DeltaState:
    """Restore once at startup, then mirror changes every few seconds."""

    def __init__(self, root, warehouse: Warehouse, interval: float = 5.0):
        self.root = Path(root)
        self.warehouse = warehouse
        self.interval = interval
        self.writer = uuid.uuid4().hex
        self.outcome = None
        self.last_backup = None
        self.last_error = None
        self.superseded = False
        self.warnings: list[str] = []
        self._signature = None
        self._mirrored: dict[tuple, dict] = {}        # manifest rows as last written, by Item.key
        self._stop = threading.Event()
        self._thread = None

    def restore_or_seed(self, seed) -> str:
        """'existing' when local data is present, 'restored' from Delta, else 'seeded' via seed(root)."""
        manifest = self.warehouse.read_manifest()
        if (self.root / 'tables').exists():
            self._remember(manifest or [])
            if manifest:
                self._claim()
            return 'existing'
        if not manifest:
            seed(self.root)
            return 'seeded'
        self._restore(manifest)
        self._remember(manifest)
        self._signature = signature(self.root)
        self._claim()
        return 'restored'

    def _remember(self, manifest: list[dict]):
        self._mirrored = {(row['kind'], row['source'], row['source_table']): row for row in manifest}

    def _claim(self):
        """Put this instance's id on the manifest, so an older instance still running stops writing."""
        rows = [dict(row, writer=self.writer) for row in self._mirrored.values()]
        self._write_manifest(rows)

    def _write_manifest(self, rows: list[dict]):
        self.warehouse.replace(MANIFEST, MANIFEST_COLUMNS, MANIFEST_TYPES,
                               [[None if row.get(c) is None else str(row[c]) for c in MANIFEST_COLUMNS] for row in rows])
        self._mirrored = {(row['kind'], row['source'], row['source_table']): row for row in rows}

    def _restore(self, manifest: list[dict]):
        self.root.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix='.dr13-restore-', dir=self.root.parent))
        try:
            tables = [row for row in manifest if row['delta_table']]

            def fetch(row):
                columns = delta_columns(json.loads(row['meta'])['columns'])
                version = None if row['delta_version'] is None else int(row['delta_version'])
                return self.warehouse.read(row['delta_table'], columns, version)

            with ThreadPoolExecutor(PARALLEL_STATEMENTS) as pool:
                results = list(pool.map(fetch, tables))
            by_db: dict[str, list] = {}
            for row, (data, at_version) in zip(tables, results):
                meta = json.loads(row['meta'])
                if not at_version:
                    self.warnings.append(f'{row["delta_table"]}: version {row["delta_version"]} is gone; restored the latest version')
                elif len(data) != int(row['row_count']):
                    raise RuntimeError(f'{row["delta_table"]} has {len(data)} rows; the manifest expects {row["row_count"]}')
                if row['kind'] == 'parquet':
                    _write_parquet(staging.joinpath(*row['source'].split('/')), meta, data)
                elif row['kind'] == 'sqlite':
                    by_db.setdefault(row['source'], []).append((row['source_table'], meta['columns'], data))
                elif row['kind'] == 'files':
                    for source, encoding, content in data:
                        target = staging.joinpath(*source.split('/'))
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(content.encode('utf-8') if encoding == 'utf-8' else base64.b64decode(content))
            for row in manifest:
                if row['kind'] == 'sqlite_db':
                    _write_sqlite(staging.joinpath(*row['source'].split('/')), json.loads(row['meta']),
                                  by_db.get(row['source'], []))
            # Nothing touches the data root until every table has been read and rebuilt.
            self.root.mkdir(parents=True, exist_ok=True)
            for child in staging.iterdir():
                target = self.root / child.name
                if target.is_dir():
                    shutil.rmtree(target)
                elif target.exists():
                    target.unlink()
                os.replace(child, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def backup_if_changed(self) -> bool:
        if self.superseded:
            return False
        current = signature(self.root)
        if current == self._signature:
            return False
        items = collect(self.root)
        changed = [item for item in items if self._mirrored.get(item.key, {}).get('digest') != item.digest]
        if not changed and {item.key for item in items} == set(self._mirrored):
            self._signature = current
            return False
        others = self.warehouse.writers() - {self.writer}
        if others:
            self.superseded = True
            raise Superseded('Another app instance is now saving to Delta; this one has stopped mirroring. Reload the page.')

        def write(item):
            if not item.delta_table:
                return None
            return self.warehouse.replace(item.delta_table, delta_columns(item.columns), item.types, item.rows)

        with ThreadPoolExecutor(PARALLEL_STATEMENTS) as pool:
            versions = dict(zip([item.key for item in changed], pool.map(write, changed)))
        now = audit_now_iso()
        rows = []
        for item in items:
            if item.key in versions:
                rows.append({'kind': item.kind, 'source': item.source, 'source_table': item.source_table,
                             'delta_table': item.delta_table, 'delta_version': versions[item.key],
                             'row_count': len(item.rows), 'digest': item.digest, 'meta': item.manifest_meta(),
                             'writer': self.writer, 'mirrored_at': now})
            else:
                rows.append(dict(self._mirrored[item.key], writer=self.writer))
        self._write_manifest(rows)                     # the commit point: a restore only sees tables it names
        self._signature = current
        self.last_backup = now
        self.last_error = None
        return True

    def start(self) -> 'DeltaState':
        def loop():
            while not self._stop.wait(self.interval):
                try:
                    self.backup_if_changed()
                except Superseded as error:
                    self.last_error = str(error)
                    return
                except Exception as error:  # Retried on the next tick; shown in the app header.
                    self.last_error = f'{type(error).__name__}: {error}'
        self._thread = threading.Thread(target=loop, name='dr13-delta-mirror', daemon=True)
        self._thread.start()
        return self

    def stop(self, final_backup: bool = True):
        self._stop.set()
        if self._thread:
            self._thread.join()
        if final_backup:
            self.backup_if_changed()
