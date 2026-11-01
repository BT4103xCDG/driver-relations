import random
from pathlib import Path

import pandas as pd
import pytest

from cdg_common import nric, vehicle

DATA = Path(__file__).resolve().parents[2] / "PHC Insurance Update" / "misc" / "VF Report Data.xlsx"


@pytest.mark.parametrize("value", ["S1234567D", "s1234567d", " S1234567D "])
def test_known_valid_nric(value):
    assert nric.is_valid(value)


@pytest.mark.parametrize("value", ["S1234567A", "S123456D", "X1234567D", "", None, "S801XXXXX"])
def test_invalid_nric(value):
    assert not nric.is_valid(value)


@pytest.mark.parametrize("prefix", ["S", "T", "F", "G", "M"])
def test_generated_nrics_validate_for_every_prefix(prefix):
    rng = random.Random(7)
    assert all(nric.is_valid(nric.generate_fake(rng, prefix=prefix)) for _ in range(50))


def test_birth_year_picks_prefix():
    assert nric.generate_fake(random.Random(1), birth_year=2003).startswith("T03")
    assert nric.generate_fake(random.Random(1), birth_year=1983).startswith("S83")


def test_masking():
    assert nric.mask("S1234567D") == "S123XXXXX"
    assert nric.is_masked("S801XXXXX") and not nric.is_masked("S1234567D")
    assert nric.mask("S801XXXXX") == "S801XXXXX"


@pytest.mark.parametrize("plate", ["SMH3292H", "SFB2552D", "smh 3292 h", "SHD2089R"])
def test_valid_plates(plate):
    assert vehicle.is_valid_reg(plate)


@pytest.mark.parametrize("plate", ["SMH3292A", "SYN9001X", "SMH329H", "12345", "", None])
def test_invalid_plates(plate):
    assert not vehicle.is_valid_reg(plate)


@pytest.mark.skipif(not DATA.exists(), reason="the real sample report is never uploaded to Databricks")
def test_real_report_plates_pass_checksum():
    """49 of the 50 real plates in VF Report Data.xlsx validate; SJXS460C is a non-standard format (data finding)."""
    df = pd.read_excel(DATA, sheet_name="PHC Insurance", dtype=str)
    failures = [p for p in df.VEH_REGN if not vehicle.is_valid_reg(p)]
    assert failures == ["SJXS460C"]


def test_generated_plates_validate():
    rng = random.Random(3)
    assert all(vehicle.is_valid_reg(vehicle.generate_fake(rng)) for _ in range(200))


def test_find_plates_in_free_text():
    text = "Hi, my car SMH 3292 H and also sfb2552d, thanks. Ref ABC"
    assert vehicle.find_plates(text) == ["SMH3292H", "SFB2552D"]


@pytest.mark.parametrize("raw,expected", [
    ("SF825520", ("SFB2552D", True)),     # real OCR error from Income.png: B->8, D->0
    ("SMH329ZH", ("SMH3292H", True)),
    ("SMH3292H", ("SMH3292H", False)),
    ("SYN9001X", (None, False)),
    ("", (None, False)),
])
def test_ocr_repair(raw, expected):
    assert vehicle.repair_ocr(raw) == expected
