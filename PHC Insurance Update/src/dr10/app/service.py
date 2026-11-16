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
from .case_status import describe

QUEUE_STATES = (states.AUTO_VERIFIED, states.NEEDS_REVIEW, states.RESUBMISSION_REQUESTED, states.ESCALATED, states.INTERIM_COVER, states.DOC_RECEIVED)
PRIORITY = {states.ESCALATED: 0, states.NEEDS_REVIEW: 1, states.AUTO_VERIFIED: 2, states.DOC_RECEIVED: 3, states.INTERIM_COVER: 4, states.RESUBMISSION_REQUESTED: 5}
SHOWN_FIELDS = {"vehicle_no": "Vehicle", "policy_holder": "Policy holder", "end": "Expiry", "start": "Effective", "insurer": "Insurer", "policy_no": "Policy no.",
                "issue": "Issued"}
EDITABLE_KEYS = {"end": "end", "start": "start", "insurer": "insurer", "policy_no": "policy_no", "policy_holder": "policy_holder"}
CHECK_COLUMNS = ["rule_id", "name", "status", "severity", "reason", "detail"]
#: the case lists (every case is on exactly one; Replaced cases on none) and the Show filter, which adds All
VIEWS = ("In progress", "Expired", "Closed", "All")
CASE_COLUMNS = ["Vehicle", "Driver", "Status", "Insurance", "Next action", "New cover from document", "Last updated", "Case"]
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
    def __init__(self, ctx: Context, officer_id: str, read_only: bool = False):
        """read_only: the app shows a past day (the demo's day picker): it can be looked at, not changed."""
        self.ctx, self.officer, self.read_only = ctx, officer_id, read_only

    def _writable(self) -> None:
        if self.read_only:
            raise officer.ActionError("This is a past day: it can be viewed, not changed. Go to today to act on cases.")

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

    def refresh(self) -> None:
        """Read everything again on the next call (another officer or the daily run may have changed it)."""
        invalidate = getattr(self.ctx.store, "invalidate", None)
        if invalidate:
            invalidate()

    def statuses(self) -> dict[str, Any]:
        """Stage, flags and reason of every case, by case id (one read of the cases, events and reminder drafts)."""
        book = self.ctx.casebook()
        events = book.events_frame()
        by_case = {cid: frame for cid, frame in events.groupby("case_id")} if len(events) else {}
        drafts: dict[str, list[dict[str, Any]]] = {}
        for draft in reminders.pending_reminder_drafts(events):
            drafts.setdefault(draft["case_id"], []).append(draft)
        return {c["case_id"]: describe(c, by_case.get(c["case_id"]), drafts.get(c["case_id"], []), self.ctx.run_date, self.ctx.config)
                for c in book.all()}

    def cases(self, view: str = "All", text: str | None = None, statuses: list[str] | None = None, known: dict[str, Any] | None = None) -> pd.DataFrame:
        """The officer's case lists: one row per case with Status, Insurance and Next action in plain words. The `List` column says which
        list holds the case (In progress, Expired, Closed, or Replaced); cases with something to do come first, then the soonest expiry.
        filter_cases narrows a list the page already has without reading everything again. `known`: statuses() already worked out."""
        status = known if known is not None else self.statuses()
        rows = []
        for case in self.ctx.casebook().all():
            now = status[case["case_id"]]
            a = case["attrs"]
            waiting = now.next_action.startswith(("None", "Wait"))
            rows.append({"Vehicle": case["subject_key"], "Driver": a.get("driver_name"), "Status": now.status, "Insurance": now.insurance,
                         "Next action": now.next_action, "New cover from document": _date(a.get("proposed_end")),
                         "Last updated": _when(case.get("updated_at")), "Case": case["case_id"], "List": now.list,
                         "_later": waiting, "_days": case.get("days_to_expiry")})
        out = pd.DataFrame(rows, columns=CASE_COLUMNS + ["List", "_later", "_days"])
        out = out.sort_values(["_later", "_days"], na_position="first").drop(columns=["_later", "_days"])
        return filter_cases(out.reset_index(drop=True), view, text, statuses)

    def history(self, case_id: str) -> pd.DataFrame:
        """The case's history in plain words, newest first: When, Who, What happened, Status change, Details."""
        words = self.ctx.config.get("wording", {}) or {}
        labels, stages = words.get("events", {}), {**words.get("stages", {}), states.ESCALATED: "On call list"}
        reasons = {code: entry.get("label") or code for code, entry in self.ctx.config.reasons().items()}
        frame = self.ctx.casebook().events_frame()
        frame = frame[frame["case_id"] == case_id].sort_values(["ts", "event_id"])
        rows = []
        for e in frame.to_dict("records"):
            kind, start, end = e["event_type"], e.get("from_status"), e.get("to_status")
            if kind == "STATUS_CHANGE" and end == states.ESCALATED:
                continue                                                # the "Added to call list" row just before says it
            before, after = stages.get(start, ""), stages.get(end, "")
            change = "" if start == end or before == after else (f"{before} → {after}" if before else after)
            what = labels.get(kind, kind.replace("_", " ").capitalize())
            if kind == "STATUS_CHANGE":
                what = ("Taken off call list" if start == states.ESCALATED else "Case closed" if end == states.CLOSED
                        else "Replaced by a newer case" if end == states.SUPERSEDED else what)
            detail = e.get("reason") or ""
            parts = [p.strip() for p in detail.split(",")]
            if detail and all(p in reasons for p in parts):              # check results are stored as reason codes
                detail = "; ".join(reasons[p] for p in parts)
            who = "System" if e.get("actor") in ("bot", "system", None) else e["actor"]
            rows.append({"When": _when(e.get("ts")), "Who": who, "What happened": what, "Status change": change, "Details": detail})
        return pd.DataFrame(rows[::-1], columns=["When", "Who", "What happened", "Status change", "Details"])     # newest first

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
                           markdown=(local_file(uri).read_text(encoding="utf-8") if local_file(uri) else None), llm_answer=ex.llm_answer,
                           end_candidates=list(ex.end_candidates))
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
        self._writable()
        with _friendly_clash():
            return officer.approve(self.ctx, case_id, self.officer, edits)

    def bulk_approve(self, case_ids: list[str]) -> dict[str, Any]:
        self._writable()
        return officer.bulk_approve(self.ctx, case_ids, self.officer)

    def resubmission_draft(self, case_id: str, reasons: list[str]) -> dict[str, str]:
        """The email the driver would get, for the officer to send as it is or edit first."""
        from ..validate_insurance.responses import draft_resubmission
        return draft_resubmission(self.ctx, self.ctx.casebook().get(case_id), reasons)

    def request_resubmission(self, case_id: str, reasons: list[str], note: str = "", message: dict[str, str] | None = None) -> dict[str, Any]:
        self._writable()
        with _friendly_clash():
            return officer.request_resubmission(self.ctx, case_id, self.officer, reasons, note, message)

    def bulk_deassociate(self, case_ids: list[str]) -> dict[str, Any]:
        self._writable()
        return officer.deassociate(self.ctx, case_ids, self.officer)

    def done_today(self) -> set[str]:
        """Cases an officer acted on today (approved, sent back, called, removed, edited, or marked done): ticked on the lists until tomorrow."""
        events = self.ctx.casebook().events_frame()
        if events.empty:
            return set()
        today = events["ts"].astype(str).str[:10] == self.ctx.run_date.isoformat()
        return set(events.loc[today & (events["actor_type"] == "officer"), "case_id"])

    def add_remark(self, case_id: str, text: str) -> None:
        """An officer's free-text remark on the case, kept in its history."""
        self._writable()
        text = (text or "").strip()
        if not text:
            raise officer.ActionError("Write the remark first.")
        book = self.ctx.casebook()
        book.record_event(case_id, "OFFICER_REMARK", actor=self.officer, reason=text[:1000])
        with _friendly_clash():
            book.flush()

    def remarks(self, case_id: str) -> list[dict[str, str]]:
        """The case's remarks, newest first: when, who, text."""
        events = self.ctx.casebook().events_frame()
        mine = events[(events["case_id"] == case_id) & (events["event_type"] == "OFFICER_REMARK")].sort_values(["ts", "event_id"], ascending=False)
        return [{"when": _when(r.ts), "who": r.actor, "text": r.reason} for r in mine.itertuples()]

    def mark_done(self, case_id: str, note: str = "") -> None:
        """The officer did today's next action outside the app (or decided nothing more is needed today)."""
        self._writable()
        book = self.ctx.casebook()
        book.record_event(case_id, "OFFICER_MARKED_DONE", actor=self.officer, reason=note or "marked done for today",
                          idem_key=f"done:{case_id}:{self.ctx.run_date}:{self.officer}")
        book.flush()

    def record_call(self, case_id: str, outcome: str, note: str = "") -> dict[str, Any]:
        self._writable()
        from ..calls import record_call
        with _friendly_clash():
            return record_call(self.ctx, case_id, self.officer, outcome, note)

    def escalate(self, case_id: str, note: str = "") -> None:
        self._writable()
        with _friendly_clash():
            officer.escalate(self.ctx, case_id, self.officer, note)

    def driver_logged_out(self, case_id: str) -> str | None:
        """The officer called the driver, who has now logged out of the Driver App: the de-association is tried again.
        Returns the vehicle's FMS status afterwards."""
        self._writable()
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
        """Driver emails no case was found for, with the vehicle number read from the document (when there is one) and the open case for it."""
        columns = ["doc_key", "from_addr", "subject", "received_ts", "filename", "body_snippet", "vehicle_read", "suggested_case"]
        docs = self.ctx.store.read(BRONZE_DOCS)
        routes = self.ctx.store.read(ROUTES)
        if docs is None or routes is None:
            return pd.DataFrame(columns=columns)
        keys = set(routes.loc[routes["route"] == "UNMATCHED", "doc_key"]) | set(docs.loc[docs["status"] == "UNMATCHED", "doc_key"])
        keys -= set(docs.loc[docs["status"].isin(["DISMISSED", "LINKED_NOTE"]) | docs["matched_case_id"].notna(), "doc_key"])
        out = docs[docs["doc_key"].isin(keys)][columns[:6]].reset_index(drop=True)
        silver = self.ctx.store.read(SILVER)
        read = dict(zip(silver["doc_key"], silver["vehicle_no"])) if silver is not None and "vehicle_no" in silver else {}
        open_cases = {c["subject_key"]: c["case_id"] for c in self.ctx.casebook().all() if c["status"] in states.OPEN_STATES}
        out["vehicle_read"] = out["doc_key"].map(lambda k: read.get(k) if isinstance(read.get(k), str) else None)
        out["suggested_case"] = out["vehicle_read"].map(lambda v: open_cases.get(v) if v else None)
        return out

    def dismiss_unmatched(self, doc_key: str, reason: str) -> None:
        """Not insurance, spam, a duplicate ...: the email leaves the Unmatched list with the officer's reason recorded on it."""
        self._writable()
        store = self.ctx.store
        docs = store.read(BRONZE_DOCS)
        hit = docs["doc_key"] == doc_key
        docs.loc[hit, "status"] = "DISMISSED"
        docs["dismissed"] = docs.get("dismissed", pd.Series(index=docs.index, dtype=object))
        docs.loc[hit, "dismissed"] = f"{reason} (by {self.officer}, {self.ctx.clock.now_iso()[:16]})"
        store.write(BRONZE_DOCS, docs)
        routes = store.read(ROUTES)
        store.write(ROUTES, routes[routes["doc_key"] != doc_key])

    def open_case_for_unmatched(self, doc_key: str) -> dict[str, Any]:
        """The document names a vehicle that has no case yet (a renewal sent early): open that vehicle's case, then process the document."""
        self._writable()
        from ..ingestion.cases import open_early_renewal_case
        row = self.unmatched().set_index("doc_key").loc[doc_key]
        if not row["vehicle_read"]:
            raise officer.ActionError("No vehicle number could be read from this document: choose the case yourself, or dismiss it.")
        book = self.ctx.casebook()
        case_id = open_early_renewal_case(self.ctx, book, row["vehicle_read"], any_window=True)
        if case_id is None:
            raise officer.ActionError(f"No case can be opened for {row['vehicle_read']}: FMS has no current insurance for it.")
        with _friendly_clash():
            book.flush()
        return {"case_id": case_id, **self.link_unmatched(doc_key, case_id)}

    def link_unmatched(self, doc_key: str, case_id: str) -> dict[str, int]:
        """An officer says which case an unmatched email belongs to. A document is then checked and routed like any other; an email with no
        attachment is filed in the case's history as a note (nothing to check, the status stays)."""
        self._writable()
        from ..validate_insurance.main import route_pending
        store = self.ctx.store
        docs = store.read(BRONZE_DOCS)
        row = docs[docs["doc_key"] == doc_key].iloc[0]
        if not isinstance(row["file_uri"], str) or not row["file_uri"]:
            docs.loc[docs["doc_key"] == doc_key, ["matched_case_id", "match_method", "status"]] = [case_id, f"officer:{self.officer}", "LINKED_NOTE"]
            store.write(BRONZE_DOCS, docs)
            book = self.ctx.casebook()
            book.record_event(case_id, "DRIVER_EMAIL_LINKED", actor=self.officer,
                              reason=f"Email from {row['from_addr']}: {str(row['body_snippet'] or row['subject'])[:300]}", idem_key=f"note:{doc_key}")
            with _friendly_clash():
                book.flush()
            return {"routed": 0, "note": 1}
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
        self._writable()
        return reminders.send_reminder(self.ctx, self.officer, draft_id)

    def update_reminder_draft(self, draft_id: str, edits: dict[str, str]) -> dict[str, Any]:
        """Save reminder message and identification edits as this officer."""
        self._writable()
        return reminders.update_reminder_draft(self.ctx, self.officer, draft_id, edits)

    def send_all_reminders(self, draft_ids: set[str] | None = None) -> dict[str, Any]:
        """Send eligible reminder drafts; drafts with unresolved issues are skipped."""
        self._writable()
        return reminders.send_all_reminders(self.ctx, self.officer, draft_ids)

    def automatic_reminders_enabled(self) -> bool:
        return reminders.automatic_reminders_enabled(self.ctx)

    def set_automatic_reminders(self, enabled: bool) -> dict[str, Any] | None:
        """Persist automatic sending; enabling it immediately sends eligible pending drafts."""
        self._writable()
        was_enabled = reminders.set_automatic_reminders(self.ctx, enabled, self.officer)
        if enabled and not was_enabled:
            return reminders.send_all_reminders(self.ctx, "system")
        return None


