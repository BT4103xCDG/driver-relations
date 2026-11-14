"""The Delta mirror: local data -> Delta tables -> local data again, without a real warehouse."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

import pandas as pd
import pytest

ACTIVITY = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ACTIVITY.parent / 'Common'), str(ACTIVITY / 'src')]   # repo Common/ before any vendored copy

from dr13.delta_state import (MANIFEST, DeltaState, Superseded, collect, delta_columns, literal,  # noqa: E402
                              replace_statements)
from dr13.fms_input import seed_source  # noqa: E402
from dr13.fms_setup import initialise_local_fms  # noqa: E402


class FakeWarehouse:
    """Keeps every version of every table, and returns values as text the way the Statement Execution API does."""

    namespace = 'workspace.dr13'

    def __init__(self):
        self.tables: dict[str, list[tuple[list, list, list]]] = {}
        self.writes: list[str] = []
        self.fail_on: str | None = None

    def replace(self, name, columns, types, rows):
        if name == self.fail_on:
            raise RuntimeError('warehouse unavailable')
        self.writes.append(name)
        self.tables.setdefault(name, []).append((list(columns), list(types), [list(r) for r in rows]))
        return len(self.tables[name]) - 1

    def read(self, name, columns, version=None):
        versions = self.tables[name]
        stored_columns, types, rows = versions[-1 if version is None else version]
        order = [stored_columns.index(c) for c in columns]

        def as_returned(value, kind):
            if value is not None and kind == 'TIMESTAMP_NTZ':
                return value.replace(' ', 'T') + '.000'
            return value
        return [[as_returned(row[i], types[i]) for i in order] for row in rows], True

    def read_manifest(self):
        if MANIFEST not in self.tables:
            return None
        columns, _, rows = self.tables[MANIFEST][-1]
        return [dict(zip(columns, row)) for row in rows]

    def writers(self):
        return {row['writer'] for row in self.read_manifest() or []}


def seeded_root(root: Path) -> Path:
    initialise_local_fms(seed_source(ACTIVITY), root, run_date=pd.Timestamp('2026-10-25').date())
    analytics = root / 'analytics'
    analytics.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(analytics / 'case_history.sqlite3')) as db:
        db.execute('''CREATE TABLE observations (event_id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL,
                      payload TEXT NOT NULL, score REAL)''')
        db.execute('CREATE INDEX observation_case ON observations(case_id, event_id)')
        db.execute('CREATE TABLE cases (case_id TEXT PRIMARY KEY, "first seen" TEXT, lifecycle TEXT NOT NULL DEFAULT \'OPEN\')')
        db.executemany('INSERT INTO observations (case_id, payload, score) VALUES (?, ?, ?)',
                       [('C1', json.dumps({'a': "it's"}), 1.5), ('C1', 'line\nbreak \\ back', None), ('C2', 'x', 2.0)])
        db.execute("DELETE FROM observations WHERE payload='x'")       # the sequence now runs ahead of the rows
        db.execute("INSERT INTO cases VALUES ('C1', '2026-10-25', 'OPEN')")
        db.commit()
    (analytics / 'review_evidence').mkdir()
    (analytics / 'review_evidence' / 'op1.json').write_text(json.dumps({'driver': 'DRV_1', 'note': 'ok'}))
    return root


def dump(root: Path) -> dict:
    out = {}
    for path in sorted(root.rglob('*')):
        source = path.relative_to(root).as_posix()
        if path.suffix == '.parquet':
            out[source] = pd.read_parquet(path)
        elif path.suffix == '.sqlite3':
            with closing(sqlite3.connect(path)) as db:
                out[source] = list(db.iterdump())
        elif path.is_file() and not path.name.endswith('.lock'):
            out[source] = path.read_bytes()
    return out


def assert_same(a: dict, b: dict):
    assert a.keys() == b.keys()
    for key in a:
        if isinstance(a[key], pd.DataFrame):
            pd.testing.assert_frame_equal(a[key], b[key])
        else:
            assert a[key] == b[key], key


def never_seed(root):
    raise AssertionError('must restore, not seed')


def test_round_trip_restores_identical_data(tmp_path):
    source = seeded_root(tmp_path / 'a')
    warehouse = FakeWarehouse()
    first = DeltaState(source, warehouse)
    assert first.restore_or_seed(never_seed) == 'existing'
    assert first.backup_if_changed()

    restored = DeltaState(tmp_path / 'b', warehouse)
    assert restored.restore_or_seed(never_seed) == 'restored'
    assert_same(dump(source), dump(tmp_path / 'b'))
    with closing(sqlite3.connect(tmp_path / 'b' / 'analytics' / 'case_history.sqlite3')) as db:
        assert db.execute("SELECT typeof(event_id), typeof(score) FROM observations WHERE score IS NOT NULL").fetchall() == [('integer', 'real')]
        db.execute("INSERT INTO observations (case_id, payload) VALUES ('C3', 'y')")
        assert db.execute("SELECT max(event_id) FROM observations").fetchone() == (4,)   # 3 was used before the delete


def test_empty_delta_seeds(tmp_path):
    seeded = []
    state = DeltaState(tmp_path / 'new', FakeWarehouse())
    assert state.restore_or_seed(lambda root: seeded.append(root)) == 'seeded'
    assert seeded == [tmp_path / 'new']


def test_only_changed_tables_are_written(tmp_path):
    root = seeded_root(tmp_path / 'a')
    warehouse = FakeWarehouse()
    state = DeltaState(root, warehouse)
    state.restore_or_seed(never_seed)
    state.backup_if_changed()
    warehouse.writes.clear()
    assert not state.backup_if_changed()
    assert warehouse.writes == []

    with closing(sqlite3.connect(root / 'analytics' / 'case_history.sqlite3')) as db:
        db.execute("UPDATE cases SET lifecycle='CLOSED'")
        db.commit()
    assert state.backup_if_changed()
    assert warehouse.writes == ['case_history__cases', MANIFEST]


def test_a_cut_off_mirror_restores_the_last_complete_state(tmp_path):
    root = seeded_root(tmp_path / 'a')
    warehouse = FakeWarehouse()
    state = DeltaState(root, warehouse)
    state.restore_or_seed(never_seed)
    state.backup_if_changed()
    before = dump(root)

    with closing(sqlite3.connect(root / 'analytics' / 'case_history.sqlite3')) as db:
        db.execute("UPDATE cases SET lifecycle='CLOSED'")
        db.commit()
    warehouse.fail_on = MANIFEST                   # the table is written, the manifest is not
    with pytest.raises(RuntimeError):
        state.backup_if_changed()
    warehouse.fail_on = None

    DeltaState(tmp_path / 'b', warehouse).restore_or_seed(never_seed)
    assert_same(before, dump(tmp_path / 'b'))


def test_an_older_instance_stops_when_a_newer_one_takes_over(tmp_path):
    old_root = seeded_root(tmp_path / 'a')
    warehouse = FakeWarehouse()
    old = DeltaState(old_root, warehouse)
    old.restore_or_seed(never_seed)
    old.backup_if_changed()

    new = DeltaState(tmp_path / 'b', warehouse)
    new.restore_or_seed(never_seed)                # claims the manifest

    (old_root / 'analytics' / 'review_evidence' / 'op2.json').write_text('{}')
    with pytest.raises(Superseded):
        old.backup_if_changed()
    assert old.superseded and not old.backup_if_changed()


def test_collect_maps_local_tables_to_delta_names(tmp_path):
    names = {item.delta_table for item in collect(seeded_root(tmp_path / 'a'))}
    assert {'cdg_sim__fms_vl__drivers', 'case_history__observations', 'case_history__cases', 'app_files'} <= names


def test_sql_text():
    assert literal("it's \\ fine") == "'it\\'s \\\\ fine'"
    assert literal(None) == 'NULL'
    assert delta_columns(['first seen', 'A', 'a', 'x=y']) == ['first_seen', 'A', 'a_2', 'x_y']

    [one] = replace_statements('`t`', '`t__staging`', ['a', 'b'], ['STRING', 'BIGINT'], [['x', '1'], [None, '2']])
    assert one.startswith('CREATE OR REPLACE TABLE `t` AS SELECT CAST(`c0` AS STRING) AS `a`, CAST(`c1` AS BIGINT) AS `b`')
    assert "FROM VALUES ('x', '1'),\n(NULL, '2') AS v(`c0`, `c1`)" in one

    [empty] = replace_statements('`t`', '`s`', ['a'], ['DOUBLE'], [])
    assert empty == 'CREATE OR REPLACE TABLE `t` AS SELECT CAST(NULL AS DOUBLE) AS `a` LIMIT 0'

    parts = replace_statements('`t`', '`s`', ['a'], ['STRING'], [[str(i)] for i in range(10)], limit=30)
    assert parts[0].startswith('CREATE OR REPLACE TABLE `s` AS')
    assert all(p.startswith('INSERT INTO `s` ') for p in parts[1:-2])
    assert parts[-2:] == ['CREATE OR REPLACE TABLE `t` AS SELECT * FROM `s`', 'DROP TABLE IF EXISTS `s`']
