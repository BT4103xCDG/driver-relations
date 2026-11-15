import pandas as pd
import pytest

from cdg_common.config import Config
from cdg_common.storage import LocalTableStore, StoreBusy, TableStore


def test_a_write_that_fails_halfway_leaves_the_old_table_whole(store, monkeypatch):
    store.write("ops.x", pd.DataFrame({"k": [1, 2]}))

    def crash(self, path, **kwargs):
        open(path, "wb").write(b"half a parquet file")
        raise OSError("disk full")
    monkeypatch.setattr(pd.DataFrame, "to_parquet", crash)
    with pytest.raises(OSError):
        store.write("ops.x", pd.DataFrame({"k": [9]}))
    monkeypatch.undo()
    assert store.require("ops.x")["k"].tolist() == [1, 2]
    assert [p.name for p in store._path("ops.x").parent.iterdir()] == ["x.parquet"]       # no temporary file left behind


def test_the_write_lock_keeps_a_second_writer_out_until_it_is_released(store):
    with store.lock("ops.x"):
        with pytest.raises(StoreBusy):
            with store.lock("ops.x", timeout=0.2):
                pass
        with store.lock("ops.y", timeout=0.2):                                              # one lock per table
            pass
    with store.lock("ops.x", timeout=0.2):
        pass


def test_roundtrip_append_upsert(store):
    assert store.read("ops.x") is None and not store.exists("ops.x")
    store.write("ops.x", pd.DataFrame({"k": [1, 2], "v": ["a", "b"]}))
    store.append("ops.x", pd.DataFrame({"k": [3], "v": ["c"]}))
    assert store.require("ops.x")["k"].tolist() == [1, 2, 3]
    store.upsert("ops.x", pd.DataFrame({"k": [2, 4], "v": ["B", "d"]}), keys=["k"])
    out = store.require("ops.x").sort_values("k")
    assert out["k"].tolist() == [1, 2, 3, 4] and out.set_index("k")["v"].to_dict() == {1: "a", 2: "B", 3: "c", 4: "d"}


def test_three_part_names_and_default(tmp_path):
    s: TableStore = LocalTableStore(tmp_path)
    s.write("cdg_sim.fms_ins.truth", pd.DataFrame({"a": [1]}))
    assert s.exists("cdg_sim.fms_ins.truth")
    assert s.read("nope.nope", default=pd.DataFrame()) is not None
    with pytest.raises(KeyError):
        s.require("nope.nope")


def test_config_defaults_load():
    cfg = Config.load()
    assert cfg.bucket_boundaries() == [(-1, "EXPIRED"), (1, "0-1"), (7, "2-7"), (14, "8-14"), (30, "15-30"), (60, "31-60")]
    assert any(h.year == 2026 for h in cfg.holidays())


def test_changing_a_config_row_changes_behaviour_without_code(store):
    """Acceptance: editing ref.thresholds in the store changes the value on the next load."""
    assert Config.load(store).threshold("name_match_ratio") is None
    store.write("ref.thresholds", pd.DataFrame({"name": ["name_match_ratio"], "value": ["0.75"], "description": ["tuned"]}))
    assert Config.load(store).threshold("name_match_ratio") == 0.75


def test_extra_dir_extends_and_overrides(tmp_path):
    (tmp_path / "thresholds.csv").write_text("name,value,description\ntau,0.9,x\nname_match_ratio,0.8,override\n")
    (tmp_path / "templates.json").write_text('{"hello": {"subject": "Hi {name}", "body": "Car {veh}"}}')
    cfg = Config.load(extra_dirs=[tmp_path])
    assert cfg.threshold("tau") == 0.9 and cfg.threshold("name_match_ratio") == 0.8
    assert cfg.render("hello", name="Ann", veh="SMH3292H") == {"subject": "Hi Ann", "body": "Car SMH3292H"}


def test_template_missing_placeholder_is_loud(tmp_path):
    (tmp_path / "templates.json").write_text('{"t": {"subject": "S", "body": "needs {thing}"}}')
    with pytest.raises(KeyError, match="thing"):
        Config.load(extra_dirs=[tmp_path]).render("t")


def test_write_to_store_materialises_ref_tables(store):
    Config.load().write_to_store(store)
    assert store.exists("ref.bucket_boundaries") and store.exists("ref.sg_public_holidays")
