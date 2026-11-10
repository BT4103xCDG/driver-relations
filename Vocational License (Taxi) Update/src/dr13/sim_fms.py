"""Fake FMS adapter with approval-gated local expiry updates."""
from datetime import date

import pandas as pd

from cdg_common.adapters import FmsVlClient
from cdg_common.dates import parse_any
from cdg_common.storage import TableStore
from .fms_setup import DRIVERS_TABLE, ENTITY_KEYS, LICENCES_TABLE, read_fms_report


def normalise_entity(entity: str) -> str:
    value = entity.strip().upper()
    if value not in ENTITY_KEYS:
        raise ValueError("Entity must be Comfort, CityCab or Real Drivers; Prime is excluded from DR-13")
    return value


def query_date(value: str | date) -> date:
    parsed = parse_any(value) if isinstance(value, (str, date)) else None
    if parsed is None:
        raise ValueError(f"Invalid expiry query date: {value!r}")
    return parsed


class SimFmsVlClient(FmsVlClient):
    def __init__(self, store: TableStore):
        self.store = store

    def list_drivers(self, entity: str | None = None) -> pd.DataFrame:
        report = read_fms_report(self.store)
        entities = report["Entity"].astype("string").str.strip().str.upper()
        mask = entities.eq(normalise_entity(entity)) if entity is not None else entities.isin(list(ENTITY_KEYS))
        return report.loc[mask.fillna(False)].copy()

    def get_expiring_vl(self, entity: str, start: str, end: str) -> pd.DataFrame:
        """Current FMS report for one entity, with inclusive expiry boundaries.

        Missing expiry is excluded; engagement statuses remain visible without
        treating this date selection as a decision to remind a driver.
        """
        start_date, end_date = query_date(start), query_date(end)
        if end_date < start_date:
            raise ValueError("Expiry range end must be on or after its start")
        report = self.list_drivers(entity)
        expiry = report["VL_Expiry_Date"].map(parse_any)
        selected = expiry.map(lambda d: d is not None and start_date <= d <= end_date)
        result = report.loc[selected].copy()
        # Sort by parsed dates rather than raw strings, preserving original fields.
        order = result["VL_Expiry_Date"].map(parse_any).sort_values(kind="stable").index
        return result.loc[order].reset_index(drop=True)

    def get_driver(self, driver_id: str) -> dict | None:
        return self._record(DRIVERS_TABLE, driver_id)

    def get_licence(self, driver_id: str) -> dict | None:
        return self._record(LICENCES_TABLE, driver_id)

    def _record(self, table: str, driver_id: str) -> dict | None:
        frame = self.store.require(table)
        rows = frame.loc[frame["driver_id"].eq(driver_id)]
        if rows.empty:
            return None
        if len(rows) != 1:
            raise ValueError("Fake FMS contains duplicate driver keys")
        return {key: None if pd.isna(value) else value for key, value in rows.iloc[0].items()}

    def export_vl_records(self) -> pd.DataFrame:
        return self.list_drivers()

    def get_relief_drivers(self, driver_id: str) -> list[dict]:
        raise NotImplementedError("The source has no hirer/relief relationships yet")

    def update_vl_expiry(self, driver_id: str, new_expiry: str, approval_id: str | None, actor: str = "bot") -> None:
        from .fms_updates import apply_expiry_update
        apply_expiry_update(self.store, driver_id, new_expiry, approval_id, actor)

    def attach_evidence(self, driver_id: str, filename: str, data: bytes, approval_id: str | None, actor: str = "bot") -> str:
        raise NotImplementedError("Evidence writes are not implemented yet")

    def add_remark(self, driver_id: str, text: str, approval_id: str | None, actor: str = "bot") -> None:
        raise NotImplementedError("Remark writes are not implemented yet")
