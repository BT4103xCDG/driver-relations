"""DL-3: seed local fake FMS tables once, without resetting existing records."""
from dataclasses import dataclass
from datetime import date
import hashlib
from pathlib import Path

import pandas as pd

from cdg_common import nric
from cdg_common.storage import LocalTableStore, TableStore
from .fms_input import DRIVER_COLUMNS, read_snapshot

SNAPSHOT_TABLE = "cdg_sim.fms_vl.report_snapshot"
DRIVERS_TABLE = "cdg_sim.fms_vl.drivers"
LICENCES_TABLE = "cdg_sim.fms_vl.vl_licences"
TABLES = (SNAPSHOT_TABLE, DRIVERS_TABLE, LICENCES_TABLE)
# "Real Drivers" is a demo group whose portal results are always "due for renewal".
REAL_DRIVERS_ENTITY = "Real Drivers"
ENTITIES = ("Comfort", "CityCab", REAL_DRIVERS_ENTITY)
ENTITY_KEYS = frozenset(e.upper() for e in ENTITIES)


@dataclass(frozen=True)
class SetupResult:
    created: bool
    row_counts: dict[str, int]


def build_seed_tables(snapshot: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Preserve all 23 FMS fields; add a stable key for the synthetic records."""
    if snapshot["NRIC"].isna().any():
        raise ValueError("Cannot seed FMS: a driver identifier is missing")
    keys = snapshot["NRIC"].map(nric.normalize)
    if keys.eq("").any() or keys.duplicated().any():
        raise ValueError("Cannot seed FMS: driver identifiers are blank or duplicated")
    records = snapshot.copy()
    records.insert(0, "driver_id", keys.map(
        lambda key: "DRV_" + hashlib.sha256(f"dr13-synthetic-driver|{key}".encode()).hexdigest()[:20]
    ))
    if records["driver_id"].duplicated().any():
        raise ValueError("Cannot seed FMS: internal driver keys collided")
    # AGE remains the source snapshot value. All stored LTA/status fields are retained.
    driver_fields = [c for c in DRIVER_COLUMNS if c not in {"VL_ISSUE_D", "VL_Expiry_Date"}]
    licence_fields = [c for c in snapshot.columns if c not in driver_fields]
    return {
        SNAPSHOT_TABLE: records,
        DRIVERS_TABLE: records[["driver_id", *driver_fields]].copy(),
        LICENCES_TABLE: records[["driver_id", *licence_fields]].copy(),
    }


def read_fms_report(store: TableStore) -> pd.DataFrame:
    """Join CURRENT driver/licence values back into the complete FMS report."""
    tables = store.read_many(TABLES) if hasattr(store, "read_many") else None
    drivers = tables[DRIVERS_TABLE] if tables is not None else store.require(DRIVERS_TABLE)
    licences = tables[LICENCES_TABLE] if tables is not None else store.require(LICENCES_TABLE)
    joined = drivers.merge(licences, on="driver_id", how="outer", validate="one_to_one", indicator=True)
    if not joined["_merge"].eq("both").all():
        raise ValueError("Fake FMS contains unmatched driver and licence records")
    joined = joined.set_index("driver_id").loc[drivers["driver_id"]].reset_index()
    # The baseline supplies column order only; values come from current tables.
    baseline = tables[SNAPSHOT_TABLE] if tables is not None else store.require(SNAPSHOT_TABLE)
    return joined.loc[:, baseline.columns].copy()


def initialise_local_fms(source: Path, data_root: Path, *, real_drivers: Path | None = None,
                         run_date: date | None = None) -> SetupResult:
    """Create all three tables only when none exists. Never reset existing data.

    real_drivers: optional git-ignored file merged in with dates relative to run_date.
    """
    from .runtime import local_table_store
    store = local_table_store(data_root)
    existing = [name for name in TABLES if store.exists(name)]
    if existing:
        if len(existing) != len(TABLES):
            raise RuntimeError("Incomplete local FMS setup found; inspect it before retrying. No existing tables were changed.")
        read_fms_report(store)
        return SetupResult(False, {name: len(store.require(name)) for name in TABLES})
    snapshot = read_snapshot(source)
    if real_drivers is not None:
        from .real_drivers import add_real_drivers
        if run_date is None:
            raise ValueError("A run date is needed to date the Real Drivers' licences")
        snapshot = add_real_drivers(snapshot, real_drivers, run_date)
    tables = build_seed_tables(snapshot)
    for name, frame in tables.items():
        store.write(name, frame)
    pd.testing.assert_frame_equal(read_fms_report(store), tables[SNAPSHOT_TABLE])
    return SetupResult(True, {name: len(store.require(name)) for name in TABLES})
