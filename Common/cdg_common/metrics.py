"""Per-step timing log (requirement AR3): how long each pipeline step takes, and how much officer time remains."""
from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Iterator

import pandas as pd

from .clock import Clock
from .storage import TableStore

METRICS_TABLE = "ops.run_metrics"
METRIC_COLUMNS = ["ts", "date", "case_id", "workflow", "step", "actor", "seconds", "officer_seconds"]


class MetricsLogger:
    def __init__(self, store: TableStore, clock: Clock | None = None):
        self.store = store
        self.clock = clock or Clock()
        self._rows: list[dict] = []

    def record(self, case_id: str, workflow: str, step: str, seconds: float = 0.0, officer_seconds: float = 0.0,
               actor: str = "bot") -> None:
        ts = self.clock.now_iso()
        self._rows.append({"ts": ts, "date": ts[:10], "case_id": case_id, "workflow": workflow, "step": step,
                           "actor": actor, "seconds": float(seconds), "officer_seconds": float(officer_seconds)})

    @contextmanager
    def step(self, case_id: str, workflow: str, step: str, actor: str = "bot", officer_seconds: float = 0.0) -> Iterator[None]:
        start = time.perf_counter()
        try:
            yield
        finally:
            self.record(case_id, workflow, step, time.perf_counter() - start, officer_seconds, actor)

    def flush(self) -> None:
        if self._rows:
            self.store.append(METRICS_TABLE, pd.DataFrame(self._rows, columns=METRIC_COLUMNS))
            self._rows = []


def minutes_per_case(store: TableStore, workflow: str) -> pd.DataFrame:
    """Median total (bot + officer) minutes per case per day, the headline AR3 number."""
    df = store.read(METRICS_TABLE, default=pd.DataFrame(columns=METRIC_COLUMNS))
    df = df[df["workflow"] == workflow]
    if df.empty:
        return pd.DataFrame(columns=["date", "cases", "median_minutes_per_case"])
    df = df.assign(total_seconds=df["seconds"] + df["officer_seconds"])
    per_case = (df.groupby(["date", "case_id"])["total_seconds"].sum() / 60.0).rename("minutes").reset_index()
    return per_case.groupby("date").agg(cases=("case_id", "nunique"), median_minutes_per_case=("minutes", "median")).reset_index()
