"""Singapore NRIC / FIN validation and fake-NRIC generation.

Only fake NRICs are ever generated; real ones are never needed. The M-series check letters follow the
published algorithm but are best-effort (no real M sample was available to verify against).
"""
from __future__ import annotations

import random
import re

_WEIGHTS = (2, 7, 6, 5, 4, 3, 2)
_ST = "JZIHGFEDCBA"
_FG = "XWUTRQPNMLK"
_M = "KLJNPQRTUWX"
NRIC_RE = re.compile(r"^[STFGM]\d{7}[A-Z]$")
MASKED_RE = re.compile(r"^[STFGM]\d{3}X{5}$")


def _checksum_letter(prefix: str, digits: str) -> str:
    total = sum(int(d) * w for d, w in zip(digits, _WEIGHTS))
    if prefix in ("T", "G"):
        total += 4
    elif prefix == "M":
        total += 3
    remainder = total % 11
    if prefix in ("S", "T"):
        return _ST[remainder]
    if prefix in ("F", "G"):
        return _FG[remainder]
    return _M[remainder]


def normalize(value: str | None) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def is_valid(value: str | None) -> bool:
    """True for a well-formed NRIC/FIN whose check letter is correct."""
    nric = normalize(value)
    if not NRIC_RE.match(nric):
        return False
    return _checksum_letter(nric[0], nric[1:8]) == nric[8]


def is_masked(value: str | None) -> bool:
    """True for the masked form used in FMS reports, e.g. S801XXXXX."""
    return bool(MASKED_RE.match(normalize(value)))


def mask(value: str | None) -> str:
    """S1234567D -> S123XXXXX (prefix and first three digits only)."""
    nric = normalize(value)
    if is_masked(nric):
        return nric
    if len(nric) < 4:
        return "X" * len(nric)
    return nric[:4] + "XXXXX"


def generate_fake(rng: random.Random | None = None, prefix: str | None = None, birth_year: int | None = None) -> str:
    """A checksum-valid fake NRIC. Pass birth_year to pick S (<2000) or T (>=2000) and a plausible year digits."""
    rng = rng or random.Random()
    if prefix is None:
        prefix = "T" if (birth_year is not None and birth_year >= 2000) else "S"
    if birth_year is not None and prefix in ("S", "T"):
        digits = f"{birth_year % 100:02d}" + "".join(str(rng.randint(0, 9)) for _ in range(5))
    else:
        digits = "".join(str(rng.randint(0, 9)) for _ in range(7))
    return prefix + digits + _checksum_letter(prefix, digits)
