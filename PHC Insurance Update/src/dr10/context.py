"""Composition root: the one place that wires configuration, storage and (simulated) external systems together.

Pipelines receive a Context and talk to `ctx.fms` and `ctx.mailbox` through the adapter interfaces; `ctx.llm` is the LLM client.
Swapping the simulation for real connectors only changes `build_context`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from cdg_common.adapters import FmsInsClient, Mailbox, get_client
from cdg_common.cases import CaseBook, approval_checker
from cdg_common.clock import Clock, SimClock
from cdg_common.config import Config
from cdg_common.dates import parse_any
from cdg_common.env import data_root
from cdg_common.llm import LlmClient, build_client
from cdg_common.metrics import MetricsLogger
from cdg_common.storage import LocalTableStore, TableStore, get_store

from . import WORKFLOW
from . import simulate_connection  # noqa: F401  (importing it registers the simulated clients)
from .paths import CONFIG_FILE
from .states import MACHINE


@dataclass
class Context:
    root: Path
    store: TableStore
    config: Config
    clock: Clock
    fms: FmsInsClient
    mailbox: Mailbox
    metrics: MetricsLogger
    mode: str = "sim"
    files_root: Path | None = None            # where driver documents and OCR markdown are kept: a UC volume on Databricks, else the data root
    llm: LlmClient | None = None

    @property
    def run_date(self) -> date:
        return self.clock.today()

    def casebook(self) -> CaseBook:
        return CaseBook(self.store, WORKFLOW, MACHINE, self.clock)


def build_context(root: str | Path | None = None, run_date: str | date | None = None, mode: str = "sim",
                  store: TableStore | None = None, clock: Clock | None = None, llm: LlmClient | None = None) -> Context:
    settings = Config.load(extra_dirs=[CONFIG_FILE])                 # config.yml first: it says where things live on Databricks
    root = Path(root) if root else data_root(settings.get("databricks.local_data_dir"))
    store = store or _databricks_store(settings) or LocalTableStore(root)
    clock = clock or (SimClock(parse_any(run_date)) if run_date else Clock())
    config = Config.load(store, extra_dirs=[CONFIG_FILE])
    check = approval_checker(store, WORKFLOW)
    llm = llm or build_client(root, settings=config.get("llm"))
    files_root = _files_root(root, settings) if _on_spark() else root
    sim = config.get("sim", {})
    return Context(
        root=root, store=store, config=config, clock=clock, mode=mode, files_root=files_root,
        fms=get_client("fms_ins", mode, root=root, approval_checker=check, clock=clock, folder=sim.get("folder", "sim"), db_file=sim.get("fms_db_file", "fms_ins.sqlite")),
        mailbox=get_client("mailbox", mode, root=root, clock=clock, dr_address=sim.get("dr_address", "driver.relations@cdg-sim.example"),
                           folder=sim.get("folder", "sim"), mailbox_folder=sim.get("mailbox_folder", "mailbox")),
        metrics=MetricsLogger(store, clock), llm=llm,
    )


def _files_root(root: Path, settings: Config) -> Path:
    """On Databricks the documents and markdown go to a Unity Catalog volume (plain files work there; only SQLite does not), so that the
    file paths stored in the Delta tables still exist on the next compute. Falls back to the local root if the volume cannot be made."""
    import os

    from cdg_common.env import get_spark
    catalog = os.environ.get("CDG_CATALOG") or settings.get("databricks.catalog", "workspace")
    suffix = os.environ.get("CDG_SCHEMA_SUFFIX", settings.get("databricks.schema_suffix", ""))
    template = settings.get("databricks.files_volume")
    if not template:
        return root
    path = Path(template.format(catalog=catalog, schema=f"dr10{suffix}"))
    try:
        spark = get_spark()
        spark.sql(f"CREATE SCHEMA IF NOT EXISTS {catalog}.dr10{suffix}")
        spark.sql(f"CREATE VOLUME IF NOT EXISTS {catalog}.dr10{suffix}.{path.name}")
        return path
    except Exception:
        return root


def _databricks_store(settings: Config) -> TableStore | None:
    """Delta tables: through Spark on a cluster / serverless job, through the SQL warehouse (DATABRICKS_WAREHOUSE_ID) in a Databricks App, which has no Spark."""
    import os
    catalog = os.environ.get("CDG_CATALOG") or settings.get("databricks.catalog", "workspace")
    suffix = os.environ.get("CDG_SCHEMA_SUFFIX", settings.get("databricks.schema_suffix", ""))
    if _on_spark():
        return get_store(catalog=catalog, schema_suffix=suffix)
    if os.environ.get("DATABRICKS_WAREHOUSE_ID"):
        from cdg_common.storage import WarehouseTableStore
        return WarehouseTableStore(os.environ["DATABRICKS_WAREHOUSE_ID"], catalog, suffix)
    return None


def _on_spark() -> bool:
    from cdg_common.env import get_spark, on_databricks
    return on_databricks() and get_spark() is not None
