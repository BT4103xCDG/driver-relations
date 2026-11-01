"""INS-6 end to end on the nine test documents: email -> matched case -> OCR -> markdown file -> LLM fields.

The LLM is a stub that answers with the truth once it finds the vehicle in the markdown it is shown, so these tests check OCR, markdown,
classification, matching and plumbing. Whether the REAL model reads correctly is what eval/main.py and scripts/ocr_check.py answer (live key).
"""
from pathlib import Path


from dr10.context import build_context
from dr10.ocr_extraction.fields import extraction_from_json
from dr10.ocr_extraction.main import SILVER, extract_document, extract_pending
from dr10.ingestion import mail_ingest
from dr10.paths import TEST_PACK_DIR
from dr10.synthesise_mock_data.test_documents import TEST_DOCUMENTS
from helpers import StubLlm


def bronze(ctx):
    return ctx.store.require(mail_ingest.BRONZE_DOCS)


def test_every_document_email_is_ingested_once_and_matched_to_its_case(mail_world):
    ctx, ingest, extract = mail_world
    assert ingest["messages"] == 9 and ingest["documents"] == 9 and ingest["matched"] == 9 and ingest["unmatched"] == 0
    assert mail_ingest.ingest_mail(ctx)["messages"] == 0                                           # a re-run reads nothing
    b = bronze(ctx)
    assert b.doc_key.is_unique and set(b.matched_case_id) == {d.case_id for d in TEST_DOCUMENTS} and (b.match_method == "token").all()


def test_each_readable_document_gets_a_markdown_file_and_unreadable_ones_cost_no_tokens(mail_world):
    ctx, _, extract = mail_world
    silver = ctx.store.require(SILVER)
    assert len(silver) == 9 and extract["extracted"] == 9 and extract["unreadable"] >= 1
    readable = silver[~silver["flags"].fillna("").str.contains("UNREADABLE|ENCRYPTED")]
    assert len(readable) == 8 and readable.markdown_uri.notna().all() and all(Path(u).exists() for u in readable.markdown_uri)
    md = Path(readable.markdown_uri.iloc[0]).read_text()
    assert md.startswith("# ") and "## Page 1" in md
    assert len(ctx.llm.calls) == len(readable[readable.doc_type != "OTHER"]) <= 8                    # one LLM call per readable insurance document


def test_the_extractions_table_has_the_fields_and_no_merge_pipeline_columns(mail_world):
    ctx, _, extract = mail_world
    silver = ctx.store.require(SILVER)
    for col in ("doc_key", "doc_type", "vehicle_no", "policy_holder", "insurer", "policy_no", "start", "end", "issue", "flags", "markdown_uri", "extraction_json"):
        assert col in silver.columns
    assert not {"vehicle_no_agree", "vehicle_no_rules", "source", "ocr_conf_model", "private_hire", "named_driver", "insurer_approved"} & set(silver.columns)
    assert extraction_from_json(silver.extraction_json.iloc[0]).fields["vehicle_no"] == silver.vehicle_no.iloc[0]
    assert extract_pending(ctx)["extracted"] == 0                                                   # nothing is read twice


def test_ocr_and_markdown_keep_the_vehicle_number_and_expiry_the_llm_needs(mail_world):
    ctx, _, _ = mail_world
    silver = ctx.store.require(SILVER).set_index("doc_key")
    b = bronze(ctx).set_index("filename")
    legible = [d for d in TEST_DOCUMENTS if d.doc_type is not None]
    vehicle_ok = [silver.loc[b.loc[d.file, "doc_key"], "vehicle_no"] == d.vehicle_no for d in legible]
    end_ok = [silver.loc[b.loc[d.file, "doc_key"], "end"] == d.end for d in legible]
    assert sum(vehicle_ok) >= 7 and sum(end_ok) >= 7, (vehicle_ok, end_ok)                           # the stub finds the vehicle in the markdown, so OCR + markdown kept it
    grounded = [extraction_from_json(silver.loc[b.loc[d.file, "doc_key"], "extraction_json"]).grounded.get("end") for d in legible if d.end]
    assert sum(bool(g) for g in grounded) >= len(grounded) - 1


def test_the_income_scan_prints_the_plate_in_a_way_ocr_garbles_so_it_is_not_grounded(mail_world):
    ctx, _, _ = mail_world
    row = bronze(ctx).set_index("filename").loc["Income.png"]
    ex = extraction_from_json(ctx.store.require(SILVER).set_index("doc_key").loc[row.doc_key, "extraction_json"])
    assert ex.fields["vehicle_no"] in ("SFB2552D", None) and ex.grounded["vehicle_no"] is False         # (the OCR text of this photo differs between machines; the plate is never literally in it)
    assert ex.grounded["end"] in (True, False)


def test_the_blurry_photo_is_flagged_unreadable_and_the_cover_notes_are_recognised(mail_world):
    ctx, _, _ = mail_world
    b, silver = bronze(ctx).set_index("filename"), ctx.store.require(SILVER).set_index("doc_key")
    assert "UNREADABLE" in silver.loc[b.loc["Small_Blurry.png", "doc_key"], "flags"]
    assert silver.loc[b.loc["Etiqa_Cover_Letter.png", "doc_key"], "doc_type"] == "COVER_LETTER" and silver.loc[b.loc["document_001.pdf", "doc_key"], "doc_type"] == "COI"


