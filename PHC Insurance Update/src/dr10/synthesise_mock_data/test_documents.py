"""The nine CDG test-pack documents and what a perfect reader should find in each (from the pack's Documentation.xlsx).

Used by the setup phase (each document is emailed to the DR mailbox for its case) and by eval/main.py (what went wrong when a reading is off).
`doc_type` None = the document is not legible and must be flagged UNREADABLE. `end` None = no expiry date is printed.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..paths import TEST_PACK_DIR


@dataclass(frozen=True)
class TestDocument:
    file: str
    case_vehicle: str          # the vehicle (and case) the driver is answering for
    fms_expiry: str            # the FMS insurance expiry of that vehicle: it makes the case id
    doc_type: str | None       # COI | COVER_LETTER | None (illegible)
    vehicle_no: str | None     # the vehicle number printed on the document
    end: str | None            # the expiry date printed on the document
    problem: str               # what the pack's author injected (documentation only)

    __test__ = False           # not a pytest test class

    @property
    def doc_id(self) -> str:
        return "FIX-" + self.file.rsplit(".", 1)[0]

    @property
    def path(self) -> str:
        return str(TEST_PACK_DIR / self.file)

    @property
    def case_id(self) -> str:
        return f"DR10-{self.case_vehicle}-{self.fms_expiry.replace('-', '')}"


TEST_DOCUMENTS: tuple[TestDocument, ...] = (
    TestDocument("document_001.pdf", "SYN9001X", "2026-02-01", "COI", "SYN9001X", "2026-02-01", "expired policy"),
    TestDocument("document_002.pdf", "SYN9007X", "2026-10-31", "COVER_LETTER", "SYN9002X", "2027-09-30", "document is for another vehicle"),
    TestDocument("document_003.pdf", "SYN9003X", "2026-09-30", "COI", "SYN9003X", None, "no expiry date"),
    TestDocument("document_004.pdf", "SYN9005X", "2026-09-30", "COVER_LETTER", "SYN9005X", "2027-09-30", "two different expiry dates"),
    TestDocument("document_005.pdf", "SYN9006X", "2026-10-15", "COI", "SYN9006X", "2026-10-15", "ends on the current expiry (and already past)"),
    TestDocument("document_006.pdf", "SYN9006X", "2026-10-15", "COVER_LETTER", "SYN9006X", "2027-10-17", "starts after the old cover ended"),
    TestDocument("Etiqa_Cover_Letter.png", "SNR5817S", "2026-10-07", "COVER_LETTER", "SNR5817S", "2027-10-07", "real photo of a cover note"),
    TestDocument("Income.png", "SFB2552D", "2026-10-17", "COI", "SFB2552D", "2027-04-17", "real scan of a certificate"),
    TestDocument("Small_Blurry.png", "SYN9008X", "2026-10-20", None, None, None, "tiny blurry photo"),
)
