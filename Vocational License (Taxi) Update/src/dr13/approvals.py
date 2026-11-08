"""Local PoC approval records, using the team's case/event model.

Officer identity and verification assertions are supplied by trusted demo code.
This module is not authentication or a OneMotoring/DL verification implementation.
"""
from contextlib import contextmanager
from datetime import datetime
try:
    import fcntl
except ImportError:  # Windows: fall back to msvcrt file locking
    fcntl = None
    import msvcrt
import hashlib
import json
import os
from pathlib import Path
import tempfile
from zoneinfo import ZoneInfo

import pandas as pd

from cdg_common.cases import CaseBook, StateMachine, EVENTS_TABLE
from cdg_common.clock import Clock
from cdg_common.storage import LocalTableStore
from cdg_common.dates import parse_any
from .fms_setup import ENTITY_KEYS, LICENCES_TABLE, DRIVERS_TABLE

WORKFLOW = "dr13"
MACHINE = StateMachine("PROPOSED", {
    "PROPOSED": {"APPROVED", "REJECTED"}, "APPROVED": {"UPDATED", "REJECTED"},
}, terminal={"UPDATED", "REJECTED"})


# Preserve this import for existing approval callers and tests.
from .runtime import SingaporeClock


def now_iso() -> str:
    return SingaporeClock().now_iso()


def fingerprint(record: dict) -> str:
    normal = {k: None if pd.isna(v) else str(v) for k, v in record.items()}
    return hashlib.sha256(json.dumps(normal, sort_keys=True).encode()).hexdigest()


def licence_record(store, driver_id: str) -> dict:
    rows = store.require(LICENCES_TABLE)
    rows = rows.loc[rows["driver_id"].eq(driver_id)]
    if len(rows) != 1:
        raise ValueError("Expected exactly one FMS licence record for this driver")
    return rows.iloc[0].to_dict()


def iso_date(value) -> str:
    result = parse_any(value)
    if result is None:
        raise ValueError("A valid expiry date is required")
    return result.isoformat()


@contextmanager
def local_write_lock(store):
    if not isinstance(store, LocalTableStore):
        from .warehouse_backend import RemoteTableStore
        if not isinstance(store,RemoteTableStore):
            raise NotImplementedError("Unsupported approval storage backend")
        with store.backend.lock():
            yield
        return
    store.root.parent.mkdir(parents=True, exist_ok=True)
    with (store.root.parent / "dr13-write.lock").open("a") as handle:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
        else:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def atomic_write(store: LocalTableStore, table: str, frame: pd.DataFrame):
    """Replace a single parquet table atomically. Cross-table recovery uses the update journal."""
    if not isinstance(store, LocalTableStore):
        store.write(table,frame)
        return
    parts = table.split(".")
    path = store.root.joinpath(*parts[:-1]) / f"{parts[-1]}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix=".parquet")
    os.close(descriptor)
    try:
        frame.reset_index(drop=True).to_parquet(temporary, index=False)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def propose_vl_update(store, driver_id: str, new_expiry: str, evidence_uri: str,
                      *, vl_status: str, dl_status: str) -> str:
    """Record a proposed change from a supplied verification; never change FMS.

    Missing/invalid DL blocks approval. A proposal is not itself proof of verification.
    """
    with local_write_lock(store):
        driver = store.require(DRIVERS_TABLE)
        match = driver.loc[driver["driver_id"].eq(driver_id)]
        if len(match) != 1 or str(match.iloc[0]["Entity"]).strip().upper() not in ENTITY_KEYS:
            raise ValueError("Driver is not an in-scope FMS record")
        current = licence_record(store, driver_id)
        old, new = iso_date(current["VL_Expiry_Date"]), iso_date(new_expiry)
        if new <= old:
            raise ValueError("A renewal must extend the existing expiry")
        if not evidence_uri or not evidence_uri.strip():
            raise ValueError("An evidence reference is required")
        if vl_status.strip().upper() != "VALID":
            raise ValueError("Only a supplied VALID TDVL result can propose a renewal")
        proposal = {"driver_id": driver_id, "old_expiry": old, "new_expiry": new,
                    "expected_version": fingerprint(current), "evidence_uri": evidence_uri.strip(),
                    "vl_status": "VALID", "dl_status": dl_status.strip().upper()}
        case_id = "DR13-VL-" + hashlib.sha256(json.dumps(proposal, sort_keys=True).encode()).hexdigest()[:24]
        book = CaseBook(store, WORKFLOW, MACHINE, SingaporeClock())
        if not book.exists(case_id):
            book.open_case(case_id, driver_id, expiry_date=old, evidence_uri=evidence_uri.strip(), proposal=proposal)
            book.flush()
        return case_id


def approve_vl_update(store, case_id: str, officer: str) -> str:
    """Simulated officer decision for an exact proposal. No FMS write occurs here."""
    if not officer or not officer.strip() or officer.strip().lower() in {"bot", "system"}:
        raise ValueError("A named demo officer is required")
    with local_write_lock(store):
        book = CaseBook(store, WORKFLOW, MACHINE, SingaporeClock())
        case = book.get(case_id)
        if case is None or case["status"] != "PROPOSED":
            raise PermissionError("Case must be awaiting approval")
        proposal = case["attrs"]["proposal"]
        if proposal["dl_status"] != "VALID":
            raise PermissionError("Driving licence must be explicitly VALID before approving this update")
        if fingerprint(licence_record(store, proposal["driver_id"])) != proposal["expected_version"]:
            raise PermissionError("FMS record changed after the proposal; review a new proposal")
        approval_id = book.approve(case_id, officer.strip(), payload=proposal)
        book.transition(case_id, "APPROVED", actor=officer.strip(), idem_key=f"approved:{approval_id}")
        book.flush()
        return approval_id


def validate_approval(store, approval_id: str | None, driver_id: str, new_expiry: str) -> tuple[dict, dict]:
    events = store.read(EVENTS_TABLE)
    if not approval_id or events is None:
        raise PermissionError("An officer approval is required")
    matches = events.loc[(events["workflow"] == WORKFLOW) & (events["event_type"] == "APPROVED")
                         & (events["approval_id"] == approval_id) & (events["actor_type"] == "officer")]
    if len(matches) != 1:
        raise PermissionError("Approval is missing or ambiguous")
    event = matches.iloc[0].to_dict()
    try:
        proposal = json.loads(event["payload"])
        required = {"driver_id", "new_expiry", "old_expiry", "expected_version", "evidence_uri", "vl_status", "dl_status"}
        if not required <= proposal.keys():
            raise ValueError("Incomplete proposal")
    except (TypeError, ValueError):
        raise PermissionError("Approval does not contain a valid bound proposal") from None
    if (proposal["driver_id"] != driver_id or proposal["new_expiry"] != new_expiry
            or proposal["vl_status"] != "VALID" or proposal["dl_status"] != "VALID"
            or not proposal["evidence_uri"]):
        raise PermissionError("Approval does not authorise this driver and verified expiry change")
    book = CaseBook(store, WORKFLOW, MACHINE, SingaporeClock())
    case = book.get(event["case_id"])
    if (case is None or case["subject_key"] != driver_id or case["status"] not in {"APPROVED", "UPDATED"}
            or case["attrs"].get("proposal") != proposal):
        raise PermissionError("Approval case is not valid for this update")
    return event, proposal
