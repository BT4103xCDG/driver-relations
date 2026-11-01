"""INS-5: clean the FMS records: plate check, duplicates, days to expiry, bucket (days to expiry) and exception codes. Pure function, no I/O."""
from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd

from cdg_common import vehicle
from cdg_common.buckets import bucket
from cdg_common.dates import parse_any

from .. import tokens

def _none(value: Any) -> Any:
    """pandas turns None into NaN (and <NA>); the pipeline always wants a real None for 'missing'."""
    return None if value is None or (not isinstance(value, str) and pd.isna(value)) else value


def clean_report(df: pd.DataFrame, run_date: date | str, config) -> pd.DataFrame:
    """One row per vehicle with validation flags, channel, bucket and case id. Pure function (no I/O)."""
    run = parse_any(run_date)
    boundaries = config.bucket_boundaries()
    chase_uninsured = bool(config.threshold("chase_no_insurance", 1))
    out = df.copy()
    out = out.astype(object).where(out.notna(), None)
    out["VEH_REGN"] = out["VEH_REGN"].str.upper().str.replace(r"\s+", "", regex=True)
    dup_mask = out.duplicated("VEH_REGN", keep="last")
    out = out[~dup_mask].reset_index(drop=True)
    out["EMAIL"] = out["EMAIL"].map(lambda e: e.strip().lower() if isinstance(e, str) and "@" in e else None)
    out["plate_valid"] = out["VEH_REGN"].map(vehicle.is_valid_reg)
    expiry = out["INS_EXPIRY"].map(parse_any)
    days, labels = zip(*[bucket(e, run, boundaries) if boundaries else bucket(e, run) for e in expiry]) if len(out) else ([], [])
    out["days_to_expiry"], out["bucket"] = list(days), list(labels)
    out["case_id"] = [tokens.case_id(v, e) for v, e in zip(out["VEH_REGN"], out["INS_EXPIRY"])]
    exceptions: list[list[str]] = []
    for row in out.itertuples():
        codes: list[str] = []
        if _none(row.INS_EXPIRY) is None:
            codes.append("NO_INSURANCE_ON_RECORD")
        elif _none(row.days_to_expiry) is not None and row.days_to_expiry < 0:
            codes.append("OVERDUE")
        if _none(row.EMAIL) is None:
            codes.append("NO_EMAIL")                    # cannot be emailed: goes on the officer's call list
        if not row.plate_valid:
            codes.append("DATA_ERROR")
        rental_end = parse_any(getattr(row, "RENTAL_END", None)) if "RENTAL_END" in out.columns else None
        if rental_end and rental_end < run:
            codes.append("RENTAL_ENDED")
        exceptions.append(codes)
    out["exception_codes"] = exceptions
    out["in_scope"] = [("NO_INSURANCE_ON_RECORD" not in c or chase_uninsured) for c in exceptions]
    out["duplicates_dropped"] = int(dup_mask.sum())
    return out
