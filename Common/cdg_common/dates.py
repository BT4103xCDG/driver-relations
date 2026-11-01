"""Date parsing and Singapore working-day arithmetic.

Convention used across all tables: dates are ISO strings 'YYYY-MM-DD' and timestamps 'YYYY-MM-DDTHH:MM:SS'.
Logic converts to datetime.date with parse_any() and back with iso().
"""
from __future__ import annotations

import calendar
import csv
import re
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

_FORMATS = (
    "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d", "%d %b %Y", "%d %B %Y",
    "%d-%b-%Y", "%d %b %y", "%b %d, %Y", "%B %d, %Y",
)
_NULL_STRINGS = {"", "na", "n/a", "nan", "nat", "none", "null", "-", "--"}
_ISO_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ]\d{2}:\d{2}")


def parse_any(value: Any) -> date | None:
    """Best-effort date parser. Returns None for blanks, 'NA', NaN/NaT and unparseable text."""
    if value is None or value is pd.NaT:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        if value != value:  # NaN
            return None
        if 20000 <= float(value) <= 80000:  # Excel serial day number
            return date(1899, 12, 30) + timedelta(days=int(value))
        return None
    text = str(value).strip()
    if text.lower() in _NULL_STRINGS:
        return None
    iso_match = _ISO_PREFIX.match(text)
    if iso_match:
        text = iso_match.group(1)
    text = re.sub(r"\s+", " ", text)
    for fmt in _FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    if re.fullmatch(r"\d{5}", text):
        return parse_any(int(text))
    return None


def iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def add_months(d: date, months: int) -> date:
    """Calendar-month addition, clamping to the end of shorter months (31 Jan + 1 month = 28/29 Feb)."""
    month_index = d.month - 1 + months
    year, month = d.year + month_index // 12, month_index % 12 + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


@lru_cache(maxsize=1)
def default_holidays() -> frozenset[date]:
    path = Path(__file__).parent / "ref_data" / "sg_public_holidays.csv"
    with open(path, newline="") as fh:
        rows = csv.DictReader(line for line in fh if not line.startswith("#"))
        return frozenset(parse_any(r["date"]) for r in rows if parse_any(r["date"]))


def is_working_day(d: date, holidays: Iterable[date] | None = None) -> bool:
    hol = default_holidays() if holidays is None else set(holidays)
    return d.weekday() < 5 and d not in hol


def prev_working_day(d: date, holidays: Iterable[date] | None = None) -> date:
    """The last working day strictly before d."""
    hol = default_holidays() if holidays is None else set(holidays)
    cur = d - timedelta(days=1)
    while not is_working_day(cur, hol):
        cur -= timedelta(days=1)
    return cur


def next_working_day(d: date, holidays: Iterable[date] | None = None) -> date:
    """The first working day strictly after d."""
    hol = default_holidays() if holidays is None else set(holidays)
    cur = d + timedelta(days=1)
    while not is_working_day(cur, hol):
        cur += timedelta(days=1)
    return cur
