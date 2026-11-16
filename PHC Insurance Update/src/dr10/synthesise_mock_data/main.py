"""The SETUP phase: put the mock data where the pipeline expects it. Nothing here generates data; it loads files that already exist.

    load_mock_fms        mock_data/fms/*.csv (drivers, vehicles, insurance policies)  ->  the mock FMS database
    load_test_documents  the 9 CDG test-pack documents  ->  the DR mailbox, one driver email per document
    seed_cases           the state of the world BEFORE today's pipeline: one case per vehicle on the FMS list, reminder drafts,
                         the call list already built. The test documents are NOT read yet: they sit in the mailbox as pending mail.
    clear                empty everything DR-10 wrote (tables, mock FMS, mailbox, stored documents) so a demo can start from nothing
    setup                load_mock_fms + load_test_documents + seed_cases, idempotent: a database that already holds records is left alone unless reset=True
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from cdg_common.adapters import Attachment, EmailMessage

from ..context import Context
from ..paths import MOCK_DATA_DIR
from .test_documents import TEST_DOCUMENTS

CONTENT_TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg"}


def load_mock_fms(ctx: Context, reset: bool = False, folder: Path = MOCK_DATA_DIR / "fms") -> dict[str, Any]:
    """Load the mock FMS records. Skipped when the database already holds drivers (unless reset)."""
    existing = ctx.fms.table("drivers")
    if len(existing) and not reset:
        return {"loaded": False, "reason": "FMS already holds records (use reset to reload)", "vehicles": len(ctx.fms.table("vehicles"))}
    frames = {name: pd.read_csv(folder / f"{name}.csv", dtype=str, keep_default_na=False).replace({"": None}) for name in
              ("drivers", "vehicles", "insurance_policies")}
    frames["insurance_policies"]["interim_flag"] = frames["insurance_policies"]["interim_flag"].fillna("0").astype(int)
    shift = _shift_to_run_date(ctx, frames["insurance_policies"])
    ctx.fms.load_fleet(frames["drivers"], frames["vehicles"], frames["insurance_policies"])
    return {"loaded": True, "drivers": len(frames["drivers"]), "vehicles": len(frames["vehicles"]), "policies": len(frames["insurance_policies"]),
            "dates_moved_days": shift}


def _shift_to_run_date(ctx: Context, policies: pd.DataFrame) -> int:
    """The mock records were written for `sim.mock_data_as_of`. Move their dates by the days since then, so on any run date the fleet looks
    the same relative to today (as many vehicles expiring next week, overdue, ...). The test documents' vehicles keep their dates: those
    documents have dates printed on them. Returns the number of days moved (0 on the as-of day itself)."""
    from cdg_common.dates import parse_any
    as_of = parse_any(str(ctx.config.get("sim.mock_data_as_of", "")))
    days = (ctx.run_date - as_of).days if as_of else 0
    if days:
        fixed = {doc.case_vehicle for doc in TEST_DOCUMENTS}
        moving = ~policies["VEH_REGN"].isin(fixed)
        for column in ("INS_EFFECTIVE", "INS_EXPIRY", "updated_at"):
            when = pd.to_datetime(policies.loc[moving, column], errors="coerce")
            moved = when + pd.Timedelta(days=days)
            policies.loc[moving, column] = moved.dt.strftime("%Y-%m-%dT%H:%M:%S" if column == "updated_at" else "%Y-%m-%d").where(when.notna(), None)
    return days


def load_test_documents(ctx: Context) -> dict[str, Any]:
    """Email each test document to the DR mailbox as the driver of its case. Re-running delivers nothing twice (fixed message ids)."""
    delivered = 0
    for n, doc in enumerate(TEST_DOCUMENTS, start=1):
        driver = ctx.fms.get_driver(doc.case_vehicle) or {}
        sender = driver.get("EMAIL") or f"{doc.case_vehicle.lower()}@example.com"
        path = Path(doc.path)
        message = EmailMessage(f"<testdoc-{n:02d}@mail.example>", sender, [], f"Re: [{doc.case_id}] Insurance renewal for {doc.case_vehicle}",
                               "Please find my insurance attached.", f"{ctx.run_date.isoformat()}T{ctx.config.get('sim.test_documents_received_at', '09:00')}:{n:02d}",
                               [Attachment(path.name, CONTENT_TYPES[path.suffix.lower()], path.read_bytes())])
        before = ctx.mailbox.count("in")
        ctx.mailbox.deliver(message)
        delivered += ctx.mailbox.count("in") - before
    return {"documents": len(TEST_DOCUMENTS), "delivered": delivered}


def seed_cases(ctx: Context) -> dict[str, Any]:
    """Open the cases and create reminder drafts (steps 1-2 of the daily run) so the app already shows an ongoing operation.
    Reading the mailbox (step 3) is what the daily run does next. Re-running creates nothing twice."""
    from ..app import reporting
    from ..ingestion.main import run_fms_query
    from ..ingestion.reminders import run_reminders
    out = {"fms_query": run_fms_query(ctx), "reminders": run_reminders(ctx)}
    reporting.refresh(ctx)
    return out


def load_data(ctx: Context, reset: bool = False) -> dict[str, Any]:
    return {"fms": load_mock_fms(ctx, reset), "documents": load_test_documents(ctx), "cases": seed_cases(ctx)}


DR10_TABLES = ("check_results", "gold_insurance_cases", "routes", "fms_insurance_policies", "daily_snapshot", "inbound_docs", "extractions")
SHARED_TABLES = ("cases", "case_events", "run_metrics")            # ops tables also hold other workflows: only DR-10's rows are removed


def clear(ctx: Context) -> dict[str, Any]:
    """Empty everything DR-10 wrote. Table schemas are kept; other workflows' rows in the shared ops tables are left alone."""
    import shutil

    from .. import WORKFLOW
    cleared = []
    for name in DR10_TABLES:
        if ctx.store.exists(f"dr10.{name}"):
            ctx.store.delete_where(f"dr10.{name}")
            cleared.append(f"dr10.{name}")
    if ctx.store.exists("ops.reminder_settings"):
        ctx.store.delete_where("ops.reminder_settings", "workflow", "dr10")
        cleared.append("ops.reminder_settings")
    for name in SHARED_TABLES:
        if ctx.store.exists(f"ops.{name}"):
            ctx.store.delete_where(f"ops.{name}", "workflow", WORKFLOW)
            cleared.append(f"ops.{name}")
    sim = ctx.config.get("sim.folder", "sim")
    shutil.rmtree(ctx.root / sim, ignore_errors=True)                       # the mock FMS database and the mailbox
    for folder in ("insurance_docs", "markdown"):
        shutil.rmtree(Path(ctx.files_root or ctx.root) / folder, ignore_errors=True)
    return {"cleared_tables": cleared, "removed": [sim, "insurance_docs", "markdown"]}


def setup(ctx: Context, reset: bool = False) -> dict[str, Any]:
    from ..ingestion.reminders import ensure_automation_setting
    ensure_automation_setting(ctx)
    return load_data(ctx, reset)
