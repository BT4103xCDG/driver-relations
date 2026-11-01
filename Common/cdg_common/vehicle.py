"""Singapore vehicle registration plate helpers: format, checksum letter, OCR repair.

Checksum (verified against 25 real plates): take the last two prefix letters (A=1..Z=26, a missing letter
counts as 0), the number padded to four digits, weight them 9,4,5,4,3,2, sum, mod 19, then index
"AZYXUTSRPMLKJHGEDCB".
"""
from __future__ import annotations

import itertools
import random
import re

_WEIGHTS = (9, 4, 5, 4, 3, 2)
_TABLE = "AZYXUTSRPMLKJHGEDCB"
PLATE_RE = re.compile(r"^([A-Z]{1,3})(\d{1,4})([A-Z])$")
PLATE_FIND_RE = re.compile(r"\b([A-Z]{1,3}\s?\d{1,4}\s?[A-Z])\b")

# Characters OCR commonly confuses, by what the position *should* be.
_TO_LETTER = {"0": "ODQ", "1": "IL", "2": "Z", "5": "S", "6": "G", "8": "B", "4": "A", "7": "T"}
_LETTER_ALTERNATIVES = {"O": "DQ", "D": "O", "B": "R", "I": "L", "L": "I", "Q": "OD", "R": "B"}
_TO_DIGIT = {"O": "0", "D": "0", "Q": "0", "I": "1", "L": "1", "Z": "2", "S": "5", "G": "6", "B": "8", "A": "4", "T": "7"}


def normalize(value: str | None) -> str:
    return re.sub(r"[\s\-]+", "", str(value or "")).upper()


def is_valid_format(value: str | None) -> bool:
    return bool(PLATE_RE.match(normalize(value)))


def check_letter(prefix: str, number: str) -> str:
    letters = prefix[-2:].rjust(2, "0")
    values = [0 if ch == "0" else ord(ch) - 64 for ch in letters] + [int(d) for d in number.rjust(4, "0")]
    return _TABLE[sum(w * v for w, v in zip(_WEIGHTS, values)) % 19]


def is_valid_reg(value: str | None) -> bool:
    """True when the plate has a valid format AND its checksum letter is correct."""
    plate = normalize(value)
    match = PLATE_RE.match(plate)
    if not match:
        return False
    prefix, number, suffix = match.groups()
    return check_letter(prefix, number) == suffix


def generate_fake(rng: random.Random | None = None, prefix: str | None = None) -> str:
    """A checksum-valid plate such as SMH3292H."""
    rng = rng or random.Random()
    if prefix is None:
        prefix = "S" + "".join(rng.choice("BCDEFGHJKLMNPQRTUVWXY") for _ in range(2))
    number = str(rng.randint(1, 9999))
    return f"{prefix}{number}{check_letter(prefix, number)}"


def find_plates(text: str) -> list[str]:
    """Plate-like tokens in free text, normalised and de-duplicated (order kept)."""
    seen: dict[str, None] = {}
    for token in PLATE_FIND_RE.findall(str(text or "").upper()):
        plate = normalize(token)
        if is_valid_format(plate):
            seen.setdefault(plate, None)
    return list(seen)


def repair_ocr(raw: str | None) -> tuple[str | None, bool]:
    """Fix OCR confusions in a plate-like string using the checksum.

    Returns (plate, repaired). When the input is already valid it is returned unchanged. When several
    repairs are possible the one with the fewest substitutions wins; ties return None (ambiguous).
    """
    plate = normalize(raw)
    if is_valid_reg(plate):
        return plate, False
    n = len(plate)
    if n < 3 or n > 8:
        return None, False
    best: list[tuple[int, str]] = []
    for prefix_len in (1, 2, 3):
        digit_len = n - prefix_len - 1
        if not 1 <= digit_len <= 4:
            continue
        kinds = "L" * prefix_len + "D" * digit_len + "L"
        options: list[list[tuple[str, int]]] = []
        for ch, kind in zip(plate, kinds):
            cands = [(ch, 0)] if (ch.isalpha() if kind == "L" else ch.isdigit()) else []
            if kind == "L":
                for alt in _TO_LETTER.get(ch, "") + (_LETTER_ALTERNATIVES.get(ch, "") if ch.isalpha() else ""):
                    cands.append((alt, 1))
            elif ch in _TO_DIGIT:
                cands.append((_TO_DIGIT[ch], 1))
            if not cands:
                break
            options.append(cands)
        else:
            for combo in itertools.product(*options):
                candidate = "".join(c for c, _ in combo)
                if is_valid_reg(candidate):
                    best.append((sum(cost for _, cost in combo), candidate))
    if not best:
        return None, False
    best.sort()
    if len(best) > 1 and best[0][0] == best[1][0] and best[0][1] != best[1][1]:
        return None, False
    return best[0][1], True
