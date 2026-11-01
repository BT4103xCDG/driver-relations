"""OCR lines -> a small markdown file. The model reads this instead of raw OCR output, so label / value pairs and tables stay readable."""
from __future__ import annotations

import re
from pathlib import Path

from .ocr import DocText

_GAP = re.compile(r"\s{3,}")


def to_markdown(doc: DocText, title: str = "") -> str:
    out = [f"# {title}"] if title else []
    page = 0
    for line in doc.lines:
        if line.page != page:
            page = line.page
            out.append(f"\n## Page {page}\n")
        cells = [c.strip() for c in _GAP.split(line.text.strip()) if c.strip()]
        if len(cells) >= 2:
            out.append("| " + " | ".join(cells) + " |")            # 'Label   Value' rows become table rows
        elif cells:
            out.append(cells[0])
    return "\n".join(out).strip() + "\n"


def save_markdown(text: str, folder: Path, doc_key: str) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (re.sub(r"[^A-Za-z0-9._-]+", "_", doc_key).strip("_")[:100] + ".md")
    path.write_text(text, encoding="utf-8")
    return str(path)
