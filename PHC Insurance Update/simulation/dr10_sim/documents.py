"""Generated insurance documents for the simulated drivers: one certificate of insurance (COI) or cover note per reply.

    make_spec(...)   what the document prints (vehicle, holder, insurer, policy no., dates) and which fault, if any, it carries
    render(spec)     the file: a PDF with a text layer, a phone photo (JPEG, slightly rotated / blurred), or a password-locked PDF
                     (cover notes are always PDFs: whether OCR on a photo spots a cover note differs between machines, and the demo
                     should show the Temporary cover step everywhere)

Faults and the route the five checks should give:
    clean           AUTO_VERIFIED (a photo may go to NEEDS_REVIEW if the OCR slips)
    expired         RESUBMISSION_REQUESTED  EXPIRED
    wrong_vehicle   RESUBMISSION_REQUESTED  VEHICLE_MISMATCH
    no_expiry       RESUBMISSION_REQUESTED  MISSING_EXPIRY
    not_renewal     RESUBMISSION_REQUESTED  NOT_A_RENEWAL (ends on the expiry FMS already holds)
    encrypted       RESUBMISSION_REQUESTED  ENCRYPTED_DOC
    unreadable      RESUBMISSION_REQUESTED  UNREADABLE
    not_insurance   RESUBMISSION_REQUESTED  NOT_INSURANCE
    ai_misread      NEEDS_REVIEW            UNVERIFIED_EXTRACTION (a clean PDF, but the stand-in AI reads an expiry date the document does
                                            not print; never picked at random: the demo sends one so the AI / OCR check always has a case)
"""
from __future__ import annotations

import io
import random
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Any

from cdg_common import vehicle
from cdg_common.dates import add_months, iso, parse_any

from dr10 import states

FAULTS = ("expired", "wrong_vehicle", "no_expiry", "not_renewal", "encrypted", "unreadable", "not_insurance")
HARD_REASON = {"expired": "EXPIRED", "wrong_vehicle": "VEHICLE_MISMATCH", "no_expiry": "MISSING_EXPIRY", "not_renewal": "NOT_A_RENEWAL",
               "encrypted": "ENCRYPTED_DOC", "unreadable": "UNREADABLE", "not_insurance": "NOT_INSURANCE"}
LOCK_PASSWORD = "S1234567A"                     # what a bank-style locked PDF asks for: the driver forgot to remove it


@dataclass
class DocSpec:
    doc_id: str
    veh: str                    # the vehicle (case) the driver is answering for
    printed_vehicle: str | None
    holder: str
    insurer: str
    policy_no: str
    start: str | None
    end: str | None
    issue: str
    doc_type: str               # COI | COVER_LETTER
    fault: str                  # clean or one of FAULTS
    form: str                   # pdf | photo

    @property
    def filename(self) -> str:
        return f"{self.veh}_{self.doc_id}.{'jpg' if self.form == 'photo' else 'pdf'}"

    @property
    def content_type(self) -> str:
        return "image/jpeg" if self.form == "photo" else "application/pdf"

    @property
    def expected_routes(self) -> set[str]:
        if self.fault == "ai_misread":
            return {states.NEEDS_REVIEW}
        if self.fault != "clean":
            return {states.RESUBMISSION_REQUESTED}
        return {states.AUTO_VERIFIED, states.NEEDS_REVIEW} if self.form == "photo" else {states.AUTO_VERIFIED}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def make_spec(rng: random.Random, doc_id: str, veh: str, holder: str, insurer: str | None, current_expiry: str | None, today: date,
              doc_type: str = "COI", fault: str = "clean", photo_rate: float = 0.15) -> DocSpec:
    """A renewal document for `veh`: the new period starts the day after the current FMS expiry (or today when none / long lapsed)."""
    cur = parse_any(current_expiry)
    start = cur + timedelta(days=1) if cur and cur >= today - timedelta(days=30) else today
    end = add_months(start, 12) - timedelta(days=1)
    printed = veh
    if fault == "not_renewal" and cur is None:
        fault = "expired"                                  # nothing to fail to extend: make it an expired policy instead
    if fault == "expired":
        end = today - timedelta(days=rng.randint(5, 90))
        start = add_months(end, -12) + timedelta(days=1)
    elif fault == "not_renewal":
        end = cur
        start = add_months(end, -12) + timedelta(days=1)
    elif fault == "wrong_vehicle":
        printed = vehicle.generate_fake(rng)
        while printed == veh:
            printed = vehicle.generate_fake(rng)
    form = "pdf" if fault in ("encrypted", "not_insurance", "ai_misread") or doc_type == "COVER_LETTER" else "photo" if fault == "unreadable" or rng.random() < photo_rate else "pdf"
    insurer = insurer or rng.choice(("INCOME", "HARBOURLIGHT ASSURANCE", "ETIQA INSURANCE", "HL ASSURANCE"))
    policy_no = f"{insurer[:2]}-PHV-{start.year}-{rng.randint(100000, 999999)}"
    return DocSpec(doc_id, veh, printed, holder, insurer, policy_no, iso(start), None if fault == "no_expiry" else iso(end), iso(today),
                   doc_type, fault, form)


