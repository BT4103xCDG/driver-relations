"""After all checks have run: a short plain-language summary of the failed checks for the officer.

The language model only EXPLAINS the failures; it never decides the route (that comes from the hard / soft failures alone).
If no model answers, the failures are simply listed.
"""
from __future__ import annotations

from cdg_common.llm import LlmClient, LlmError

from .checks import RuleResult

SYSTEM = "You help a Driver Relations officer at a taxi company read automated document-check results. Be factual, never invent details."
PROMPT = """A driver sent an insurance document for vehicle {veh} (driver: {driver}). These automated checks FAILED:

{failed}

Write ONE concise summary (at most 3 short sentences, plain English) of all the failed checks together: what is wrong and why, so the officer can act quickly.
Do not decide what to do with the case. Return json: {{"summary": "..."}}"""


def failed(results: list[RuleResult]) -> list[RuleResult]:
    return [r for r in results if not r.passed and not r.skipped]


def count_failures(results: list[RuleResult]) -> tuple[int, int]:
    """(hard failures, soft failures)"""
    bad = failed(results)
    return sum(r.severity == "hard" for r in bad), sum(r.severity == "soft" for r in bad)


def headline(results: list[RuleResult]) -> str:
    hard, soft = count_failures(results)
    return "All checks passed." if not (hard or soft) else f"{hard} hard and {soft} soft checks failed."


def plain_reason(results: list[RuleResult]) -> str:
    return "; ".join(f"{r.name}: {r.detail}" for r in failed(results))


def plain_summary(results: list[RuleResult]) -> str:
    bad = failed(results)
    return f"{headline(results)} {plain_reason(results)}".strip() if bad else headline(results)


def summarise(results: list[RuleResult], veh: str, driver: str | None, llm: LlmClient | None, max_tokens: int = 250) -> str:
    """One overall summary per document: the counts of hard and soft failures (computed, not guessed) plus ONE LLM call for the reason."""
    bad = failed(results)
    if not bad:
        return headline(results)
    if llm is None:
        return plain_summary(results)
    lines = "\n".join(f"- [{r.severity}] {r.rule_id} {r.name}: {r.detail}" for r in bad)
    try:
        data = llm.complete_json(SYSTEM, PROMPT.format(veh=veh, driver=driver or "unknown", failed=lines), max_tokens=max_tokens)
        text = str(data.get("summary") or "").strip()
        return f"{headline(results)} {text}" if text else plain_summary(results)
    except LlmError:
        return plain_summary(results)