def filter_cases(cases: pd.DataFrame, view: str = "All", text: str | None = None, statuses: list[str] | None = None) -> pd.DataFrame:
    """Narrow a case list: `view` one of VIEWS (or "Replaced"), `text` part of the vehicle, driver or case id, `statuses` to keep."""
    out = cases if view == "All" else cases[cases["List"] == view]
    if text:
        t = text.strip().upper()
        out = out[out["Vehicle"].str.upper().str.contains(t, regex=False) | out["Driver"].fillna("").str.upper().str.contains(t, regex=False)
                  | out["Case"].str.upper().str.contains(t, regex=False)]
    if statuses:
        out = out[out["Status"].isin(statuses)]
    return out.reset_index(drop=True)


def _date(iso: Any) -> str:
    when = pd.Timestamp(iso) if iso else None
    return f"{when.day} {when:%b %Y}" if when is not None and not pd.isna(when) else ""


def _when(ts: Any) -> str:
    """2026-10-25T09:00 as "25 Oct 2026, 09:00" (the date alone when there is no time)."""
    try:
        stamp = pd.Timestamp(ts)
    except (TypeError, ValueError):
        return str(ts or "")
    if pd.isna(stamp):
        return ""
    return f"{stamp.day} {stamp:%b %Y, %H:%M}" if len(str(ts)) > 10 else f"{stamp.day} {stamp:%b %Y}"


