"""PII helpers: salted hashing of identifiers and masking of free text."""
from __future__ import annotations

import hashlib
import os
import re

_NRIC_IN_TEXT = re.compile(r"\b([STFGM])(\d{3})\d{4}([A-Z])\b")
_PHONE_IN_TEXT = re.compile(r"\b([89])\d{3}(\d{4})\b")


def _salt() -> str:
    # On Databricks this is injected from the `cdg-dr` secret scope (key: hash_salt) via the env.
    return os.environ.get("CDG_HASH_SALT", "dev-only-salt")


def hash_id(value: str | None, salt: str | None = None) -> str | None:
    """Stable salted SHA-256 (first 16 hex chars) of an identifier; None for blanks."""
    text = str(value or "").strip().upper()
    if not text:
        return None
    return hashlib.sha256(f"{salt or _salt()}|{text}".encode()).hexdigest()[:16]


hash_nric = hash_id


def redact_text(text: str) -> str:
    """Mask NRICs (S1234567D -> S123****D) and mobile numbers (91234567 -> 9***4567) in a string."""
    text = _NRIC_IN_TEXT.sub(lambda m: f"{m.group(1)}{m.group(2)}****{m.group(3)}", text)
    return _PHONE_IN_TEXT.sub(lambda m: f"{m.group(0)[0]}***{m.group(2)}", text)
