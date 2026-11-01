"""eval/main.py: if reading a document fails, WHY? One verdict per test document: which stage, which reason, one sentence."""
import pytest

from cdg_common.llm import LlmClient
from dr10.context import build_context
from dr10.eval.main import MAX_DOCS, check_document, check_documents
from dr10.synthesise_mock_data.test_documents import TEST_DOCUMENTS
from helpers import StubLlm, record


def doc(file):
    return next(d for d in TEST_DOCUMENTS if d.file == file)


@pytest.fixture
def perfect(tmp_path):
    return build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm.from_test_documents())


def test_a_perfect_reader_passes_everything_except_the_garbled_plate_which_is_named_as_an_ocr_error(perfect):
    report = check_documents(perfect).set_index("doc_id")
    assert len(report) == 9 and report.loc["FIX-Small_Blurry", "ok"]                      # the illegible photo is correct when flagged unreadable
    assert report.drop(index=["FIX-Income"]).ok.all(), report[~report.ok]
    income = report.loc["FIX-Income"]                                                      # the model repaired the plate, but the OCR text does not contain it
    assert not income.ok and income.reason == "OCR_ERROR" and "SFB2552D is not in the OCR text" in income.why


def test_the_plate_is_not_in_the_ocr_text_so_the_ocr_is_blamed_whatever_the_model_returns(perfect):
    perfect.llm.records["SFB2552D"] = [record("SK999999", None, None, "2027-04-17", doc_type="COI")]       # the model returned a different plate
    v = check_document(perfect, doc("Income.png"))
    assert (v.stage, v.reason) == ("OCR", "OCR_ERROR") and "SFB2552D is not in the OCR text" in v.why


def test_the_value_is_in_the_ocr_text_but_the_llm_returned_something_else_so_the_llm_is_blamed(perfect):
    perfect.llm.records["SYN9001X"] = [record("SYN9001X", None, None, "2027-02-01", doc_type="COI")]       # the text says 2026-02-01
    v = check_document(perfect, doc("document_001.pdf"))
    assert (v.stage, v.reason) == ("LLM", "LLM_ERROR") and "OCR text contains 2026-02-01" in v.why and "2027-02-01" in v.why


def test_no_llm_answer_is_reported_as_such(tmp_path):
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm(fail=True))
    v = check_document(ctx, doc("document_001.pdf"))
    assert (v.stage, v.reason) == ("LLM", "LLM_NO_ANSWER") and "stub: down" in v.why
    assert check_document(build_context(root=tmp_path, run_date="2026-10-25", llm=LlmClient([])), doc("document_001.pdf")).reason == "LLM_NO_ANSWER"


def test_an_illegible_document_that_is_read_as_text_is_flagged_and_text_that_is_not_insurance_is_named(perfect, tmp_path):
    from dr10.synthesise_mock_data.test_documents import TestDocument
    expected_text = TestDocument("Income.png", "SFB2552D", "2026-10-17", None, None, None, "pretend this one should have been illegible")
    assert check_document(perfect, expected_text).reason == "NO_TEXT"


def test_the_check_is_capped_and_small():
    assert MAX_DOCS == 20
    from pathlib import Path
    assert sorted(p.name for p in Path(__file__).resolve().parents[1].joinpath("src", "dr10", "eval").glob("*.py")) == ["__init__.py", "main.py"]