def _lines(spec: DocSpec) -> list[str]:
    """The text printed on the document, top to bottom (the title block decides the document type for the classifier)."""
    def fmt(value: str | None) -> str:
        d = parse_any(value)
        return d.strftime("%d %b %Y") if d else ""
    if spec.fault == "not_insurance":
        return [f"{spec.insurer.split()[0]} AUTO SERVICES PTE LTD", "TAX INVOICE", "", f"Invoice No: INV-{spec.doc_id}", f"Date: {fmt(spec.issue)}",
                f"Customer: {spec.holder}", f"Vehicle No: {spec.printed_vehicle}", "", "Description                     Amount",
                "Engine oil change                SGD 88.00", "Brake pad replacement           SGD 160.00", "Total                           SGD 248.00",
                "", "Thank you for your business."]
    title = "MOTOR COVER NOTE" if spec.doc_type == "COVER_LETTER" else "CERTIFICATE OF MOTOR INSURANCE"
    lines = [spec.insurer, title, "Motor Vehicles (Third-Party Risks and Compensation) Act 1960", "",
             f"{'Cover Note' if spec.doc_type == 'COVER_LETTER' else 'Certificate'} Number: {spec.policy_no}",
             f"Vehicle Registration Number: {spec.printed_vehicle}", f"Name of Policyholder: {spec.holder}", f"Insurer: {spec.insurer}",
             f"Policy Number: {spec.policy_no}", f"Effective Date of Insurance: {fmt(spec.start)}"]
    if spec.end:
        lines.append(f"Expiry Date of Insurance: {fmt(spec.end)}")
    lines += [f"Date of Issue: {fmt(spec.issue)}", "", "Limitations as to use: use for social, domestic and pleasure purposes and for",
              "the carriage of passengers for hire or reward under a private hire car booking service."]
    if spec.doc_type == "COVER_LETTER":
        lines += ["", "This cover note is valid for 30 days from the date of issue, pending the", "issue of the certificate of insurance."]
    return lines


def _pdf(lines: list[str], password: str | None = None) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    y = A4[1] - 72
    for n, line in enumerate(lines):
        c.setFont("Helvetica-Bold" if n < 2 else "Helvetica", 14 if n < 2 else 10)
        c.drawString(60, y, line)
        y -= 20 if n < 2 else 16
    c.save()
    data = buf.getvalue()
    if password is None:
        return data
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    writer.encrypt(user_password=password, owner_password=password + "-owner")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _photo(lines: list[str], rng: random.Random, unreadable: bool = False) -> bytes:
    """A phone photo of the printed page: light grey paper, a slight tilt, a little blur and noise. `unreadable` = tiny and very blurred."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    width, height = 1240, 1754
    img = Image.new("L", (width, height), 245)
    draw = ImageDraw.Draw(img)
    font, bold = ImageFont.load_default(size=30), ImageFont.load_default(size=40)
    y = 120
    for n, line in enumerate(lines):
        draw.text((90, y), line, fill=20, font=bold if n < 2 else font)
        y += 62 if n < 2 else 46
    poor = not unreadable and rng.random() < 0.5                  # half the photos are rough: low resolution, blur, a stronger tilt
    img = img.rotate(rng.uniform(-4.0, 4.0) if poor else rng.uniform(-2.0, 2.0), expand=True, fillcolor=200)
    if unreadable:
        img = img.resize((420, 600)).filter(ImageFilter.GaussianBlur(6))
    else:
        if poor:
            small = rng.uniform(0.30, 0.40)                      # tuned so about a third of rough photos get the plate misread by the OCR
            img = img.resize((int(img.width * small), int(img.height * small))).resize(img.size)
        img = img.filter(ImageFilter.GaussianBlur(rng.uniform(1.5, 1.9) if poor else rng.uniform(0.3, 0.9)))
        noise = Image.effect_noise(img.size, 12).convert("L")
        img = Image.blend(img, noise, 0.10 if poor else 0.06)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=80 if not unreadable else 40)
    return buf.getvalue()


def render(spec: DocSpec, rng: random.Random) -> bytes:
    lines = _lines(spec)
    if spec.form == "photo":
        return _photo(lines, rng, unreadable=spec.fault == "unreadable")
    return _pdf(lines, password=LOCK_PASSWORD if spec.fault == "encrypted" else None)
