"""The email-exchange simulation (simulation/dr10_sim): generated documents, drivers replying, officers approving, over simulated days."""
import random
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "simulation"))

from dr10 import states                                                    # noqa: E402
from dr10.validate_insurance.checks import active_checks                   # noqa: E402
from dr10.context import build_context                                     # noqa: E402
from dr10.ocr_extraction.classify import classify                          # noqa: E402
from dr10.ocr_extraction.ocr import read_document                          # noqa: E402
from dr10_sim.documents import FAULTS, make_spec, render                   # noqa: E402
from dr10_sim.main import new_scenario, report, run                        # noqa: E402
from dr10_sim.reader import TruthReader                                    # noqa: E402

TODAY = date(2026, 10, 25)


def _spec(fault, doc_type="COI", photo_rate=0.0, seed=1):
    return make_spec(random.Random(seed), "SIM00001", "SMH3292H", "TAN AH KOW", "INCOME", "2026-11-10", TODAY, doc_type, fault, photo_rate)


def test_a_renewal_starts_the_day_after_the_current_expiry_and_runs_a_year():
    spec = _spec("clean")
    assert (spec.start, spec.end, spec.printed_vehicle, spec.form) == ("2026-11-11", "2027-11-10", "SMH3292H", "pdf")


@pytest.mark.parametrize("fault", FAULTS)
def test_every_fault_changes_what_the_document_prints_or_how_it_is_sent(fault):
    spec = _spec(fault)
    assert spec.fault == fault and spec.expected_routes == {states.RESUBMISSION_REQUESTED}
    changed = {"expired": lambda: spec.end < TODAY.isoformat(), "wrong_vehicle": lambda: spec.printed_vehicle != "SMH3292H",
               "no_expiry": lambda: spec.end is None, "not_renewal": lambda: spec.end == "2026-11-10", "encrypted": lambda: spec.form == "pdf",
               "unreadable": lambda: spec.form == "photo", "not_insurance": lambda: spec.form == "pdf"}
    assert changed[fault]()


def test_generated_files_read_back_as_the_pipeline_expects(tmp_path):
    rng = random.Random(3)
    for fault, expected in (("clean", "COI"), ("not_insurance", "OTHER")):
        path = tmp_path / f"{fault}.pdf"
        path.write_bytes(render(_spec(fault), rng))
        text = read_document(path).text
        assert classify(text)[0] == expected and ("SMH3292H" in text)
    cover = tmp_path / "cover.pdf"
    cover.write_bytes(render(_spec("clean", "COVER_LETTER"), rng))
    assert classify(read_document(cover).text)[0] == "COVER_LETTER"
    from pypdf import PdfReader
    locked = render(_spec("encrypted"), rng)
    import io
    reader = PdfReader(io.BytesIO(locked))
    assert reader.is_encrypted and reader.decrypt("") == 0                   # what mail ingestion tests: a blank password does not open it


@pytest.fixture(scope="module")
def scenario(tmp_path_factory):
    root = tmp_path_factory.mktemp("scenario")

    def build():
        return build_context(root=root, run_date="2026-10-25", llm=TruthReader(root))
    ctx = new_scenario(build, "2026-10-25", seed=11)
    result = run(ctx, 14)
    return root, ctx, result


def test_drivers_and_the_department_exchange_emails_both_ways(scenario):
    _, ctx, result = scenario
    rep = result["report"]
    sent = rep["emails"]["department_to_drivers"]
    assert sent["ask"] > 0 and sent["ack"] > 0 and rep["emails"]["drivers_to_department"] > 0
    assert rep["cases"].get(states.CLOSED, 0) > 0 and len(result["days"]) == 14 and rep["last_day"] == "2026-11-07"


def test_no_faulty_document_is_ever_auto_verified_and_no_vehicle_lapses_unhandled(scenario):
    rep = scenario[2]["report"]
    docs = rep["generated_documents"]
    assert docs["routed"] > 0 and docs["false_accepts"] == 0 and docs["route_as_expected"] == 1.0
    assert rep["compliance_gaps"] == 0


def test_silent_drivers_end_on_the_call_list_not_closed(scenario):
    from dr10_sim.state import ScenarioState
    root, ctx, _ = scenario
    silent = {veh for veh, d in ScenarioState(root).drivers.items() if d["profile"] == "silent"}
    statuses = {c["subject_key"]: c["status"] for c in ctx.casebook().all() if c["subject_key"] in silent}
    assert silent and states.CLOSED not in statuses.values()


