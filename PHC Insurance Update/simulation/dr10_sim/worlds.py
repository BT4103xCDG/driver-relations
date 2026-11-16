"""The demo's two worlds, each with its own data folder, both starting from the same simulated history (25 Oct 2026 up to today).

    <root>/baseline/<day>/   the history, simulated once each time the app starts: drivers reply, reminders go out by themselves and
                             simulated officers work the queue until a few days before today (officers_stop_days), so the latest documents
                             are left for a person; on the last day (today) automatic reminders are off and the reminder drafts wait too. Three unmatched driver emails arrive on the first day.
                             One saved copy per day.
    <root>/live/             LIVE: what an officer works on. Made from the baseline's today the first time, then kept: only today can be
                             changed (the app shows no other day), and each new real day is simulated onto it when the app opens.
                             Made again from the baseline when the code changed (a redeploy keeps the app's disk, so an old Live would
                             otherwise keep the old code's history).
    <root>/sim/              SIMULATION: a sandbox, rebuilt from the baseline at every start and on Restart. Any day can be shown and changed:
                             a saved day opens instantly; going forward from a changed day, or past today, simulates the days in between.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

from cdg_common.dates import parse_any

from .main import new_scenario, run
from .state import ScenarioState

Build = Callable[[str, str], Callable[[], Any]]          # (root, run date) -> a function that builds the context


def _simulate(build: Build, root: Path, through: date, officers: Callable[[date], bool], progress: Callable[[date], None] | None = None,
              save_to: Path | None = None, review_examples_on: date | None = None) -> None:
    """Simulate the folder's world day by day after its last simulated day, up to and including `through`."""
    last = parse_any(ScenarioState(root).data["last_day"])
    while last < through:
        last += timedelta(days=1)
        if progress:
            progress(last)
        run(build(str(root), (last - timedelta(days=1)).isoformat())(), 1, officers=officers(last), review_examples_on=review_examples_on)
        if save_to is not None:
            _copy(root, save_to / last.isoformat())


def _copy(source: Path, target: Path) -> None:
    """Copy a world's folder. Its data records full file paths (documents, OCR text, mailbox files), so they are moved to the copy."""
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(source, target)
    _relocate(target, str(source.resolve()), str(target.resolve()))


def _relocate(folder: Path, old: str, new: str) -> None:
    """Rewrite every stored path that starts with `old` (tables, SQLite files, JSON state) to start with `new`."""
    import sqlite3

    import pandas as pd
    for path in (folder / "tables").rglob("*.parquet"):
        frame, changed = pd.read_parquet(path), False
        for column in frame.columns:
            if frame[column].dtype == object:
                hit = frame[column].map(lambda v: isinstance(v, str) and old in v)
                if hit.any():
                    frame.loc[hit, column] = frame.loc[hit, column].str.replace(old, new, regex=False)
                    changed = True
        if changed:
            frame.to_parquet(path, index=False)
    for path in (folder / "sim").rglob("*.sqlite"):
        with sqlite3.connect(path) as db:
            for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                for column in [row[1] for row in db.execute(f"PRAGMA table_info('{table}')")]:
                    db.execute(f'UPDATE "{table}" SET "{column}" = replace("{column}", ?, ?) WHERE typeof("{column}") = \'text\' AND instr("{column}", ?) > 0',
                               (old, new, old))
    for path in (folder / "sim").rglob("*.json"):
        text = path.read_text()
        if old in text:
            path.write_text(text.replace(old, new))


def _code_version() -> str:
    """A hash of everything that shapes the simulated history: the pipeline, the simulation, config.yml and the mock data."""
    project = Path(__file__).resolve().parents[2]
    files = sorted(p for folder in ("src/dr10", "simulation/dr10_sim", "mock_data") for p in (project / folder).rglob("*")
                   if p.is_file() and p.suffix in (".py", ".csv", ".yml"))
    digest = hashlib.sha1()
    for path in [*files, project / "config.yml"]:
        digest.update(str(path.relative_to(project)).encode() + path.read_bytes())
    return digest.hexdigest()


def _fingerprint(root: Path) -> str:
    files = sorted(p for folder in ("tables", "sim") for p in (root / folder).rglob("*") if p.is_file())
    return hashlib.sha1("".join(f"{p.relative_to(root)}:{p.stat().st_size}:{p.stat().st_mtime_ns};" for p in files).encode()).hexdigest()


