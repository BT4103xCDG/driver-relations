"""INS-8: validate and route every extracted document, update the cases, answer drivers whose document was rejected."""
from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import pandas as pd

from .. import states
from ..casectx import CaseContext
from ..context import Context
from ..ocr_extraction.fields import extraction_from_json
from ..ocr_extraction.main import SILVER
from ..ingestion.mail_ingest import BRONZE_DOCS
from .responses import send_resubmission
from .checks import READS
from .routing import Decision, decide

ROUTES = "dr10.routes"                 # one row per document: the route, why, and the summary of the failed checks
CHECKS = "dr10.check_results"          # one row per document per check, in check order


def route_pending(ctx: Context) -> dict[str, int]:
    silver, bronze = ctx.store.read(SILVER), ctx.store.read(BRONZE_DOCS)
    if silver is None or silver.empty:
        return {"routed": 0}
    done = ctx.store.read(ROUTES, default=pd.DataFrame(columns=["doc_key", "reasons"]))
    failed_before = set(done.loc[done["reasons"].fillna("").str.contains("EXTRACTION_FAILED"), "doc_key"])
    reread = set(silver.loc[~silver["flags"].fillna("").str.contains("EXTRACTION_FAILED"), "doc_key"]) & failed_before       # the LLM answered since: check again
    if reread:
        done = done[~done["doc_key"].isin(reread)]
        ctx.store.write(ROUTES, done)
        old = ctx.store.read(CHECKS)
        if old is not None and len(old):
            ctx.store.write(CHECKS, old[~old["doc_key"].isin(reread)])
    pending = silver[~silver["doc_key"].isin(set(done["doc_key"]))].merge(
        bronze[["doc_key", "matched_case_id", "file_uri", "received_ts"]], on="doc_key", how="left").sort_values("received_ts")
    book = ctx.casebook()
    policies = None
    if "R8" in (ctx.config.get("checks.extra", []) or []):
        records = ctx.fms.export_insurance_records()
        policies = {str(r.policy_no).upper(): r.VEH_REGN for r in records.itertuples() if isinstance(r.policy_no, str) and r.policy_no}
    routes: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    counts = {"routed": 0, states.AUTO_VERIFIED: 0, states.NEEDS_REVIEW: 0, states.RESUBMISSION_REQUESTED: 0, "UNMATCHED": 0, "responses": 0}
    for doc in pending.itertuples():
        started = time.perf_counter()
        case_id = doc.matched_case_id if isinstance(doc.matched_case_id, str) else None
        if case_id is None or not book.exists(case_id):
            routes.append(dict(doc_key=doc.doc_key, case_id=None, route="UNMATCHED", primary_reason="NO_CASE", reasons="NO_CASE", hard_failed=0, soft_failed=0, summary="",
                               proposal="{}", decided_at=ctx.clock.now_iso()))
            counts["UNMATCHED"] += 1
            counts["routed"] += 1
            continue
        ex = extraction_from_json(doc.extraction_json)
        case = book.get(case_id)
        cc = CaseContext.build(ctx, case)
        cc.policies = policies
        decision: Decision = decide(ex, cc, ctx.config, ctx.llm)
        for r in decision.results:
            checks.append(dict(doc_key=doc.doc_key, case_id=case_id, rule_id=r.rule_id, name=r.name, status=r.status, severity=r.severity,
                               reason=r.reason, detail=r.detail))
        if case["status"] != states.DOC_RECEIVED:
            book.transition(case_id, states.DOC_RECEIVED, reason=f"document {doc.doc_key}", event_type="DOC_RECEIVED", idem_key=f"docrecv:{doc.doc_key}" + (":again" if doc.doc_key in reread else ""))
        followup_days = int(ctx.config.threshold("resubmission_followup_days", 7))
        book.transition(
            case_id, decision.route, reason=",".join(decision.reasons) or "all checks passed", event_type="ROUTED", idem_key=f"route:{doc.doc_key}" + (":again" if doc.doc_key in reread else ""),
            evidence_uri=doc.file_uri if isinstance(doc.file_uri, str) else None, doc_key=doc.doc_key, summary=decision.summary,
            hard_failed=decision.hard_failed, soft_failed=decision.soft_failed,
            reasons=decision.reasons, proposed_start=decision.proposal.get("start"), proposed_end=decision.proposal.get("end"),
            insurer=decision.proposal.get("insurer"), policy_no=decision.proposal.get("policy_no"), policy_holder=decision.proposal.get("policy_holder"),
            interim=bool(decision.proposal.get("interim")), doc_type=ex.doc_type,
            next_action={"AUTO_VERIFIED": "APPROVE", "NEEDS_REVIEW": "REVIEW", "RESUBMISSION_REQUESTED": "AWAIT_DRIVER"}[decision.route],
            next_action_date=(ctx.run_date + timedelta(days=followup_days)).isoformat() if decision.route == states.RESUBMISSION_REQUESTED else ctx.run_date.isoformat())
        if decision.route == states.RESUBMISSION_REQUESTED:
            sent = send_resubmission(ctx, book.get(case_id), doc.doc_key, decision.reasons)
            if sent and book.record_event(case_id, "RESUBMISSION_SENT", reason=",".join(decision.reasons), payload=sent, idem_key=f"resub:{doc.doc_key}"):
                counts["responses"] += 1
        routes.append(dict(doc_key=doc.doc_key, case_id=case_id, route=decision.route, primary_reason=decision.primary_reason,
                           reasons=",".join(decision.reasons), hard_failed=decision.hard_failed, soft_failed=decision.soft_failed,
                           summary=decision.summary, decided_at=ctx.clock.now_iso()))
        counts[decision.route] += 1
        counts["routed"] += 1
        ctx.metrics.record(case_id, "dr10", "validate_route", seconds=time.perf_counter() - started)
    book.flush()
    ctx.metrics.flush()
    if routes:
        ctx.store.append(ROUTES, pd.DataFrame(routes))
    if checks:
        ctx.store.append(CHECKS, pd.DataFrame(checks))
    return counts


def check_json(extraction_json: str, vehicle: str, fms_expiry: str | None, run_date: str, driver: str | None = None, cfg=None) -> tuple[pd.DataFrame, Decision]:
    """Run the five checks on one extraction JSON (the `extraction_json` column of dr10.extractions) against a made-up case. No store, no LLM:
    a way to see exactly what each check reads and why it passes or fails."""
    from cdg_common.config import Config
    from cdg_common.dates import parse_any
    from ..paths import CONFIG_FILE
    cfg = cfg or Config.load(extra_dirs=[CONFIG_FILE])
    cc = CaseContext(case_id=f"CHECK-{vehicle}", veh_regn=vehicle, driver_name=driver, current_expiry=parse_any(fms_expiry), run_date=parse_any(run_date))
    decision = decide(extraction_from_json(extraction_json), cc, cfg, llm=None, explain=True)
    table = pd.DataFrame([dict(check=r.rule_id, name=r.name, result=r.status, severity=r.severity, reason=r.reason or "", why=r.detail, reads=READS[r.rule_id])
                          for r in decision.results])
    return table, decision
