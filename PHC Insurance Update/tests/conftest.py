from types import SimpleNamespace

import pytest

from dr10.context import build_context


@pytest.fixture(autouse=True, scope="session")
def local_tables_only():
    """Tests always use the local parquet store, also when they run on Databricks (they must never write to the real Delta tables)."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("dr10.context._on_spark", lambda: False)
        yield


@pytest.fixture
def ctx(tmp_path):
    """A fresh simulated world rooted in a temp folder, clock set to 2026-10-25, with a stub LLM (no network)."""
    from helpers import StubLlm
    return build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm())


@pytest.fixture
def small_fleet(ctx):
    """The mock FMS records (mock_data/fms/*.csv) loaded by the setup phase."""
    from dr10.synthesise_mock_data.main import load_mock_fms
    load_mock_fms(ctx)
    return SimpleNamespace(vehicles=ctx.fms.table("vehicles"))


@pytest.fixture(scope="session")
def mail_world(tmp_path_factory):
    """The whole daily run on the real setup data: setup -> FMS query -> ingest the nine test documents -> OCR -> markdown -> (stub) LLM.
    OCR runs once for the whole test session."""
    from helpers import StubLlm
    from dr10.ocr_extraction.main import extract_pending
    from dr10.ingestion.mail_ingest import ingest_mail
    from dr10.ingestion.main import run_fms_query
    from dr10.synthesise_mock_data.main import setup

    ctx = build_context(root=tmp_path_factory.mktemp("mailworld"), run_date="2026-10-25", llm=StubLlm.from_test_documents())
    setup(ctx)
    run_fms_query(ctx)
    ingest = ingest_mail(ctx)
    extract = extract_pending(ctx)
    return ctx, ingest, extract