class Worlds:
    def __init__(self, root: str | Path, build: Build, first_day: date, seed: int = 3, test_pack: bool = True, officers_stop_days: int = 5,
                 code_version: str | None = None):
        """officers_stop_days: simulated officers work the queue until this many days before today, so the documents drivers sent in the
        last days are waiting for a person (to approve, review or send back)."""
        self.root, self.build, self.first_day, self.seed, self.test_pack = Path(root), build, first_day, seed, test_pack
        self.officers_until = timedelta(days=officers_stop_days)
        self.code_version = code_version or _code_version()
        self.baseline, self.live, self.sim = self.root / "baseline", self.root / "live", self.root / "sim"
        self.progress: dict[str, Any] = {"done": 0, "total": 0, "day": None, "ready": False, "error": None}
        self._lock = threading.Lock()

    # ---- the shared history -------------------------------------------------------------------------------------------------------
    def prepare(self, today: date) -> None:
        """Simulate the history from the first day up to today (a fresh start), then make Live (first time only) and Simulation from it.
        Live is brought up to today if real days have passed since it was made. Safe to call from a background thread."""
        with self._lock:
            try:
                self.progress.update(done=0, total=(today - self.first_day).days + 1, ready=False, error=None)
                work = self.root / "building"
                shutil.rmtree(work, ignore_errors=True)
                shutil.rmtree(self.baseline, ignore_errors=True)
                self.baseline.mkdir(parents=True)
                start = self.first_day.isoformat()
                new_scenario(self.build(str(work), start), start, seed=self.seed, test_pack=self.test_pack, unmatched_examples=True)
                yesterday = today - timedelta(days=1)
                _simulate(self.build, work, yesterday, officers=lambda day: day < today - self.officers_until, progress=self._tick,
                          save_to=self.baseline, review_examples_on=yesterday)   # today opens with documents an officer has to judge
                from dr10.ingestion.reminders import set_automatic_reminders      # reminders went out by themselves in the history;
                set_automatic_reminders(self.build(str(work), yesterday.isoformat())(), False, "sim")   # from today an officer sends them
                _simulate(self.build, work, today, officers=lambda day: False, progress=self._tick, save_to=self.baseline)
                shutil.rmtree(work, ignore_errors=True)
                built_with = self.root / "live_built_with.txt"
                if self.live.exists() and (not built_with.exists() or built_with.read_text() != self.code_version):
                    shutil.rmtree(self.live)                                   # made by other code: its history would not match
                if not self.live.exists():
                    _copy(self.baseline / today.isoformat(), self.live)
                    built_with.write_text(self.code_version)
                self.catch_up_live(today)
                self.restart_sim(today)
                self.progress["ready"] = True
            except Exception as err:                                 # noqa: BLE001  (shown on the page instead of a silent hang)
                self.progress["error"] = f"{type(err).__name__}: {err}"
                raise

    def _tick(self, day: date) -> None:
        self.progress.update(day=day.isoformat(), done=(day - self.first_day).days + 1)

    def baseline_days(self) -> list[date]:
        return sorted(parse_any(p.name) for p in self.baseline.iterdir() if p.is_dir()) if self.baseline.exists() else []

    # ---- live -----------------------------------------------------------------------------------------------------------------------
    def live_day(self) -> date | None:
        last = ScenarioState(self.live).data.get("last_day") if self.live.exists() else None
        return parse_any(last) if last else None

    def catch_up_live(self, today: date) -> None:
        """Real days passed since Live was last opened: simulate them (drivers reply, the daily run), leaving each day's queue for officers."""
        if self.live.exists() and self.live_day() and self.live_day() < today:
            _simulate(self.build, self.live, today, officers=lambda day: False, review_examples_on=today - timedelta(days=1))

    # ---- simulation -----------------------------------------------------------------------------------------------------------------
    def sim_day(self) -> date | None:
        last = ScenarioState(self.sim).data.get("last_day") if self.sim.exists() else None
        return parse_any(last) if last else None

    def restart_sim(self, today: date) -> None:
        """Simulation back to the untouched history, on today."""
        self._show_sim(today)

    def sim_go_to(self, target: date, officers: bool = False, progress: Callable[[date], None] | None = None) -> None:
        """Show the Simulation on `target`. Days in the history open as they were (changes made in the sandbox are dropped when going back,
        or forward onto an unchanged history); going forward from a changed day, or past the history, simulates the days in between."""
        target = max(target, self.first_day)
        current, saved = self.sim_day(), self.baseline_days()
        changed = self.sim.exists() and _fingerprint(self.sim) != self._marker().get("fingerprint")
        if target in saved and not (changed and current and target > current):
            self._show_sim(target)
            return
        if current is None or target < current:
            start = max(d for d in saved if d <= target) if any(d <= target for d in saved) else None
            if start is None:
                return
            self._show_sim(start)
        _simulate(self.build, self.sim, target, officers=lambda day: officers, progress=progress)
        self._mark()

    def _show_sim(self, day: date) -> None:
        _copy(self.baseline / day.isoformat(), self.sim)
        self._mark()

    def _marker(self) -> dict[str, Any]:
        path = self.root / "sim_shown.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def _mark(self) -> None:
        (self.root / "sim_shown.json").write_text(json.dumps({"fingerprint": _fingerprint(self.sim)}))
