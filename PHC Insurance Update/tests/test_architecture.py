"""Acceptance (INS-2): no pipeline module imports a Sim* class or dr10.simulate_connection directly; every step folder has a main.py."""
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "dr10"
ALLOWED = {"context.py"}                 # the composition root wires simulations in
EXEMPT_DIRS = {"simulate_connection", "synthesise_mock_data"}           # simulations and the setup loader are allowed to know each other
PATTERN = re.compile(r"^\s*(from|import)\s+.*\b(dr10\.simulate_connection|\.simulate_connection\b|Sim[A-Z]\w+)", re.M)


def test_pipelines_do_not_import_simulated_systems():
    offenders = []
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC)
        if rel.name in ALLOWED and len(rel.parts) == 1:
            continue
        if rel.parts[0] in EXEMPT_DIRS:
            continue
        if PATTERN.search(path.read_text()):
            offenders.append(str(rel))
    assert offenders == [], f"pipeline modules import simulated systems directly: {offenders}"


def test_pipeline_modules_never_reference_sim_attributes_of_the_context():
    # They may only use the adapter interfaces (ctx.fms / ctx.mailbox), never the helper methods
    # that exist only on simulations (deliver, deliver_reply, load_fleet, table, update_log, count).
    banned = re.compile(r"\.(deliver|deliver_reply|load_fleet|table|update_log|count)\(")
    offenders = [str(p.relative_to(SRC)) for p in SRC.rglob("*.py")
                 if p.relative_to(SRC).parts[0] not in EXEMPT_DIRS | {"eval"} and banned.search(p.read_text())]
    assert offenders == []


def test_every_step_folder_has_a_main_file_and_the_folders_are_named_as_agreed():
    folders = {p.name for p in SRC.iterdir() if p.is_dir() and p.name != "__pycache__"}
    assert folders == {"ingestion", "ocr_extraction", "validate_insurance", "actions", "app", "eval", "simulate_connection", "synthesise_mock_data"}
    assert [f for f in folders if not (SRC / f / "main.py").exists()] == []
    assert not (SRC / "jobs.py").exists() and (SRC / "pipeline.py").exists()


def test_no_document_generators_are_left_in_the_source():
    names = {p.name for p in SRC.rglob("*.py")}
    assert not names & {"corpus.py", "layouts.py", "degrade.py", "email_gen.py", "fleet_gen.py", "scenario.py"}
