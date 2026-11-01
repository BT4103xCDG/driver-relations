"""Days-to-expiry classification (requirement AR1), shared by DR-10 and DR-13."""
from __future__ import annotations

from datetime import date
from typing import Sequence

import pandas as pd

from .dates import parse_any

# (inclusive upper bound of days_to_expiry, label); anything above the last bound is ">60".
DEFAULT_BOUNDARIES: tuple[tuple[int, str], ...] = (
    (-1, "EXPIRED"),
    (1, "0-1"),
    (7, "2-7"),
    (14, "8-14"),
    (30, "15-30"),
    (60, "31-60"),
)
FAR_LABEL = ">60"
LABEL_ORDER = ["EXPIRED", "0-1", "2-7", "8-14", "15-30", "31-60", FAR_LABEL]
DISPLAY_NAME = "bucket (days to expiry)"          # column / filter title shown to officers


def days_to_expiry(expiry: date | str | None, run_date: date | str) -> int | None:
    exp, run = parse_any(expiry), parse_any(run_date)
    if exp is None or run is None:
        return None
    return (exp - run).days


def bucket_for_days(days: int | None, boundaries: Sequence[tuple[int, str]] = DEFAULT_BOUNDARIES) -> str | None:
    if days is None:
        return None
    for upper, label in boundaries:
        if days <= upper:
            return label
    return FAR_LABEL


def bucket(expiry: date | str | None, run_date: date | str,
           boundaries: Sequence[tuple[int, str]] = DEFAULT_BOUNDARIES) -> tuple[int | None, str | None]:
    """Return (days_to_expiry, bucket label). Both None when the expiry date is missing."""
    days = days_to_expiry(expiry, run_date)
    return days, bucket_for_days(days, boundaries)


def bucket_series(expiry: pd.Series, run_date: date | str,
                  boundaries: Sequence[tuple[int, str]] = DEFAULT_BOUNDARIES) -> pd.DataFrame:
    """Vectorised helper returning a frame with days_to_expiry and bucket columns."""
    days = expiry.map(lambda v: days_to_expiry(v, run_date))
    labels = days.map(lambda d: bucket_for_days(None if pd.isna(d) else int(d), boundaries))
    return pd.DataFrame({"days_to_expiry": days.astype("Int64"), "bucket": labels})