def test_tokenless_mail_from_an_unknown_sender_is_matched_by_the_plate_inside_the_document(tmp_path):
    from cdg_common.adapters import Attachment, EmailMessage
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm.from_test_documents())
    from dr10.ingestion.main import run_fms_query
    from dr10.synthesise_mock_data.main import load_mock_fms
    load_mock_fms(ctx)
    run_fms_query(ctx)
    doc = next(d for d in TEST_DOCUMENTS if d.file == "document_003.pdf")                          # SYN9003X
    ctx.mailbox.deliver(EmailMessage("<stranger-1@mail.example>", "stranger.relative@gmail.com", [], "my car insurance", "Please see attached.",
                                     "2026-10-26T09:00:00", [Attachment("insurance.pdf", "application/pdf", Path(doc.path).read_bytes())]))
    mail_ingest.ingest_mail(ctx)
    assert extract_pending(ctx)["plate_matched"] == 1
    row = bronze(ctx).set_index("message_id").loc["<stranger-1@mail.example>"]
    assert row.match_method == "document_plate" and row.matched_case_id == doc.case_id


def test_a_text_only_reply_is_stored_without_extraction(ctx):
    from cdg_common.adapters import EmailMessage
    ctx.mailbox.deliver(EmailMessage("<text-only-1@mail.example>", "someone@example.com", [], "Re: [DR10-X-NEW] renewal", "Renewed with Etiqa, valid till 31/12/2027", "2026-10-26T10:00:00", []))
    mail_ingest.ingest_mail(ctx)
    row = bronze(ctx).iloc[0]
    assert row.kind == "MESSAGE" and row.status == "UNMATCHED" and bool(row.extracted)
    assert extract_pending(ctx)["extracted"] == 0 and (ctx.store.read(SILVER) is None or ctx.store.read(SILVER).empty)


def test_when_no_llm_answers_the_document_is_flagged_for_an_officer_not_rejected(tmp_path):
    out = extract_document(TEST_PACK_DIR / "document_001.pdf", "FIX-1", StubLlm(fail=True), tmp_path / "md")
    assert out.flags == ["EXTRACTION_FAILED"] and out.doc_type == "COI" and Path(out.markdown_uri).exists()
    assert extract_document(TEST_PACK_DIR / "document_001.pdf", "FIX-1", None, tmp_path / "md").flags == ["EXTRACTION_FAILED"]


def test_the_classifier_survives_run_together_ocr_text():
    """The same photo reads 'MOTOR COVER NOTE' on one machine and 'MOTORCOVERNOTE' on another (Databricks): both are a cover note."""
    from dr10.ocr_extraction.classify import classify
    spaced = "eTiQa\nMOTOR COVER NOTE\nThe Insured having proposed for insurance in respect of the vehicle\nRegistration No. SNR5817S\nPeriod of Insurance"
    squashed = "eTiQa\nMOTORCOVERNOTE\nTheInsuredhavingproposedforinsuranceinrespectofthevehicle\nRegistrationNo.SNR5817S\nPeriodofInsurance"
    assert classify(spaced)[0] == classify(squashed)[0] == "COVER_LETTER"
    assert classify("Uincome\nCertificateofInsurance\nPolicyholder YATTNRIDE\nVehicle SFB2552D")[0] == "COI"
    assert classify("PAYSLIP October 2026\nBasic salary 3,000.00\nCPF 600.00")[0] == "OTHER"
    assert classify("TAS8")[0] == "OTHER"


def test_a_stored_file_that_has_gone_missing_is_reported_not_a_crash(tmp_path):
    from dr10.synthesise_mock_data.main import setup
    ctx = build_context(root=tmp_path, run_date="2026-10-25", llm=StubLlm.from_test_documents())
    setup(ctx)
    mail_ingest.ingest_mail(ctx)
    row = bronze(ctx).set_index("filename").loc["document_003.pdf"]
    Path(row.file_uri).unlink()                                                    # e.g. it was on another compute's local disk
    counts = extract_pending(ctx)
    assert counts["missing_file"] == 1 and counts["extracted"] == 9
    ex = extraction_from_json(ctx.store.require(SILVER).set_index("doc_key").loc[row.doc_key, "extraction_json"])
    assert ex.flags == ["UNREADABLE"] and ex.note.startswith("file not found")


def test_a_message_the_mailbox_hands_over_again_is_not_ingested_twice(tmp_path):
    """A fresh compute rebuilds the mock mailbox with the same message ids while the tables persist (Databricks): nothing is stored twice."""
    from cdg_common.storage import LocalTableStore
    from dr10.synthesise_mock_data.main import setup
    store = LocalTableStore(tmp_path / "tables")
    first = build_context(root=tmp_path / "compute1", run_date="2026-10-25", llm=StubLlm.from_test_documents(), store=store)
    setup(first)
    assert mail_ingest.ingest_mail(first)["documents"] == 9 and extract_pending(first)["extracted"] == 9
    second = build_context(root=tmp_path / "compute2", run_date="2026-10-25", llm=StubLlm.from_test_documents(), store=store)       # new compute, same tables
    setup(second)
    assert second.mailbox.count("in") == 9
    again = mail_ingest.ingest_mail(second)
    assert again["messages"] == 0 and again["duplicates"] == 0 and len(bronze(second)) == 9 and bronze(second).doc_key.is_unique
    assert extract_pending(second)["extracted"] == 0
