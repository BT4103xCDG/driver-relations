"""INS-8: from the check results to a route (I6, I8). Hard failure -> resubmission, soft failure -> officer review, none -> auto-verified."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from cdg_common.config import Config
from cdg_common.dates import add_months, iso, parse_any
from cdg_common.llm import LlmClient

from .. import states
from ..casectx import CaseContext
from ..ocr_extraction.fields import Extraction
from .checks import PRECEDENCE, RuleResult, run_checks
from .summary import count_failures, summarise


@dataclass
class Decision:
    route: str
    reasons: list[str]
    results: list[RuleResult]
    summary: str = ""
    hard_failed: int = 0
    soft_failed: int = 0
    proposal: dict[str, Any] = field(default_factory=dict)

    @property
    def primary_reason(self) -> str | None:
        return self.reasons[0] if self.reasons else None


def _order(reasons: list[str]) -> list[str]:
    unique = list(dict.fromkeys(reasons))
    return sorted(unique, key=lambda r: PRECEDENCE.index(r) if r in PRECEDENCE else len(PRECEDENCE))


def interim_expiry(current_expiry: date | None, issue: date | None, run_date: date, cfg: Config) -> date:
    """A cover note extends FMS validity by one month, but never beyond 30 days after the note was issued."""
    base = max(d for d in (current_expiry, run_date) if d)
    extended = add_months(base, int(cfg.threshold("interim_extension_months", 1)))
    cap = (issue or run_date) + timedelta(days=int(cfg.threshold("cover_note_days", 30)))
    return min(extended, cap)


def proposal_for(ex: Extraction, cc: CaseContext, cfg: Config) -> dict[str, Any]:
    """What would be written to FMS if an officer approves."""
    prop: dict[str, Any] = dict(start=ex.value("start"), end=ex.value("end"), insurer=ex.value("insurer"), policy_no=ex.value("policy_no"),
                                policy_holder=ex.value("policy_holder"), doc_type=ex.doc_type, interim=False)
    if ex.doc_type == "COVER_LETTER":
        until = interim_expiry(cc.current_expiry, parse_any(ex.value("issue")), cc.run_date, cfg)
        prop.update(interim=True, end=iso(until), start=ex.value("start") or iso(cc.current_expiry), official_end=ex.value("end"))
    return prop


def decide(ex: Extraction, cc: CaseContext, cfg: Config, llm: LlmClient | None = None, explain: bool = True) -> Decision:
    results = run_checks(ex, cc, cfg)
    hard = [r.reason for r in results if not r.passed and not r.skipped and r.severity == "hard"]
    soft = [r.reason for r in results if not r.passed and not r.skipped and r.severity == "soft"]
    summary = summarise(results, cc.veh_regn, cc.driver_name, llm if explain else None, int(cfg.get("llm.summary_max_tokens", 250)))
    n_hard, n_soft = count_failures(results)
    if hard:
        return Decision(states.RESUBMISSION_REQUESTED, _order(hard + soft), results, summary, hard_failed=n_hard, soft_failed=n_soft)
    proposal = proposal_for(ex, cc, cfg)
    if soft:
        return Decision(states.NEEDS_REVIEW, _order(soft), results, summary, hard_failed=n_hard, soft_failed=n_soft, proposal=proposal)
    return Decision(states.AUTO_VERIFIED, [], results, summary, hard_failed=n_hard, soft_failed=n_soft, proposal=proposal)
