from datetime import date, datetime

import pandas as pd
import pytest

from cdg_common import dates


@pytest.mark.parametrize("value,expected", [
    ("2026-04-06", date(2026, 4, 6)),
    ("2026-04-06 00:00:00", date(2026, 4, 6)),
    ("06/04/2026", date(2026, 4, 6)),
    ("29/09/2026", date(2026, 9, 29)),
    ("18 Oct 2025", date(2025, 10, 18)),
    ("17 Apr 2027", date(2027, 4, 17)),
    ("6 April 2026", date(2026, 4, 6)),
    ("06-04-2026", date(2026, 4, 6)),
    (pd.Timestamp("2026-04-06"), date(2026, 4, 6)),
    (datetime(2026, 4, 6, 9, 30), date(2026, 4, 6)),
    (46118, date(2026, 4, 6)),          # Excel serial
])
def test_parse_any(value, expected):
    assert dates.parse_any(value) == expected


@pytest.mark.parametrize("value", [None, "", "NA", "n/a", "nan", float("nan"), pd.NaT, "not a date", "31/02/2026"])
def test_parse_any_blank_or_bad(value):
    assert dates.parse_any(value) is None


def test_add_months_clamps_end_of_month():
    assert dates.add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert dates.add_months(date(2027, 1, 31), 1) == date(2027, 2, 28)
    assert dates.add_months(date(2026, 10, 7), 1) == date(2026, 11, 7)
    assert dates.add_months(date(2026, 12, 15), 2) == date(2027, 2, 15)


def test_working_days_skip_weekends_and_holidays():
    friday = date(2026, 10, 23)
    assert dates.next_working_day(friday) == date(2026, 10, 26)       # Mon
    assert dates.prev_working_day(date(2026, 10, 26)) == friday
    # Deepavali 2026 observed Mon 9 Nov: Friday 6 Nov -> next working day is Tue 10 Nov
    assert dates.next_working_day(date(2026, 11, 6)) == date(2026, 11, 10)
    assert dates.prev_working_day(date(2026, 11, 10)) == date(2026, 11, 6)
    assert not dates.is_working_day(date(2026, 12, 25))
    assert dates.is_working_day(date(2026, 12, 24))


def test_iso_round_trip():
    assert dates.iso(date(2026, 4, 6)) == "2026-04-06" and dates.iso(None) is None
