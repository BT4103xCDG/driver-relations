"""The case id / email-subject token contract shared by reminders (outbound) and mail matching (inbound).

case id   DR10-<VEH_REGN>-<policy cycle>   where cycle is the current INS_EXPIRY as YYYYMMDD, or NEW if none
token     [DR10-SMH3292H-20260406]          placed in every outbound subject so replies can be matched
"""
from __future__ import annotations

import re

from cdg_common.dates import parse_any

TOKEN_RE = re.compile(r"\[?(DR10-([A-Z]{1,3}\d{1,4}[A-Z])-(\d{8}|NEW))\]?", re.I)


def case_id(veh_regn: str, expiry: str | None) -> str:
    d = parse_any(expiry)
    return f"DR10-{veh_regn.upper()}-{d.strftime('%Y%m%d') if d else 'NEW'}"


def token(case: str) -> str:
    return f"[{case}]"


def parse_token(text: str | None) -> tuple[str, str] | None:
    """Return (case_id, veh_regn) found in a subject/body, tolerant of case and missing brackets."""
    m = TOKEN_RE.search(text or "")
    return (m.group(1).upper(), m.group(2).upper()) if m else None
