"""Small builders for hand-crafted test worlds (as opposed to the random synthetic fleet)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from cdg_common import vehicle
from dr10.ingestion import reminders
from dr10.ingestion.main import run_fms_query


def make_plate(n: int) -> str:
    return vehicle.generate_fake(__import__("random").Random(n))


def load_vehicles(ctx, rows: list[dict]) -> list[str]:
    """rows: veh, name, email, mobile, expiry (ISO or None), insurer, logged_in (Driver App) optional. Returns the plates."""
    drivers, vehicles, policies = [], [], []
    for i, r in enumerate(rows, start=1):
        drivers.append({"driver_id": f"T{i:03d}", "DRV_NM": r.get("name", f"DRIVER {i}"), "DRV_IC_N": "S1234567D",
                        "MOBILE1_N": r.get("mobile", f"9000{i:04d}"), "EMAIL": r.get("email", f"driver{i}@example.com")})
        vehicles.append({"VEH_REGN": r["veh"], "fleet_type": "PHC", "current_driver_id": f"T{i:03d}", "app_logged_in": int(r.get("logged_in", False))})
        if r.get("expiry"):
            end = pd.Timestamp(r["expiry"])
            policies.append({"VEH_REGN": r["veh"], "insurer": r.get("insurer", "ETIQA"), "policy_no": r.get("policy_no", f"OLD-{i}"),
                             "policy_holder": r.get("holder", r.get("name", f"DRIVER {i}")),
                             "INS_EFFECTIVE": (end - pd.DateOffset(years=1)).date().isoformat(), "INS_EXPIRY": r["expiry"],
                             "doc_type": "COI", "interim_flag": 0, "updated_at": "2025-01-01T00:00:00"})
    ctx.fms.load_fleet(pd.DataFrame(drivers), pd.DataFrame(vehicles),
                       pd.DataFrame(policies, columns=["VEH_REGN", "insurer", "policy_no", "policy_holder", "INS_EFFECTIVE", "INS_EXPIRY", "doc_type", "interim_flag", "updated_at"]))
    return [r["veh"] for r in rows]


def run_day(ctx, date: str, window: int = 120) -> dict:
    """One simulated morning: the FMS query opens/refreshes cases and creates reminder drafts."""
    ctx.clock.set_date(pd.Timestamp(date).date())
    ctx.config.tables["thresholds"].loc[ctx.config.tables["thresholds"]["name"] == "report_window_days", "value"] = str(window)
    run_fms_query(ctx)
    return reminders.run_reminders(ctx)


def sent_to(ctx, address: str) -> list:
    return [m for m in ctx.mailbox.outbox() if address in m.to_addrs]


# ---- documents: injected as already-read rows (no document generator exists; real files are only the nine test-pack documents) --------------------
EVIDENCE = Path(__file__).resolve().parents[1] / "Data" / "Mock PHC Insurance Test Pack" / "document_001.pdf"       # any real PDF: the file officers see and FMS keeps
_N = {"n": 0}


@dataclass
class Doc:
    """What a document says (what a perfect reader returns for it)."""
    record: dict
    ungrounded: tuple = ()
    flags: tuple = ()


def coi_pdf(veh: str, holder: str, start: str | None, end: str | None, policy_no: str = "HA-PHV-2026-100", insurer: str = "HARBOURLIGHT ASSURANCE",
            kind: str = "COI", issue: str | None = None, ungrounded: tuple = (), flags: tuple = (), extra_end: str | None = None, **_ignored) -> Doc:
    return Doc(record(veh, holder, start, end, insurer, policy_no, "COVER_LETTER" if kind == "COVER_NOTE" else "COI", issue or "2026-10-20", extra_end=extra_end),
               ungrounded, flags)


def deliver_doc(ctx, veh: str, doc: Doc, case_id: str | None = None, email: str | None = None, ts: str = "2026-10-25T09:00:00", n: int = 1) -> None:
    """The driver's document arrives already read: one row in inbound_docs, one in extractions (the next route_pending decides)."""
    from dr10 import states
    from dr10.ocr_extraction.fields import Extraction
    from dr10.ocr_extraction.main import SILVER, to_row
    from dr10.ingestion.mail_ingest import BRONZE_DOCS, COLUMNS
    _N["n"] += 1
    key = f"<inj-{_N['n']:05d}@mail.example>#0"
    rec = doc.record
    fields = {k: rec.get(k) for k in ("vehicle_no", "policy_holder", "insurer", "policy_no", "start", "end", "issue")}
    ex = Extraction(doc_type=rec["doc_type"], fields=fields, end_candidates=list(rec.get("end_candidates") or []),
                    grounded={k: v is not None and k not in doc.ungrounded for k, v in fields.items()}, ocr_conf=1.0, engine="pdf_text", flags=list(doc.flags))
    row = dict(doc_key=key, message_id=key.split("#")[0], att_idx=0, kind="ATTACHMENT", from_addr=email or f"driver-of-{veh.lower()}@example.com", received_ts=ts,
               subject=f"Re: [{case_id}] Insurance renewal for {veh}" if case_id else "my insurance", body_snippet="Attached.", filename=f"cert{n}.pdf",
               file_uri=str(EVIDENCE), mime="application/pdf", size=0, sha256=key, is_encrypted=False, matched_case_id=case_id,
               match_method="token" if case_id else None, status="NEW", duplicate_of=None, ingested_at=ts, extracted=True)
    ctx.store.append(BRONZE_DOCS, pd.DataFrame([row])[COLUMNS])
    ctx.store.upsert(SILVER, pd.DataFrame([to_row(key, ex)]), keys=["doc_key"])
    if case_id:
        book = ctx.casebook()
        book.transition(case_id, states.DOC_RECEIVED, reason=f"email {key} (injected)", event_type="DOC_RECEIVED", idem_key=f"msg:{key}")
        book.flush()


