"""Building blocks for reading OCR / LLM output: tolerant date finding (OCR gives '18 Ot 2025'), value normalisers, name similarity."""
from __future__ import annotations

import re
from datetime import date

from rapidfuzz import fuzz, process

from cdg_common import vehicle

MONTH_NAMES = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
_MONTH_TOKENS = {name[:3]: i + 1 for i, name in enumerate(MONTH_NAMES)} | {name: i + 1 for i, name in enumerate(MONTH_NAMES)} | {"sept": 9}
_MONTH_VOCAB = list(_MONTH_TOKENS)

# One capture group: the date text. Used inside larger patterns as {DATE_PAT}.
DATE_BODY = (r"\d{4}-\d{2}-\d{2}|\d{1,2}[/.]\d{1,2}[/.]\d{4}|\d{1,2}\s*(?:st|nd|rd|th)?\s*[A-Za-z]{2,9}\.?,?\s*\d{4}|\d{1,2}-[A-Za-z]{3}-\d{4}")
DATE_PAT = rf"(?<![\d/-])({DATE_BODY})(?![\d/-])"
DATE_RE = re.compile(DATE_PAT, re.I)

def month_number(token: str) -> int | None:
    t = token.lower().strip(".")
    if t in _MONTH_TOKENS:
        return _MONTH_TOKENS[t]
    if len(t) < 2:
        return None
    best = process.extractOne(t, _MONTH_VOCAB, scorer=fuzz.ratio, score_cutoff=75)
    return _MONTH_TOKENS[best[0]] if best else None


def _to_date(raw: str) -> date | None:
    raw = raw.strip()
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", raw)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.fullmatch(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})", raw)
        if m:
            d, mo, y = map(int, m.groups())
        else:
            m = re.fullmatch(r"(\d{1,2})\s*(?:st|nd|rd|th)?\s*-?([A-Za-z]{2,9})\.?,?-?\s*(\d{4})", raw)
            if not m:
                return None
            d, y = int(m.group(1)), int(m.group(3))
            mo = month_number(m.group(2))
            if mo is None:
                return None
    try:
        out = date(y, mo, d)
    except ValueError:
        return None
    return out if 1990 <= out.year <= 2100 else None


def find_dates(text: str) -> list[tuple[date, int, int]]:
    out = []
    for m in DATE_RE.finditer(text or ""):
        d = _to_date(m.group(1))
        if d:
            out.append((d, m.start(), m.end()))
    return out


def norm_name(text: str | None) -> str | None:
    if not isinstance(text, str) or not text:
        return None
    cleaned = re.sub(r"[^A-Za-z0-9 .,&'()/-]", " ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,:;-")
    return cleaned.upper() or None


def norm_policy(text: str | None) -> str | None:
    if not isinstance(text, str) or not text:
        return None
    cleaned = re.sub(r"\s+", "", text).strip(".,:;")
    return cleaned.upper() or None


_OCR_FOLD = str.maketrans({"J": "I", "L": "I", "1": "I", "!": "I", "|": "I", "0": "O", "Q": "O", "8": "B", "5": "S", "2": "Z", "6": "G", "V": "U"})


def ocr_fold(text: str) -> str:
    """Collapse characters that OCR routinely confuses (I/J/L/1, O/0/Q, B/8, S/5, ...) so a one-glyph misread still matches."""
    return squash_alnum(text).translate(_OCR_FOLD)


def squash_alnum(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def plate_from(text: str | None) -> tuple[str | None, bool]:
    """Best plate in a string. Returns (plate, repaired_from_ocr). Never invents a shorter plate from a longer token."""
    if not text:
        return None, False
    cleaned = re.sub(r"[^A-Za-z0-9]", "", text).upper()
    if len(cleaned) < 4:
        return None, False
    if vehicle.is_valid_reg(cleaned):
        return cleaned, False
    fixed, repaired = vehicle.repair_ocr(cleaned)
    if fixed:
        return fixed, True
    if vehicle.is_valid_format(cleaned):
        return cleaned, False                       # well-formed but checksum-invalid (e.g. a synthetic or foreign plate)
    for n in range(len(cleaned) - 1, 4, -1):         # trailing junk: drop characters from the end, then the start
        for window in (cleaned[:n], cleaned[len(cleaned) - n:]):
            if vehicle.is_valid_reg(window):
                return window, False
    return None, False
