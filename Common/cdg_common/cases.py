"""Generic case model with an append-only audit trail (replaces the officers' personal spreadsheets).

A CaseBook loads the cases + events tables, applies validated transitions in memory and flushes both back
to the store. Every operation is idempotent: re-running a job on the same day creates no duplicate cases
or events (events carry an optional idempotency key).

Several processes share the tables (the daily job, every officer's app session, DR-10 and DR-13). A flush therefore writes only
the cases this book changed, over a fresh read taken under the table's write lock, and refuses with ConcurrentCaseUpdate when
another process changed one of those cases since this book loaded it: a clash is reported instead of silently losing a change.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable

import pandas as pd

from .clock import Clock
from .storage import TableStore

CASES_TABLE = "ops.cases"
EVENTS_TABLE = "ops.case_events"
CASE_COLUMNS = [
    "case_id", "workflow", "subject_key", "status", "sub_status", "expiry_date", "days_to_expiry", "bucket",
    "assigned_officer", "next_action", "next_action_date", "confidence", "exception_codes", "evidence_uri",
    "created_at", "updated_at", "attrs",
]
EVENT_COLUMNS = [
    "event_id", "case_id", "workflow", "ts", "actor", "actor_type", "event_type", "from_status", "to_status",
    "reason", "payload", "idem_key", "approval_id",
]
_JSON_FIELDS = {"exception_codes", "attrs"}
_VERSION_FIELDS = ("status", "updated_at", "attrs", "next_action", "next_action_date", "assigned_officer", "exception_codes")


class IllegalTransition(Exception):
    pass


class ConcurrentCaseUpdate(RuntimeError):
    """Another process changed these cases after this book loaded them. Nothing was written: reload and try again."""

    def __init__(self, case_ids: list[str]):
        super().__init__(f"changed by someone else since it was opened, nothing was saved; reload and try again: {', '.join(case_ids)}")
        self.case_ids = case_ids


def _version(row: dict[str, Any]) -> tuple[str, ...]:
    """What a case looked like, compared as text so that a value reads back the same from parquet, Delta or a SQL warehouse."""
    def text(value: Any) -> str:
        return "" if value is None or (not isinstance(value, (str, bytes)) and pd.isna(value)) else str(value)
    return tuple(text(row.get(f)) for f in _VERSION_FIELDS)


@dataclass
class StateMachine:
    """Allowed status transitions for one workflow. `from -> {to, ...}`; '*' allows a target from any state."""

    initial: str
    transitions: dict[str, set[str]]
    terminal: set[str] = field(default_factory=set)

    def allows(self, current: str, target: str) -> bool:
        if current == target:
            return True
        if current in self.terminal:
            return False
        return target in self.transitions.get(current, set()) or target in self.transitions.get("*", set())


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


class CaseBook:
    def __init__(self, store: TableStore, workflow: str, machine: StateMachine, clock: Clock | None = None):
        self.store, self.workflow, self.machine = store, workflow, machine
        self.clock = clock or Clock()
        cases = store.read(CASES_TABLE)
        events = store.read(EVENTS_TABLE)
        self._cases: dict[str, dict[str, Any]] = {}
        if cases is not None and not cases.empty:
            for row in cases[cases["workflow"] == workflow].to_dict("records"):
                self._cases[row["case_id"]] = row
        self._other_cases = (
            cases[cases["workflow"] != workflow] if cases is not None and not cases.empty else pd.DataFrame(columns=CASE_COLUMNS)
        )
        self._events_existing = len(events) if events is not None else 0
        self._idem: set[str] = set()
        self._approvals: dict[str, dict[str, Any]] = {}
        if events is not None and not events.empty:
            mine = events[events["workflow"] == workflow]
            self._idem = {k for k in mine["idem_key"].dropna() if k}
            for row in mine[mine["event_type"] == "APPROVED"].to_dict("records"):
                self._approvals[row["approval_id"]] = row
        self._new_events: list[dict[str, Any]] = []
        self._loaded = {case_id: _version(row) for case_id, row in self._cases.items()}     # each case as this book first saw it
        self._dirty: set[str] = set()                                                       # cases changed here and not yet flushed

    # ---- reads ---------------------------------------------------------------------------------------
    def get(self, case_id: str) -> dict[str, Any] | None:
        row = self._cases.get(case_id)
        return self._decode(row) if row else None

    def exists(self, case_id: str) -> bool:
        return case_id in self._cases

    def all(self) -> list[dict[str, Any]]:
        return [self._decode(r) for r in self._cases.values()]

    def find(self, **criteria: Any) -> list[dict[str, Any]]:
        def match(row: dict[str, Any]) -> bool:
            return all(row.get(k) == v for k, v in criteria.items())
        return [c for c in self.all() if match(c)]

    def to_frame(self) -> pd.DataFrame:
        if not self._cases:
            return pd.DataFrame(columns=CASE_COLUMNS)
        return pd.DataFrame(list(self._cases.values()), columns=CASE_COLUMNS)

    def events_frame(self) -> pd.DataFrame:
        stored = self.store.read(EVENTS_TABLE, default=pd.DataFrame(columns=EVENT_COLUMNS))
        new = pd.DataFrame(self._new_events, columns=EVENT_COLUMNS)
        frame = pd.concat([stored, new], ignore_index=True) if len(new) else stored
        return frame[frame["case_id"].isin(self._cases)] if len(frame) else frame

    @staticmethod
    def _decode(row: dict[str, Any]) -> dict[str, Any]:
        out = dict(row)
        for f in _JSON_FIELDS:
            raw = out.get(f)
            out[f] = json.loads(raw) if isinstance(raw, str) and raw else ([] if f == "exception_codes" else {})
        return out

    # ---- writes --------------------------------------------------------------------------------------
    def open_case(self, case_id: str, subject_key: str, actor: str = "bot", status: str | None = None,
                  **fields: Any) -> bool:
        """Create the case if new (returns True). If it exists, only refresh `fields` and log nothing."""
        if case_id in self._cases:
            self._apply(case_id, fields)
            return False
        now = self.clock.now_iso()
        row = {c: None for c in CASE_COLUMNS}
        row.update(case_id=case_id, workflow=self.workflow, subject_key=subject_key,
                   status=status or self.machine.initial, created_at=now, updated_at=now,
                   exception_codes="[]", attrs="{}")
        self._cases[case_id] = row
        self._apply(case_id, fields)
        self._event(case_id, actor, "CASE_OPENED", None, row["status"], reason="", payload=fields, idem_key=f"open:{case_id}")
        return True

    def transition(self, case_id: str, to_status: str, actor: str = "bot", reason: str = "",
                   event_type: str = "STATUS_CHANGE", idem_key: str | None = None, **fields: Any) -> bool:
        """Move a case to `to_status`. Returns False (no-op) if the idem_key was already recorded."""
        row = self._cases[case_id]
        if idem_key and idem_key in self._idem:
            return False
        current = row["status"]
        if not self.machine.allows(current, to_status):
            raise IllegalTransition(f"{case_id}: {current} -> {to_status} is not allowed")
        row["status"] = to_status
        self._apply(case_id, fields)
        self._event(case_id, actor, event_type, current, to_status, reason, fields, idem_key)
        return True

    def record_event(self, case_id: str, event_type: str, actor: str = "bot", reason: str = "",
                     payload: dict[str, Any] | None = None, idem_key: str | None = None,
                     approval_id: str | None = None) -> bool:
        """Log something that happened without changing status (a reminder sent, a call made, ...)."""
        if case_id not in self._cases:
            raise KeyError(case_id)
        if idem_key and idem_key in self._idem:
            return False
        self._event(case_id, actor, event_type, self._cases[case_id]["status"], self._cases[case_id]["status"],
                    reason, payload or {}, idem_key, approval_id)
        return True

    def seen(self, idem_key: str) -> bool:
        """True if an event with this idempotency key was already recorded."""
        return idem_key in self._idem

    def update(self, case_id: str, **fields: Any) -> None:
        """Change case fields without a status change or an event (bookkeeping such as next_action)."""
        self._apply(case_id, fields)

    def approve(self, case_id: str, officer: str, reason: str = "", payload: dict[str, Any] | None = None) -> str:
        """Record an officer approval and return its approval_id (the sim FMS only accepts writes with one)."""
        approval_id = f"APR-{case_id}-{len([a for a in self._approvals.values() if a['case_id'] == case_id]) + 1}"
        self._event(case_id, officer, "APPROVED", self._cases[case_id]["status"], self._cases[case_id]["status"],
                    reason, payload or {}, None, approval_id, actor_type="officer")
        self._approvals[approval_id] = self._new_events[-1]
        return approval_id

    def is_approved(self, approval_id: str | None) -> bool:
        return bool(approval_id) and approval_id in self._approvals

    def _apply(self, case_id: str, fields: dict[str, Any]) -> None:
        row = self._cases[case_id]
        attrs = json.loads(row["attrs"] or "{}")
        for key, value in fields.items():
            if key in CASE_COLUMNS and key not in ("case_id", "workflow", "attrs", "exception_codes"):
                row[key] = value
            elif key == "exception_codes":
                row[key] = _dump(sorted(set(value)))
            else:
                attrs[key] = value
        row["attrs"] = _dump(attrs)
        row["updated_at"] = self.clock.now_iso()
        self._dirty.add(case_id)

    def _event(self, case_id: str, actor: str, event_type: str, from_status: str | None, to_status: str | None,
               reason: str, payload: dict[str, Any], idem_key: str | None, approval_id: str | None = None,
               actor_type: str | None = None) -> None:
        n = self._events_existing + len(self._new_events) + 1
        self._new_events.append({
            "event_id": f"E{n:09d}", "case_id": case_id, "workflow": self.workflow, "ts": self.clock.now_iso(),
            "actor": actor, "actor_type": actor_type or ("bot" if actor in ("bot", "system") else "officer"),
            "event_type": event_type, "from_status": from_status, "to_status": to_status, "reason": reason,
            "payload": _dump(payload), "idem_key": idem_key, "approval_id": approval_id,
        })
        if idem_key:
            self._idem.add(idem_key)

    def flush(self) -> None:
        """Save the changed cases and the new events. Raises ConcurrentCaseUpdate, writing nothing, if another process changed one of
        the changed cases since this book loaded it; every other row stays as the other processes left it."""
        with self.store.lock(CASES_TABLE):
            self.store.invalidate()
            fresh = self.store.read(CASES_TABLE)
            rows = fresh.to_dict("records") if fresh is not None and not fresh.empty else []
            position = {row["case_id"]: i for i, row in enumerate(rows)}
            stale = sorted(c for c in self._dirty if c in position and _version(rows[position[c]]) != self._loaded.get(c))
            if stale:
                raise ConcurrentCaseUpdate(stale)
            if self._dirty or fresh is None:
                for case_id in (c for c in self._cases if c in self._dirty):          # in place, so the table keeps its order
                    if case_id in position:
                        rows[position[case_id]] = self._cases[case_id]
                    else:
                        rows.append(self._cases[case_id])
                combined = pd.DataFrame(rows, columns=CASE_COLUMNS)
                self.store.write(CASES_TABLE, combined)
                self._other_cases = combined[combined["workflow"] != self.workflow]
            if self._new_events:
                existing = self.store.read(EVENTS_TABLE)
                first = (len(existing) if existing is not None else 0) + 1                # numbered after what is stored now, not at load
                for i, event in enumerate(self._new_events):
                    event["event_id"] = f"E{first + i:09d}"
                self.store.append(EVENTS_TABLE, pd.DataFrame(self._new_events, columns=EVENT_COLUMNS))
                self._events_existing = first - 1 + len(self._new_events)
                self._new_events = []
            for case_id in self._dirty:
                self._loaded[case_id] = _version(self._cases[case_id])
            self._dirty.clear()

    def __enter__(self) -> "CaseBook":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.flush()


def approval_checker(store: TableStore, workflow: str):
    """A callable the simulated FMS uses to confirm an approval_id exists in the audit trail."""
    def check(approval_id: str | None) -> bool:
        if not approval_id:
            return False
        events = store.read(EVENTS_TABLE)
        if events is None or events.empty:
            return False
        hit = events[(events["workflow"] == workflow) & (events["event_type"] == "APPROVED") & (events["approval_id"] == approval_id)]
        return len(hit) > 0
    return check


def approved_ids(events: pd.DataFrame, workflow: str) -> Iterable[str]:
    return events[(events["workflow"] == workflow) & (events["event_type"] == "APPROVED")]["approval_id"]
