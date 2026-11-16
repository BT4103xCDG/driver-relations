"""Regression tests for OCR robustness. These run OCR in a child process: a native crash must fail the test, not kill pytest."""
import subprocess
import sys
from pathlib import Path

import pytest

PHOTO = Path(__file__).parent / "data" / "phone_photo_1551x2017.jpg"
SRC = str(Path(__file__).resolve().parents[1] / "src")
COMMON = str(Path(__file__).resolve().parents[2] / "Common")

pytestmark = pytest.mark.skipif(not PHOTO.exists(), reason="the photo is git-ignored like the test pack (it shows an insurer's logo): get tests/data/ from a teammate")


def _run(code: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-X", "faulthandler", "-c", code], capture_output=True, text=True, timeout=300,
                          env={"PYTHONPATH": f"{COMMON}:{SRC}", "PATH": "/usr/bin:/bin"})


def test_readonly_pil_arrays_no_longer_crash_the_ocr_engine():
    """Bug: np.asarray(PIL image) is read-only and made RapidOCR's cv2.resize segfault on this photo (a 'poison document')."""
    done = _run(f"""
import warnings; warnings.filterwarnings('ignore')
from dr10.ocr_extraction.ocr import read_document
doc = read_document({str(PHOTO)!r})
print('LINES', len(doc.lines))
""")
    assert done.returncode == 0, f"OCR crashed (exit {done.returncode}):\n{done.stderr[-1500:]}"
    assert "LINES" in done.stdout and int(done.stdout.split("LINES")[1]) > 10


def test_the_photo_is_read_without_error_flags():
    done = _run(f"""
import warnings; warnings.filterwarnings('ignore')
from dr10.ocr_extraction.ocr import read_document
d = read_document({str(PHOTO)!r}); print('ERR', d.error, 'CHARS', d.n_chars)
""")
    assert done.returncode == 0 and "ERR None" in done.stdout
