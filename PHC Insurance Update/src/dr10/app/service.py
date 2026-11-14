"""INS-10: everything the officer review app does, as plain functions (so it is testable without a browser)."""
from __future__ import annotations

import io
import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from cdg_common.buckets import DISPLAY_NAME as BUCKET_COLUMN
from cdg_common.cases import ConcurrentCaseUpdate
from cdg_common.storage import StoreBusy

from .. import states
from ..actions import main as officer
from ..context import Context
from ..ingestion import reminders
from ..ocr_extraction.fields import extraction_from_json
from ..ingestion.mail_ingest import BRONZE_DOCS
from ..validate_insurance.main import CHECKS, ROUTES
from ..ocr_extraction.main import SILVER

QUEUE_STATES = (states.AUTO_VERIFIED, states.NEEDS_REVIEW, states.RESUBMISSION_REQUESTED, states.ESCALATED, states.INTERIM_COVER, states.DOC_RECEIVED)
PRIORITY = {states.ESCALATED: 0, states.NEEDS_REVIEW: 1, states.AUTO_VERIFIED: 2, states.DOC_RECEIVED: 3, states.INTERIM_COVER: 4, states.RESUBMISSION_REQUESTED: 5}
SHOWN_FIELDS = {"vehicle_no": "Vehicle", "policy_holder": "Policy holder", "end": "Expiry", "start": "Effective", "insurer": "Insurer", "policy_no": "Policy no."}
EDITABLE_KEYS = {"end": "end", "start": "start", "insurer": "insurer", "policy_no": "policy_no", "policy_holder": "policy_holder"}
CHECK_COLUMNS = ["rule_id", "name", "status", "severity", "reason", "detail"]
FMS_ASSIGNMENT = {"DUE": "due for removal", "DEASSOCIATED": "de-associated", "PENDING_LOGOUT": "logged in: call driver", "HELD": "kept: cover note"}        # the queue's FMS column (Day 0)


@dataclass
class FieldView:
    name: str
    label: str
    value: Any
    grounded: bool | None       # is the value literally written in the document text? None = nothing extracted
    editable_key: str | None = None


@dataclass
class CaseDetail:
    case: dict[str, Any]
    history: pd.DataFrame
    fields: list[FieldView]
    rules: pd.DataFrame            # one row per check, in order: rule_id, name, status, severity, reason, detail
    summary: str
    hard_failed: int
    soft_failed: int
    fms_policy: dict[str, Any] | None
    report_row: dict[str, Any]
    document: Path | None
    reasons: list[str] = field(default_factory=list)
    reading: dict[str, Any] = field(default_factory=dict)      # how the document was read: engine, ocr_conf, doc_type, flags, note, markdown (what the LLM saw)


def local_file(uri: str | None) -> Path | None:
    """A readable local path for a stored file. The jobs keep documents and OCR markdown on a Unity Catalog volume; a Databricks App cannot open
    /Volumes paths as files, so those are downloaded through the Files API (the app's identity needs READ VOLUME) and cached in the temp folder."""
    if not isinstance(uri, str) or not uri:
        return None
    path = Path(uri)
    if path.exists():
        return path
    if not uri.startswith("/Volumes/"):
        return None
    import tempfile
    target = Path(tempfile.gettempdir()) / "cdg_volume_files" / uri.lstrip("/")
    if target.exists():
        return target
    try:
        from databricks.sdk import WorkspaceClient
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(WorkspaceClient().files.download(uri).contents.read())
        return target
    except Exception:                                               # noqa: BLE001  (no access / file gone: the page says "no document on file")
        return None


@contextmanager
def _friendly_clash():
    """Turn a write clash into the officer-facing ActionError the app already shows."""
    try:
        yield
    except ConcurrentCaseUpdate as err:
        raise officer.ActionError(f"Someone else changed {', '.join(err.case_ids)} a moment ago, so nothing was saved. "
                                  "Reload the page and try again.") from err
    except StoreBusy as err:
        raise officer.ActionError("The system is saving another change right now, so nothing was saved. Try again in a few seconds.") from err