def test_the_emails_tab_shows_every_email_both_ways_tied_to_its_case(scenario):
    from dr10_sim import emails
    _, ctx, result = scenario
    mail = emails.exchange(ctx)
    rep = result["report"]["emails"]
    assert (mail["direction"] == emails.OUT).sum() == sum(rep["department_to_drivers"].values())
    unread = result["days"][-1]["drivers"]["replies_sent"]                 # sent on the last day: tomorrow's daily run would read them
    assert (mail["direction"] == emails.IN).sum() == rep["drivers_to_department"] - unread and mail["case_id"].notna().all()
    assert mail["ts"].is_monotonic_increasing and "other" not in set(mail["kind"])
    assert mail["day"].str.match(r"\d{4}-\d{2}-\d{2}$").all() and mail["time"].str.match(r"\d{2}:\d{2}$").all()   # every email is dated
    rejected = mail[mail["outcome"].fillna("").str.startswith(states.RESUBMISSION_REQUESTED)]
    if len(rejected):                                                      # a rejected document is followed by a resubmission email to that driver
        case = rejected.iloc[0]["case_id"]
        after = mail[(mail["case_id"] == case) & (mail["ts"] > rejected.iloc[0]["ts"])]
        assert {"resubmission request", "locked PDF"} & set(after["kind"])
    convs = emails.conversations(mail, {c["case_id"]: c["status"] for c in ctx.casebook().all()})
    assert convs["case_id"].is_unique and not convs.loc[convs["status"] == states.CLOSED, "awaiting driver"].any()
    assert emails.daily_volume(mail).values.sum() == len(mail)
    att = next(a for atts in mail["attachments"] for a in atts if a["file_uri"])
    assert emails.preview_file(att["file_uri"])[:4] == b"\x89PNG" and len(emails.checks_for(ctx, att["doc_key"])) == len(active_checks(ctx.config))


def test_the_email_filters(scenario):
    from datetime import date

    from dr10_sim import emails
    mail = emails.exchange(scenario[1])
    day = mail["day"].iloc[len(mail) // 2]
    one_day = emails.filter_emails(mail, date.fromisoformat(day), date.fromisoformat(day))
    assert len(one_day) and (one_day["day"] == day).all()
    assert (emails.filter_emails(mail, directions=[emails.IN])["direction"] == emails.IN).all()
    assert emails.filter_emails(mail, with_attachment=True)["attachment"].notna().all()
    veh = mail["vehicle"].dropna().iloc[0]
    assert (emails.filter_emails(mail, text=veh.lower())["vehicle"] == veh).all()
    assert emails.filter_emails(mail, outcomes=[states.AUTO_VERIFIED])["outcome"].str.startswith(states.AUTO_VERIFIED).all()
    assert emails.filter_emails(mail, review_only=True)["needs_review"].all()


def test_the_baseline_compares_officer_time_per_case_with_the_manual_range(scenario, tmp_path):
    from dr10_sim import baseline
    _, ctx, result = scenario
    r = baseline.compute(ctx)
    m = r["minutes_per_case"]
    assert (m["manual_low"], m["manual_high"]) == (1.92, 3.2)                # 2 officers x 8 h for 500 / 300 cases
    assert r["cases"] > 0 and r["documents_handled"] == result["report"]["generated_documents"]["routed"]
    assert 0 < m["pipeline_documents_only"] <= m["pipeline"] and abs(sum(r["routes"].values()) - 1) < 0.01
    minutes = r["officer_minutes"]
    assert minutes["phone_calls"] == r["call_tasks"] * 3.0 and abs(minutes["total"] - (minutes["review"] + minutes["bulk_approve"] + minutes["phone_calls"])) < 0.2
    assert r["officer_hours_per_day"]["500"]["manual"] == 16 and r["turnaround_days"]["median"] >= 0
    assert baseline.compute(ctx, {"call_minutes_per_call_task": 0})["minutes_per_case"]["pipeline"] == m["pipeline_documents_only"]
    path = baseline.write_report(ctx, tmp_path)
    assert "synthetic data" in path.read_text() and {"backlog.csv", "routes.csv", "officer_minutes.csv"} <= {p.name for p in tmp_path.iterdir()}


def test_the_same_seed_gives_the_same_run(scenario, tmp_path):
    def build():
        return build_context(root=tmp_path, run_date="2026-10-25", llm=TruthReader(tmp_path))
    ctx = new_scenario(build, "2026-10-25", seed=11)
    again = run(ctx, 14)["report"]
    first = scenario[2]["report"]
    assert {k: again[k] for k in ("cases", "emails", "driver_profiles")} == {k: first[k] for k in ("cases", "emails", "driver_profiles")}


def test_a_scenario_continues_day_by_day_and_officers_can_be_left_to_a_person(tmp_path):
    def build():
        return build_context(root=tmp_path, run_date="2026-10-25", llm=TruthReader(tmp_path))
    ctx = new_scenario(build, "2026-10-25", seed=5)
    run(ctx, 2, officers=False)
    ctx = build()                                                          # a new command: state is read back from disk
    run(ctx, 1, officers=False)
    rep = report(ctx)
    assert rep["last_day"] == "2026-10-27" and rep["cases"].get(states.AUTO_VERIFIED, 0) > 0 and states.CLOSED not in rep["cases"]
