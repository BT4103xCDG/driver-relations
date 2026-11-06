"""Extract portal statements only; no retrieval, age rules or renewal decisions."""
from dataclasses import dataclass
from datetime import date
import re

from bs4 import BeautifulSoup
from cdg_common.dates import parse_any


@dataclass(frozen=True)
class ParsedLicence:
    licence_type: str
    status: str
    expiry_date: date | None
    expiry_text: str


@dataclass(frozen=True)
class ParsedResponse:
    licences: tuple[ParsedLicence, ...]
    eligibility: str
    information_date: date | None
    issues: tuple[str, ...]
    due_for_renewal: bool | None = None
    medical_check_completed: bool | None = None
    fitness_assessment_completed: bool | None = None
    medisave_completed: bool | None = None
    refresher_course_completed: bool | None = None


RENEWAL_ROWS = {"medical check": "medical_check_completed",
                "assessment of fitness to drive": "fitness_assessment_completed",
                "medisave": "medisave_completed", "refresher course": "refresher_course_completed"}


def parse_onemotoring_response(html: str) -> ParsedResponse:
    """Parse labelled result columns; keep absent/ambiguous eligibility Unknown.

    Multiple licence rows are preserved rather than silently selecting the first.
    This supports the supplied screenshot transcription and our mock HTML, not a
    claim of compatibility with every live portal layout. Absent renewal
    requirement rows stay None and are not issues.
    """
    soup = BeautifulSoup(html, "html.parser")
    for element in soup(["script", "style"]):
        element.decompose()
    text = " ".join(soup.stripped_strings)
    issues, licences = [], []
    due = bool(re.search(r"\bYou are due for renewal of vocational licen[cs]es?\b", text, re.I))
    not_due = bool(re.search(r"\bYou are not due for renewal of vocational licen[cs]es?\b", text, re.I))
    # Due and not-due statements both mean eligible; only the explicit not-eligible statement is negative.
    # The negative wording also matches the longer screenshot sentence.
    positive = due or not_due or bool(re.search(r"\bYou are eligible for renewal of Vocational Licences\b", text, re.I))
    negative = bool(re.search(r"\bYou are not eligible for renewal\b", text, re.I))
    due_for_renewal = True if due else False if not_due or negative else None
    eligibility = "Eligible" if positive and not negative else "Not eligible" if negative and not positive else "Unknown"
    if positive and negative:
        issues.append("Conflicting renewal eligibility statements.")
    elif not positive and not negative:
        issues.append("No explicit renewal eligibility statement.")
    match = re.search(r"correct as at\s+(\d{1,2}\s*-\s*\d{1,2}\s*-\s*\d{4})", text, re.I)
    information_date = parse_any(re.sub(r"\s+", "", match[1])) if match else None
    if information_date is None:
        issues.append("Missing or invalid information date.")
    renewal_fields = {}
    for table in soup.find_all("table"):
        columns = None
        for row in table.find_all("tr"):
            cells = row.find_all(["th", "td"], recursive=False)
            values = [" ".join(cell.stripped_strings) for cell in cells]
            labels = [value.casefold() for value in values]
            if len(labels) == 2 and labels[0] in RENEWAL_ROWS:
                renewal_fields[RENEWAL_ROWS[labels[0]]] = {"completed": True, "required": False}.get(labels[1])
                continue
            if all(label in labels for label in ("vl type", "status", "expiry date")):
                columns = [labels.index(label) for label in ("vl type", "status", "expiry date")]
                continue
            if columns is None or not values:
                continue
            if len(values) <= max(columns):
                issues.append("Incomplete licence row.")
                continue
            kind, status, expiry_text = [values[index] for index in columns]
            expiry = parse_any(re.sub(r"\s+", "", expiry_text))
            if expiry is None:
                issues.append("Missing or invalid licence expiry date.")
            licences.append(ParsedLicence(kind, status, expiry, expiry_text))
    if not licences:
        issues.append("No licence rows found in the expected result table.")
    return ParsedResponse(tuple(licences), eligibility, information_date, tuple(issues),
                          due_for_renewal=due_for_renewal, **renewal_fields)