class ReviewService:
    def __init__(self, ctx: Context, officer_id: str):
        self.ctx, self.officer = ctx, officer_id

    # ---- queue ---------------------------------------------------------------------------------------------------------------------------------
    def queue(self, statuses: list[str] | None = None, bucket: str | None = None, insurer: str | None = None, reason: str | None = None,
              text: str | None = None) -> pd.DataFrame:
        cases = self.ctx.casebook().to_frame()
        cases = cases[cases["status"].isin(statuses or QUEUE_STATES)]
        if cases.empty:
            return pd.DataFrame(columns=["case_id", "VEH_REGN", "DRV_NM", "status", BUCKET_COLUMN, "days_to_expiry", "FMS", "reasons", "insurer", "proposed_end", "updated_at"])
        attrs = cases["attrs"].map(lambda a: json.loads(a) if isinstance(a, str) and a else {})
        out = pd.DataFrame({
            "case_id": cases["case_id"], "VEH_REGN": cases["subject_key"], "DRV_NM": attrs.map(lambda a: a.get("driver_name")), "status": cases["status"],
            BUCKET_COLUMN: cases["bucket"], "days_to_expiry": cases["days_to_expiry"], "FMS": attrs.map(lambda a: FMS_ASSIGNMENT.get(a.get("fms_assignment"), "")),
            "reasons": attrs.map(lambda a: ",".join(a.get("reasons", []))),
            "insurer": attrs.map(lambda a: a.get("insurer")), "proposed_end": attrs.map(lambda a: a.get("proposed_end")),
            "updated_at": cases["updated_at"]})
        if bucket:
            out = out[out[BUCKET_COLUMN] == bucket]
        if insurer:
            out = out[out["insurer"].fillna("").str.upper() == insurer.upper()]
        if reason:
            out = out[out["reasons"].str.contains(reason, na=False)]
        if text:
            t = text.upper()
            out = out[out["VEH_REGN"].str.upper().str.contains(t) | out["DRV_NM"].fillna("").str.upper().str.contains(t)]
        out = out.assign(_rank=out["status"].map(PRIORITY)).sort_values(["_rank", "days_to_expiry"], na_position="last").drop(columns="_rank")
        return out.reset_index(drop=True)

    def counts(self) -> dict[str, int]:
        return self.queue()["status"].value_counts().to_dict()

    # ---- one case --------------------------------------------------------------------------------------------------------------------------------------
    def detail(self, case_id: str) -> CaseDetail:
        book = self.ctx.casebook()
        case = book.get(case_id)
        if case is None:
            raise KeyError(case_id)
        history = book.events_frame()
        history = history[history["case_id"] == case_id][["ts", "actor", "event_type", "from_status", "to_status", "reason"]].reset_index(drop=True)
        fields, rules, reading = [], pd.DataFrame(columns=CHECK_COLUMNS), {}
        doc_key = case["attrs"].get("doc_key")
        silver = self.ctx.store.read(SILVER)
        if silver is not None and doc_key and (silver["doc_key"] == doc_key).any():
            ex = extraction_from_json(silver[silver["doc_key"] == doc_key].iloc[0]["extraction_json"])
            for name, label in SHOWN_FIELDS.items():
                value = ex.value(name)
                fields.append(FieldView(name, label, value, ex.grounded.get(name) if value is not None else None, EDITABLE_KEYS.get(name)))
            uri = ex.markdown_uri
            reading = dict(engine=ex.engine, ocr_conf=ex.ocr_conf, doc_type=ex.doc_type, flags=list(ex.flags), note=ex.note,
                           markdown=(local_file(uri).read_text(encoding="utf-8") if local_file(uri) else None))
            checks = self.ctx.store.read(CHECKS)
            if checks is not None:
                rules = checks[checks["doc_key"] == doc_key][CHECK_COLUMNS].reset_index(drop=True)
        document = case.get("evidence_uri")
        return CaseDetail(case=case, history=history, fields=fields, rules=rules, summary=case["attrs"].get("summary") or "", hard_failed=int(case["attrs"].get("hard_failed") or 0),
                          soft_failed=int(case["attrs"].get("soft_failed") or 0), fms_policy=self.ctx.fms.get_policy(case["subject_key"]),
                          report_row={"DRV_NM": case["attrs"].get("driver_name"), "VEH_REGN": case["subject_key"], "INS_EFFECTIVE": (self.ctx.fms.get_policy(case["subject_key"]) or {}).get("INS_EFFECTIVE"),
                                      "INS_EXPIRY": case["expiry_date"]},
                          document=local_file(document),
                          reasons=case["attrs"].get("reasons", []), reading=reading)

    def preview(self, case_id: str, page: int = 0, width: int = 900) -> bytes | None:
        """First page of the case's document as a PNG for the review screen."""
        document = self.detail(case_id).document
        if document is None:
            return None
        from PIL import Image
        if document.suffix.lower() == ".pdf":
            import pdfplumber
            with pdfplumber.open(document) as pdf:
                img = pdf.pages[min(page, len(pdf.pages) - 1)].to_image(resolution=110).original
        else:
            img = Image.open(document)
        img = img.convert("RGB")
        img.thumbnail((width, width * 2))
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()

    # ---- health -----------------------------------------------------------------------------------------------------------------------------------------------
    def health(self) -> list[str]:
        """What an officer should know is waiting or paused, as sentences for a banner (empty when all is well)."""
        notes = []
        docs = self.ctx.store.read(BRONZE_DOCS)
        waiting = 0 if docs is None or docs.empty else int((~docs["extracted"].astype(bool)).sum())
        available = getattr(self.ctx.llm, "available", False)                 # a method on the real client, a flag on the stand-ins
        if waiting and not (available() if callable(available) else available):
            notes.append(f"{waiting} document(s) are waiting to be read: the language model is not reachable or today's budget is used up. "
                         "They are read automatically once it is back.")
        elif waiting:
            notes.append(f"{waiting} document(s) arrived since the last run and are read at the next daily run.")
        stuck = [c["case_id"] for c in self.ctx.casebook().all() if c["attrs"].get("pending_approval")]
        if stuck:
            notes.append(f"{len(stuck)} approval(s) stopped part-way ({', '.join(stuck[:3])}{'…' if len(stuck) > 3 else ''}). "
                         "Approve again, or the next daily run finishes them: nothing is approved or emailed twice.")
        return notes

    # ---- actions (all recorded under the officer's id) ------------------------------------------------------------------------------------------------------
    def approve(self, case_id: str, edits: dict[str, Any] | None = None) -> dict[str, Any]:
        with _friendly_clash():
            return officer.approve(self.ctx, case_id, self.officer, edits)

    def bulk_approve(self, case_ids: list[str]) -> dict[str, Any]:
        return officer.bulk_approve(self.ctx, case_ids, self.officer)

    def request_resubmission(self, case_id: str, reasons: list[str], note: str = "") -> dict[str, Any]:
        with _friendly_clash():
            return officer.request_resubmission(self.ctx, case_id, self.officer, reasons, note)

    def bulk_deassociate(self, case_ids: list[str]) -> dict[str, Any]:
        return officer.deassociate(self.ctx, case_ids, self.officer)

    def escalate(self, case_id: str, note: str = "") -> None:
        with _friendly_clash():
            officer.escalate(self.ctx, case_id, self.officer, note)

    def driver_logged_out(self, case_id: str) -> str | None:
        """The officer called the driver, who has now logged out of the Driver App: the de-association is tried again.
        Returns the vehicle's FMS status afterwards."""
        book = self.ctx.casebook()
        veh = book.get(case_id)["subject_key"]
        book.record_event(case_id, "DRIVER_LOGGED_OUT", actor=self.officer, reason="driver logged out of the Driver App after a call")
        book.flush()
        logout = getattr(self.ctx.fms, "simulate_driver_logout", None)           # only the simulated FMS: a real driver logs out on their own phone
        if logout:
            logout(veh)
        self.bulk_deassociate([case_id])
        return (self.ctx.fms.get_assignment(veh) or {}).get("status")

    # ---- unmatched mail ------------------------------------------------------------------------------------------------------------------------------------------
    def unmatched(self) -> pd.DataFrame:
        docs = self.ctx.store.read(BRONZE_DOCS)
        routes = self.ctx.store.read(ROUTES)
        if docs is None or routes is None:
            return pd.DataFrame(columns=["doc_key", "from_addr", "subject", "received_ts", "filename"])
        keys = set(routes.loc[routes["route"] == "UNMATCHED", "doc_key"]) | set(docs.loc[docs["status"] == "UNMATCHED", "doc_key"])
        return docs[docs["doc_key"].isin(keys)][["doc_key", "from_addr", "subject", "received_ts", "filename", "body_snippet"]].reset_index(drop=True)

    def link_unmatched(self, doc_key: str, case_id: str) -> dict[str, int]:
        """An officer says which case an unmatched email belongs to; the document is then validated and routed like any other."""
        from ..validate_insurance.main import route_pending
        store = self.ctx.store
        docs = store.read(BRONZE_DOCS)
        docs.loc[docs["doc_key"] == doc_key, ["matched_case_id", "match_method"]] = [case_id, f"officer:{self.officer}"]
        store.write(BRONZE_DOCS, docs)
        routes = store.read(ROUTES)
        store.write(ROUTES, routes[routes["doc_key"] != doc_key])
        book = self.ctx.casebook()
        book.transition(case_id, states.DOC_RECEIVED, actor=self.officer, reason=f"linked {doc_key}", event_type="DOC_RECEIVED", idem_key=f"link:{doc_key}")
        with _friendly_clash():
            book.flush()
        return route_pending(self.ctx)

    # ---- reminder drafts --------------------------------------------------------------------------------------------------------------------------------
    def reminder_drafts(self) -> list[dict[str, Any]]:
        """Pending reminder drafts, enriched with current case eligibility for the app."""
        book = self.ctx.casebook()
        cases = {case["case_id"]: case for case in book.all()}
        drafts = reminders.pending_reminder_drafts(book.events_frame())
        for draft in drafts:
            case = cases.get(draft["case_id"])
            draft["status"] = case["status"] if case else None
            draft["can_send"] = reminders.can_send_reminder(draft, case, self.ctx.run_date)
        return drafts

    def send_reminder(self, draft_id: str) -> dict[str, Any]:
        """Send a reviewed reminder draft as this officer."""
        return reminders.send_reminder(self.ctx, self.officer, draft_id)

    def update_reminder_draft(self, draft_id: str, edits: dict[str, str]) -> dict[str, Any]:
        """Save reminder message and identification edits as this officer."""
        return reminders.update_reminder_draft(self.ctx, self.officer, draft_id, edits)

    def send_all_reminders(self, draft_ids: set[str] | None = None) -> dict[str, Any]:
        """Send eligible reminder drafts; drafts with unresolved issues are skipped."""
        return reminders.send_all_reminders(self.ctx, self.officer, draft_ids)

    def automatic_reminders_enabled(self) -> bool:
        return reminders.automatic_reminders_enabled(self.ctx)

    def set_automatic_reminders(self, enabled: bool) -> dict[str, Any] | None:
        """Persist automatic sending; enabling it immediately sends eligible pending drafts."""
        was_enabled = reminders.set_automatic_reminders(self.ctx, enabled, self.officer)
        if enabled and not was_enabled:
            return reminders.send_all_reminders(self.ctx, "system")
        return None
