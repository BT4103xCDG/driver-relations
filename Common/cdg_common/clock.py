"""Clocks: the real one for production runs, a controllable one for simulation and tests."""
from __future__ import annotations

from datetime import date, datetime, timedelta


class Clock:
    def now(self) -> datetime:
        return datetime.now().replace(microsecond=0)

    def today(self) -> date:
        return self.now().date()

    def now_iso(self) -> str:
        return self.now().isoformat(timespec="seconds")


class SimClock(Clock):
    """A clock you set and advance. Used by the scenario runner so weeks of operation replay in minutes."""

    def __init__(self, start: datetime | date | str):
        if isinstance(start, str):
            start = datetime.fromisoformat(start)
        if isinstance(start, date) and not isinstance(start, datetime):
            start = datetime(start.year, start.month, start.day, 8, 0, 0)
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, days: float = 0, hours: float = 0, minutes: float = 0, seconds: float = 0) -> None:
        self._now += timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)

    def set_date(self, d: date, hour: int = 8) -> None:
        self._now = datetime(d.year, d.month, d.day, hour, 0, 0)
