"""What the checks need to know about the case a document is being checked against."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from cdg_common.dates import parse_any

from .context import Context


@dataclass
class CaseContext:
    case_id: str
    veh_regn: str
    driver_name: str | None
    current_expiry: date | None          # the insurance expiry FMS holds today
    run_date: date
    policies: dict[str, str] | None = None   # policy number -> the vehicle FMS holds it for (only loaded when check R8 is on)
    fms_holder: str | None = None            # the policyholder on the policy FMS holds today (check R11)

    @classmethod
    def build(cls, ctx: Context, case: dict[str, Any]) -> "CaseContext":
        veh = case["subject_key"]
        policy = ctx.fms.get_policy(veh) or {}
        driver = ctx.fms.get_driver(veh) or {}
        return cls(case_id=case["case_id"], veh_regn=veh, driver_name=driver.get("DRV_NM") or case["attrs"].get("driver_name"),
                   current_expiry=parse_any(policy.get("INS_EXPIRY") or case.get("expiry_date")), run_date=ctx.run_date,
                   fms_holder=policy.get("policy_holder"))