def process_mail(ctx) -> dict:
    """The mail steps of the daily run: ingest, OCR + LLM, checks, route."""
    from dr10.ocr_extraction.main import extract_pending
    from dr10.ingestion.mail_ingest import ingest_mail
    from dr10.validate_insurance.main import route_pending
    return {"ingest": ingest_mail(ctx), "extract": extract_pending(ctx), "route": route_pending(ctx)}


def case_for(ctx, veh: str) -> dict:
    cases = [c for c in ctx.casebook().all() if c["subject_key"] == veh]
    return sorted(cases, key=lambda c: c["created_at"])[-1]


# ---- a stand-in for the LLM ------------------------------------------------------------------------------------------------------
class StubLlm:
    """Plays the language model in tests: finds a registered vehicle in the markdown it is shown and answers with that vehicle's
    record (what a perfect reader would return). The prompt for the failed-check summary gets a fixed-format summary."""
    available = True
    last_provider = "stub"

    def __init__(self, records: dict[str, dict] | None = None, fail: bool = False):
        self.records: dict[str, list[dict]] = {k: [v] for k, v in (records or {}).items()}
        self.fail, self.calls = fail, []

    def register(self, veh: str, **record) -> None:
        self.records.setdefault(veh, []).append(record)

    @classmethod
    def from_test_documents(cls) -> "StubLlm":
        """A perfect reader for the nine test-pack documents (it answers when it finds the vehicle in the markdown it is shown)."""
        from dr10.synthesise_mock_data.test_documents import TEST_DOCUMENTS
        stub = cls()
        issue = {"Etiqa_Cover_Letter.png": "2026-09-29"}
        extra_end = {"document_004.pdf": "2028-09-30", "Etiqa_Cover_Letter.png": "2026-10-29"}       # what the live model also lists as expiry dates
        printed = {                                                                                   # (policyholder, start) as the live model read them
            "document_001.pdf": ("ALEX TAN", "2025-02-01"), "document_002.pdf": ("JAMIE LIM", "2026-10-01"), "document_003.pdf": ("TAYLOR GOH", "2026-10-01"),
            "document_004.pdf": ("MORGAN LEE", "2026-10-01"), "document_005.pdf": ("CAMERON ONG", "2025-10-16"), "document_006.pdf": ("CAMERON ONG", "2026-10-18"),
            "Etiqa_Cover_Letter.png": ("EZ DRIVE PTE. LTD", "2026-10-08"), "Income.png": ("YATTNRJDE", "2025-10-18")}
        for d in TEST_DOCUMENTS:
            if d.vehicle_no:
                holder, start = printed.get(d.file, (None, None))
                stub.register(d.vehicle_no, **record(d.vehicle_no, holder, start, d.end, None, None, d.doc_type, issue=issue.get(d.file), extra_end=extra_end.get(d.file)))
        return stub

    def complete_json(self, system: str, user: str, max_tokens: int = 600) -> dict:
        from cdg_common.llm import LlmUnavailable
        self.calls.append(user)
        if self.fail:
            raise LlmUnavailable("stub: down")
        if "checks FAILED" in user:
            return {"summary": "stub summary: " + "; ".join(line[2:] for line in user.splitlines() if line.startswith("- ["))}
        from rapidfuzz import fuzz

        from cdg_common.dates import parse_any
        from dr10.ocr_extraction.patterns import find_dates, ocr_fold
        body = user.split("DOCUMENT:")[-1]
        text, dates = ocr_fold(body), {d for d, _, _ in find_dates(body)}
        def score(r):                                                                          # one vehicle can have several documents: tell them apart
            return (bool(r.get("policy_no") and ocr_fold(r["policy_no"]) in text), parse_any(r.get("end")) in dates)
        exact = [veh for veh in self.records if ocr_fold(veh) in text]
        near = [veh for veh in self.records if fuzz.partial_ratio(ocr_fold(veh), text) >= 85]           # a real model reads through a one-glyph OCR slip
        for veh in (exact or near)[:1]:
            return dict(max(self.records[veh], key=score))
        return {k: None for k in ("vehicle_no", "policy_holder", "insurer", "policy_no", "start", "end", "issue", "doc_type")} | {"end_candidates": []}


def record(veh, holder, start, end, insurer="ETIQA", policy_no="EM-26-123456", doc_type="COI", issue=None, extra_end=None) -> dict:
    ok = lambda v: v is not None and not (isinstance(v, float) and pd.isna(v))                  # noqa: E731
    ends = [e for e in (end, extra_end) if ok(e)]
    return dict(vehicle_no=veh, policy_holder=holder if ok(holder) else None, insurer=insurer if ok(insurer) else None, policy_no=policy_no if ok(policy_no) else None,
                start=start if ok(start) else None, end=end if ok(end) else None, issue=issue, end_candidates=ends, doc_type=doc_type)
