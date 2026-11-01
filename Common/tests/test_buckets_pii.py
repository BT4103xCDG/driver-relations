from datetime import date

import pandas as pd
import pytest

from cdg_common import buckets, pii


@pytest.mark.parametrize("days,label", [
    (61, ">60"), (60, "31-60"), (31, "31-60"), (30, "15-30"), (15, "15-30"), (14, "8-14"), (8, "8-14"),
    (7, "2-7"), (2, "2-7"), (1, "0-1"), (0, "0-1"), (-1, "EXPIRED"), (-400, "EXPIRED"),
])
def test_bucket_boundaries(days, label):
    run = date(2026, 10, 25)
    expiry = date.fromordinal(run.toordinal() + days)
    assert buckets.bucket(expiry, run) == (days, label)


def test_bucket_missing_expiry():
    assert buckets.bucket(None, "2026-10-25") == (None, None)
    assert buckets.bucket("NA", "2026-10-25") == (None, None)


def test_bucket_series_matches_scalar():
    s = pd.Series(["2026-10-25", "2026-11-25", None, "2025-01-01"])
    out = buckets.bucket_series(s, "2026-10-25")
    assert out["bucket"].iloc[[0, 1, 3]].tolist() == ["0-1", "31-60", "EXPIRED"] and pd.isna(out["bucket"].iloc[2])
    assert pd.isna(out["days_to_expiry"].iloc[2])


def test_hash_is_stable_salted_and_hides_value():
    a, b = pii.hash_id("S1234567D", salt="x"), pii.hash_id("s1234567d ", salt="x")
    assert a == b and "1234567" not in a and a != pii.hash_id("S1234567D", salt="y")
    assert pii.hash_id("", salt="x") is None and pii.hash_id(None) is None


def test_redact_text():
    out = pii.redact_text("driver S1234567D phoned from 91234567")
    assert "1234567" not in out and "S123****D" in out