def trace_fields(fields: list[FieldView], markdown: str | None) -> pd.DataFrame:
    """For each field: what the AI answered, whether that is written in the OCR text, and the closest OCR text when it is not, so an
    officer can see where a mismatch comes from (an OCR misread such as SF825520 for SFB2552D, or an AI mistake)."""
    from rapidfuzz import fuzz

    from ..ocr_extraction.patterns import find_dates
    text = markdown or ""
    printed = [(d, text[a:b]) for d, a, b in find_dates(text)]
    rows = []
    for f in fields:
        if f.value in (None, ""):
            rows.append({"Field": f.label, "AI's answer": "", "In OCR text": "Not found by the AI", "Closest OCR text": ""})
            continue
        if f.name in ("start", "end", "issue"):
            wanted = pd.Timestamp(f.value).date() if f.value else None
            same = [raw for d, raw in printed if d == wanted]
            closest = same[0] if same else ("Dates printed: " + ", ".join(raw for _, raw in printed) if printed else "No dates in the OCR text")
        elif f.grounded:
            closest = "As written"
        elif text:
            hit = fuzz.partial_ratio_alignment(str(f.value).upper(), text.upper())
            closest = f"{text[hit.dest_start:hit.dest_end]!r} ({hit.score:.0f}% similar)" if hit and hit.score >= 50 else "Nothing similar"
        else:
            closest = "OCR text not available"
        rows.append({"Field": f.label, "AI's answer": str(f.value), "In OCR text": "Yes" if f.grounded else "No", "Closest OCR text": closest})
    return pd.DataFrame(rows, columns=["Field", "AI's answer", "In OCR text", "Closest OCR text"])

