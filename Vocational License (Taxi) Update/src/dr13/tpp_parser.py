"""Extract TPP statements without deciding taxi eligibility or granting approval."""
from dataclasses import dataclass
from datetime import date
import re

from bs4 import BeautifulSoup
from cdg_common.dates import parse_any
from .mock_tpp import LIFETIME_TEXT


@dataclass(frozen=True)
class ParsedTppResponse:
    status: str | None
    classes: tuple[str, ...]
    validity_text: str | None
    expiry_date: date | None
    validity_kind: str
    issues: tuple[str, ...]


def parse_tpp_response(html: str) -> ParsedTppResponse:
    soup = BeautifulSoup(html, "html.parser")
    fields, issues = {}, []
    for row in soup.find_all("tr"):
        cells = row.find_all(["th", "td"], recursive=False)
        if len(cells) != 2:
            continue
        label, value = [" ".join(cell.stripped_strings).strip() for cell in cells]
        key = label.casefold().rstrip(":")
        if key in fields:
            issues.append(f"Duplicate field: {label}")
            fields[key] = ""  # Do not silently accept ambiguous data.
        else:
            fields[key] = value
    status = fields.get("status of driving licence") or None
    class_text = fields.get("class(es) of driving licence", "")
    classes = tuple(part.strip() for part in re.split(r"[,;/]", class_text) if part.strip())
    validity = fields.get("expiry date") or None
    expiry = parse_any(validity) if validity else None
    kind = "lifetime_conditional" if validity and validity.casefold() == LIFETIME_TEXT.casefold() else "dated" if expiry else "unknown"
    if status is None:
        issues.append("Missing driving licence status.")
    if not classes:
        issues.append("Missing driving licence classes.")
    if kind == "unknown":
        issues.append("Missing or unrecognised validity text.")
    return ParsedTppResponse(status, classes, validity, expiry, kind, tuple(issues))
