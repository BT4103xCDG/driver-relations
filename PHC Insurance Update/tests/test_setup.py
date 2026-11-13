"""The setup phase: load the mock FMS records and put the nine test documents in the mailbox. Nothing is generated."""
from pathlib import Path

import pandas as pd

from dr10.paths import MOCK_DATA_DIR, TEST_PACK_DIR
from dr10.pipeline import setup
from dr10.synthesise_mock_data.test_documents import TEST_DOCUMENTS


def test_setup_loads_the_mock_records_and_emails_the_nine_documents(ctx):
    out = setup(ctx)
    assert out["fms"]["loaded"] and out["fms"]["vehicles"] == 311 and out["documents"] == {"documents": 9, "delivered": 9} and out["cases"]["fms_query"]["rows"] == 77
    inbox = ctx.mailbox.fetch_new()
    assert len(inbox) == 9 and all(len(m.attachments) == 1 for m in inbox)
    for message, doc in zip(sorted(inbox, key=lambda m: m.message_id), TEST_DOCUMENTS):
        assert f"[{doc.case_id}]" in message.subject and message.attachments[0].filename == doc.file
        assert message.attachments[0].data == Path(doc.path).read_bytes()


def test_setup_is_idempotent_and_a_reset_reloads_only_the_database(ctx):
    setup(ctx)
    again = setup(ctx)
    assert again["fms"]["loaded"] is False and again["documents"]["delivered"] == 0 and ctx.mailbox.count("in") == 9
    assert again["cases"]["fms_query"]["cases"]["created"] == 0 and sum(again["cases"]["reminders"].values()) == 0
    assert setup(ctx, reset=True)["fms"]["loaded"] is True and ctx.mailbox.count("in") == 9


def test_every_test_document_exists_and_its_vehicle_and_case_are_in_the_mock_records(ctx):
    setup(ctx)
    assert len(TEST_DOCUMENTS) <= 20 and all(Path(d.path).exists() and Path(d.path).parent == TEST_PACK_DIR for d in TEST_DOCUMENTS)
    for doc in TEST_DOCUMENTS:
        policy = ctx.fms.get_policy(doc.case_vehicle)
        assert policy is not None and policy["INS_EXPIRY"] == doc.fms_expiry, doc.doc_id             # so the case id in the email subject really exists


def test_the_mock_data_files_are_plain_csv_the_user_can_edit():
    files = sorted(p.name for p in (MOCK_DATA_DIR / "fms").glob("*.csv"))
    assert files == ["drivers.csv", "insurance_policies.csv", "vehicles.csv"]
    assert list(pd.read_csv(MOCK_DATA_DIR / "fms" / "vehicles.csv").columns) == ["VEH_REGN", "fleet_type", "current_driver_id", "app_logged_in"]


def test_no_script_in_the_project_generates_documents_or_records():
    src = Path(__file__).resolve().parents[1] / "src" / "dr10" / "synthesise_mock_data"
    assert sorted(p.name for p in src.glob("*.py")) == ["__init__.py", "main.py", "test_documents.py"]
    assert "reportlab" not in (src / "main.py").read_text() and "random" not in (src / "main.py").read_text()
