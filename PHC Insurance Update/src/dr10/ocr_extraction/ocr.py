"""Turn a PDF / image into lines of text with a confidence per line (INS-6).

Digital PDFs use their text layer (confidence 1.0). Scanned PDFs and photos are rendered and run through an OCR
engine (RapidOCR: a plain pip install, so it also works on serverless where Tesseract cannot be installed). Words in
the same visual row are joined with three spaces, so label/value pairs in tables survive as 'Label   Value'.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from PIL import Image


class EncryptedDocument(Exception):
    pass


@dataclass
class Line:
    text: str
    conf: float
    page: int = 1
    y: float = 0.0
    x: float = 0.0


@dataclass
class DocText:
    lines: list[Line] = field(default_factory=list)
    engine: str = ""
    pages: int = 0
    error: str | None = None

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    @property
    def n_chars(self) -> int:
        return sum(len(line.text.strip()) for line in self.lines)

    @property
    def mean_conf(self) -> float:
        total = sum(len(line.text) for line in self.lines)
        return sum(line.conf * len(line.text) for line in self.lines) / total if total else 0.0


class OcrEngine(Protocol):
    name: str

    def read(self, image: Image.Image) -> list[tuple[float, float, float, float, str, float]]:
        """Return (x0, y0, x1, y1, text, confidence) boxes."""


def _padded_rgb_array(image: Image.Image):
    """RGB pixels in a buffer with slack bytes after the data.

    Workaround for a native crash: cv2.resize (used inside RapidOCR's detector) reads past the end of a freshly allocated
    image array and segfaults for some sizes (reproduced with a 2017x1551 phone photo on opencv 4.14 and 5.0, numpy 2.5; a
    view into a larger buffer never crashes). One such 'poison' photo would otherwise kill the whole mail job.
    See tests/test_ocr_regression.py.
    """
    import numpy as np
    arr = np.asarray(image.convert("RGB"))
    buffer = np.empty(arr.nbytes + 4096, dtype=np.uint8)
    padded = buffer[: arr.nbytes].reshape(arr.shape)
    padded[...] = arr
    return padded


class RapidOcrEngine:
    name = "rapidocr"
    _instance = None

    def read(self, image: Image.Image):
        if RapidOcrEngine._instance is None:
            from rapidocr_onnxruntime import RapidOCR
            RapidOcrEngine._instance = RapidOCR()
        result, _ = RapidOcrEngine._instance(_padded_rgb_array(image))
        boxes = []
        for box, text, conf in result or []:
            xs, ys = [p[0] for p in box], [p[1] for p in box]
            boxes.append((min(xs), min(ys), max(xs), max(ys), text, float(conf)))
        return boxes


_ENGINES: dict[str, OcrEngine] = {}


def get_engine(name: str = "rapidocr") -> OcrEngine:
    if name not in _ENGINES:
        if name != "rapidocr":
            raise KeyError(f"unknown OCR engine {name!r}")
        _ENGINES[name] = RapidOcrEngine()
    return _ENGINES[name]


def preprocess(image: Image.Image) -> Image.Image:
    """Upscale small pictures. (A contrast stretch was tried and removed: measured on 35 scanned corpus documents it lowered
    vehicle-number recall from 97.1% to 91.4% because it thinned the text; plain upscaling matches the raw image.)"""
    img = image.convert("RGB")
    if min(img.size) < 900:
        scale = 900 / min(img.size)
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
    return img


def _group_rows(boxes, page: int, min_conf: float) -> list[Line]:
    """Merge boxes that share a visual row into one line, left to right.

    Two boxes are on the same row when their vertical extents overlap by at least 40% of the shorter one (more robust to a
    bold value next to a plain label than comparing centres)."""
    boxes = [b for b in boxes if b[5] >= min_conf and b[4].strip()]
    boxes.sort(key=lambda b: ((b[1] + b[3]) / 2, b[0]))
    rows: list[dict] = []
    for box in boxes:
        y0, y1 = box[1], box[3]
        target = None
        for row in reversed(rows[-3:]):
            overlap = min(y1, row["y1"]) - max(y0, row["y0"])
            if overlap >= 0.4 * min(y1 - y0, row["y1"] - row["y0"]):
                target = row
                break
        if target is None:
            rows.append({"y0": y0, "y1": y1, "boxes": [box]})
        else:
            target["boxes"].append(box)
            target["y0"], target["y1"] = min(target["y0"], y0), max(target["y1"], y1)
    rows.sort(key=lambda r: (r["y0"] + r["y1"]) / 2)
    lines = []
    for row in rows:
        row_boxes = sorted(row["boxes"], key=lambda b: b[0])
        text = "   ".join(b[4].strip() for b in row_boxes)
        lines.append(Line(text, sum(b[5] for b in row_boxes) / len(row_boxes), page, (row["y0"] + row["y1"]) / 2, row_boxes[0][0]))
    return lines


def _ocr_image(image: Image.Image, page: int, engine: OcrEngine, min_conf: float) -> list[Line]:
    return _group_rows(engine.read(preprocess(image)), page, min_conf)


def read_document(path: str | Path, min_conf: float = 0.5, min_chars: int = 40, engine: str = "rapidocr",
                  password: str | None = None) -> DocText:
    """Read a PDF or image. Raises EncryptedDocument for a PDF that needs a password we do not have."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _read_pdf(path, min_conf, min_chars, engine, password)
    if suffix in (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"):
        try:
            with Image.open(path) as img:
                img.load()
                lines = _ocr_image(img, 1, get_engine(engine), min_conf)
        except Exception as err:                                    # unreadable file, not a crash
            return DocText(engine=engine, pages=1, error=f"{type(err).__name__}: {err}")
        return DocText(lines, engine, 1)
    return DocText(engine="none", error=f"unsupported file type {suffix!r}")


def _read_pdf(path: Path, min_conf: float, min_chars: int, engine_name: str, password: str | None) -> DocText:
    import pdfplumber
    from pypdf import PdfReader

    reader = PdfReader(path)
    if reader.is_encrypted and reader.decrypt(password or "") == 0:
        raise EncryptedDocument(path.name)
    try:
        with pdfplumber.open(path, password=password or "") as pdf:
            lines: list[Line] = []
            for n, page in enumerate(pdf.pages, start=1):
                for k, text in enumerate((page.extract_text() or "").splitlines()):
                    if text.strip():
                        lines.append(Line(text.strip(), 1.0, n, float(k), 0.0))
            if sum(len(line.text) for line in lines) >= min_chars:
                return DocText(lines, "pdf_text", len(pdf.pages))
            engine, lines = get_engine(engine_name), []                # image-only PDF: render and OCR
            for n, page in enumerate(pdf.pages, start=1):
                lines += _ocr_image(page.to_image(resolution=200).original, n, engine, min_conf)
            return DocText(lines, engine_name, len(pdf.pages))
    except EncryptedDocument:
        raise
    except Exception as err:
        return DocText(engine="pdf", error=f"{type(err).__name__}: {err}")
