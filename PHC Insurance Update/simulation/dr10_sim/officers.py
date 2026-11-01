"""The simulated officers: once a day they work the queue through the review app's own service (`dr10.app.service.ReviewService`),
so they press the same "buttons" a person does in the app.

    AUTO_VERIFIED certificates   bulk approval
    AUTO_VERIFIED cover notes    approved one at a time (they only extend FMS temporarily)
    NEEDS_REVIEW                 the officer looks at the document: a valid one is approved (wrong or missing dates corrected from what it
                                 prints), a faulty one is sent back with the reason
Phone calls on the call list are not simulated: they are counted in the report. Switch the officers off to work the queue in the app yourself.
"""
from __future__ import annotations

from typing import Any

import pandas as pd

from dr10 import states
from dr10.actions.main import ActionError
from dr10.app.service import ReviewService
from dr10.context import Context
from dr10.ingestion.mail_ingest import BRONZE_DOCS

from .documents import HARD_REASON
from .state import ScenarioState

OFFICER = "sim.officer"


def _filenames(ctx: Context) -> dict[str, str]:
    docs = ctx.store.read(BRONZE_DOCS, default=pd.DataFrame(columns=["doc_key", "filename"]))
    return dict(zip(docs.doc_key, docs.filename))


def _test_pack_truth(filename: str) -> dict[str, Any] | None:
    from dr10.synthesise_mock_data.test_documents import TEST_DOCUMENTS
    for d in TEST_DOCUMENTS:
        if d.file == filename:
            return dict(printed_vehicle=d.vehicle_no, start=None, end=d.end, fault="clean" if d.doc_type and d.end and d.vehicle_no == d.case_vehicle else "unreadable")
    return None


def review(svc: ReviewService, case: dict[str, Any], truth: dict[str, Any] | None) -> str:
    """What a careful officer decides for a NEEDS_REVIEW case, looking at the document itself."""
    if truth is None or truth["fault"] != "clean" or truth.get("printed_vehicle") != case["subject_key"]:
        svc.request_resubmission(case["case_id"], [HARD_REASON.get((truth or {}).get("fault"), "UNREADABLE")], note="officer review")
        return "sent_back"
    a = case["attrs"]
    edits = {f: truth[f] for f, attr in (("start", "proposed_start"), ("end", "proposed_end")) if truth.get(f) and a.get(attr) != truth[f]}
    svc.approve(case["case_id"], edits or None)
    return "approved_corrected" if edits else "approved"


def work_queue(ctx: Context, state: ScenarioState) -> dict[str, int]:
    svc = ReviewService(ctx, OFFICER)
    queue = svc.queue([states.AUTO_VERIFIED, states.NEEDS_REVIEW])
    book = ctx.casebook()
    cases = [book.get(case_id) for case_id in queue["case_id"]]
    certificates = [c["case_id"] for c in cases if c["status"] == states.AUTO_VERIFIED and not c["attrs"].get("interim")]
    out = {"bulk_approved": svc.bulk_approve(certificates)["approved"] if certificates else 0,
           "cover_notes_approved": 0, "approved": 0, "approved_corrected": 0, "sent_back": 0, "errors": 0}
    names = _filenames(ctx)
    for case in cases:
        if case["case_id"] in certificates:
            continue
        try:
            if case["status"] == states.AUTO_VERIFIED:                    # a cover note
                svc.approve(case["case_id"])
                out["cover_notes_approved"] += 1
            else:
                name = names.get(case["attrs"].get("doc_key"), "")
                out[review(svc, case, state.documents.get(name) or _test_pack_truth(name))] += 1
        except ActionError:
            out["errors"] += 1
    return out
