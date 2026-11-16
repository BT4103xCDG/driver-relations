"""INS-5: one case per vehicle per policy cycle (ops.cases) and the flat gold view the app reads."""
from __future__ import annotations

import pandas as pd

from .. import states
from ..context import Context
from .clean import _none

GOLD = "dr10.gold_insurance_cases"


def open_cases(ctx: Context, silver: pd.DataFrame) -> dict[str, int]:
    """Create or refresh one case per vehicle per policy cycle; supersede cases of an older cycle."""
    book = ctx.casebook()
    created = refreshed = superseded = 0
    by_vehicle: dict[str, list[dict]] = {}
    for case in book.all():
        by_vehicle.setdefault(case["subject_key"], []).append(case)
    for row in silver[silver["in_scope"]].itertuples():
        existing = book.get(row.case_id)
        if existing and existing["status"] in (states.CLOSED, states.SUPERSEDED):
            continue
        interim = next((c for c in by_vehicle.get(row.VEH_REGN, []) if c["status"] == states.INTERIM_COVER
                        and c["attrs"].get("interim_end") == _none(row.INS_EXPIRY)), None)
        if interim:                                    # FMS now shows the cover note's end date: same case, still waiting for the official certificate
            book.update(interim["case_id"], expiry_date=_none(row.INS_EXPIRY),
                        days_to_expiry=None if _none(row.days_to_expiry) is None else int(row.days_to_expiry), bucket=_none(row.bucket))
            refreshed += 1
            continue
        for old in by_vehicle.get(row.VEH_REGN, []):
            if old["case_id"] != row.case_id and old["status"] in states.OPEN_STATES:
                book.transition(old["case_id"], states.SUPERSEDED, reason=f"new policy cycle {row.case_id}")
                superseded += 1
        fields = dict(
            expiry_date=_none(row.INS_EXPIRY), days_to_expiry=None if _none(row.days_to_expiry) is None else int(row.days_to_expiry),
            bucket=_none(row.bucket), exception_codes=list(row.exception_codes), driver_name=row.DRV_NM,
            ins_effective=_none(row.INS_EFFECTIVE), ic_masked=row.DRV_IC_N,          # contact details stay in FMS, looked up when needed
        )
        if book.open_case(row.case_id, row.VEH_REGN, **fields):
            created += 1
        else:
            refreshed += 1
    book.flush()
    return {"created": created, "refreshed": refreshed, "superseded": superseded}


def open_early_renewal_case(ctx: Context, book, veh: str, any_window: bool = False) -> str | None:
    """A driver sent a document before their vehicle reached the FMS report window, so no case exists yet. Open the case the daily
    FMS query would open later (same id), but only when FMS expiry is within `early_renewal_window_days`: a document long after a
    renewal (a copy sent twice, say) must not open next year's case. any_window: an officer decided to open it anyway (from Unmatched mail).
    Returns the case id, or None."""
    from cdg_common.buckets import bucket_for_days, days_to_expiry
    from .. import tokens
    policy = ctx.fms.get_policy(veh)
    if not policy or not policy.get("INS_EXPIRY"):
        return None
    days = days_to_expiry(policy["INS_EXPIRY"], ctx.run_date)
    if days is None or days < 0 or (days > int(ctx.config.threshold("early_renewal_window_days", 90)) and not any_window):
        return None
    case_id = tokens.case_id(veh, policy["INS_EXPIRY"])
    if book.exists(case_id):
        return case_id if book.get(case_id)["status"] in states.OPEN_STATES else None
    driver = ctx.fms.get_driver(veh) or {}
    book.open_case(case_id, veh, expiry_date=policy["INS_EXPIRY"], days_to_expiry=days,
                   bucket=bucket_for_days(days), exception_codes=[], driver_name=driver.get("DRV_NM"), ins_effective=policy.get("INS_EFFECTIVE"),
                   ic_masked=driver.get("DRV_IC_N"), early_renewal=True)
    return case_id


def build_gold(ctx: Context) -> pd.DataFrame:
    """Flat dashboard-friendly view of the DR-10 cases (INS-10 queries read this)."""
    cases = ctx.casebook().all()
    rows = []
    for c in cases:
        a = c["attrs"]
        rows.append({
            "case_id": c["case_id"], "VEH_REGN": c["subject_key"], "DRV_NM": a.get("driver_name"), "status": c["status"],
            "INS_EXPIRY": c["expiry_date"], "days_to_expiry": c["days_to_expiry"], "bucket": c["bucket"],
            "exception_codes": ",".join(c["exception_codes"]), "next_action": c["next_action"], "next_action_date": c["next_action_date"],
            "evidence_uri": c["evidence_uri"], "channel": "CALL" if "NO_EMAIL" in c["exception_codes"] else "EMAIL",
            "proposed_INS_START": a.get("proposed_start"), "proposed_INS_EXPIRY": a.get("proposed_end"), "insurer": a.get("insurer"),
            "policy_no": a.get("policy_no"), "route_reasons": ",".join(a.get("reasons", [])), "summary": a.get("summary"), "hard_failed": a.get("hard_failed"), "soft_failed": a.get("soft_failed"), "fms_update_status": a.get("fms_update_status"),
            "fms_update_dt": a.get("fms_update_dt"), "ack_sent_at": a.get("ack_sent_at"), "updated_at": c["updated_at"],
        })
    gold = pd.DataFrame(rows)
    ctx.store.write(GOLD, gold)
    return gold
