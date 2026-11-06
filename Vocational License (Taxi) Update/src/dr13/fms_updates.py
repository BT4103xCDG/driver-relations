"""Approval-gated expiry writes with a recoverable, one-row-per-operation journal."""
import hashlib

import pandas as pd

from cdg_common.adapters import FmsWriteError
from cdg_common.cases import CaseBook
from .approvals import (MACHINE, WORKFLOW, SingaporeClock, atomic_write, fingerprint,
                        iso_date, licence_record, local_write_lock, now_iso, validate_approval)
from .fms_setup import LICENCES_TABLE

UPDATE_LOG = "cdg_sim.fms_vl.update_log"
LOG_COLUMNS = ["update_id", "case_id", "driver_id", "approval_id", "officer_id", "actor",
               "old_expiry", "new_expiry", "evidence_uri", "expected_version", "result_version",
               "attempted_at", "completed_at", "outcome", "attempts", "error_code"]


def _save_log(store, log, entry):
    remaining = log.loc[log["update_id"] != entry["update_id"]]
    atomic_write(store, UPDATE_LOG, pd.concat([remaining, pd.DataFrame([entry], columns=LOG_COLUMNS)], ignore_index=True))


def _case_event(store, entry, event_type):
    book = CaseBook(store, WORKFLOW, MACHINE, SingaporeClock())
    book.record_event(entry["case_id"], event_type, actor=entry["actor"],
                      payload={"update_id": entry["update_id"], "approval_id": entry["approval_id"],
                               "old_expiry": entry["old_expiry"], "new_expiry": entry["new_expiry"]},
                      approval_id=entry["approval_id"],
                      idem_key=f"{event_type}:{entry['update_id']}:{entry['attempts'] if event_type == 'FMS_UPDATE_FAILED' else ''}")
    if event_type == "FMS_UPDATED":
        book.transition(entry["case_id"], "UPDATED", actor=entry["actor"],
                        idem_key=f"completed:{entry['update_id']}", expiry_date=entry["new_expiry"])
    book.flush()


def apply_expiry_update(store, driver_id: str, new_expiry: str, approval_id: str | None, actor="bot"):
    new = iso_date(new_expiry)
    with local_write_lock(store):
        approval, proposal = validate_approval(store, approval_id, driver_id, new)
        update_id = "UPD_" + hashlib.sha256(approval_id.encode()).hexdigest()[:24]
        log = store.read(UPDATE_LOG, default=pd.DataFrame(columns=LOG_COLUMNS))
        existing = log.loc[log["update_id"].eq(update_id)]
        if len(existing) > 1:
            raise FmsWriteError("Duplicate update journal keys; inspect the local store")
        prior = existing.iloc[0].to_dict() if len(existing) else None
        current = licence_record(store, driver_id)
        version = fingerprint(current)
        if prior and prior["outcome"] == "SUCCESS":
            if version != prior["result_version"]:
                raise PermissionError("FMS changed after this completed update; no replay was applied")
            _case_event(store, prior, "FMS_UPDATED")  # Complete missing event after an interrupted audit flush.
            return

        # Recover an interrupted write whose journal was saved but success was not yet recorded.
        if (prior and prior["outcome"] == "PENDING"
                and version == prior["result_version"]):
            prior.update(outcome="SUCCESS", completed_at=now_iso(), error_code="")
            _save_log(store, log, prior)
            _case_event(store, prior, "FMS_UPDATED")
            return
        if version != proposal["expected_version"]:
            raise PermissionError("FMS record changed since approval; a new review is required")

        timestamp = now_iso()
        licences = store.require(LICENCES_TABLE)
        target = licences["driver_id"].eq(driver_id)
        licences.loc[target, "VL_Expiry_Date"] = pd.Timestamp(new)
        licences.loc[target, "UPDATE_STATUS_FMS"] = "UPDATED"
        licences.loc[target, "UPDATE_DT_FMS"] = pd.Timestamp(timestamp).tz_localize(None)
        # Do not invent or overwrite LTA response/history or the broader case outcome.
        changed_record = licences.loc[target].iloc[0].to_dict()
        entry = {"update_id": update_id, "case_id": approval["case_id"], "driver_id": driver_id,
                 "approval_id": approval_id, "officer_id": approval["actor"], "actor": actor,
                 "old_expiry": proposal["old_expiry"], "new_expiry": new,
                 "evidence_uri": proposal["evidence_uri"], "expected_version": proposal["expected_version"],
                 "result_version": fingerprint(changed_record), "attempted_at": timestamp,
                 "completed_at": "", "outcome": "PENDING",
                 "attempts": int(prior["attempts"]) + 1 if prior else 1, "error_code": ""}
        # Journal + start event must be durable BEFORE replacing the licence table.
        _save_log(store, log, entry)
        _case_event(store, entry, "FMS_UPDATE_STARTED")
        try:
            atomic_write(store, LICENCES_TABLE, licences)
        except Exception as error:
            entry.update(outcome="FAILED", completed_at=now_iso(), error_code=type(error).__name__)
            _save_log(store, log, entry)
            _case_event(store, entry, "FMS_UPDATE_FAILED")
            raise FmsWriteError("Local FMS write failed; the expiry table was not replaced") from error
        try:
            entry.update(outcome="SUCCESS", completed_at=now_iso())
            _save_log(store, log, entry)
            _case_event(store, entry, "FMS_UPDATED")
        except Exception as error:
            raise FmsWriteError("Expiry was written but audit completion was interrupted; retry the same approved request") from error
