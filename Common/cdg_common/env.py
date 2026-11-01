"""Runtime environment helpers: are we on Databricks, and where does data live?"""
from __future__ import annotations

import os
from pathlib import Path


def on_databricks() -> bool:
    return "DATABRICKS_RUNTIME_VERSION" in os.environ


def get_spark():
    """Return the active SparkSession, or None when running locally (no pyspark / no session)."""
    try:
        from pyspark.sql import SparkSession  # type: ignore
    except Exception:
        return None
    return SparkSession.getActiveSession()


def data_root(databricks_dir: str | None = None) -> Path:
    """Folder for local files: simulated FMS database, mailbox files, documents, parquet tables.

    Resolution order: $CDG_DATA_ROOT, then on Databricks the compute's LOCAL disk (a workflow's config.yml names it; default /tmp/cdg_data):
    SQLite cannot run on a Unity Catalog volume (it fails with "disk I/O error"), so the mock FMS must not live there. Otherwise ./.data
    """
    explicit = os.environ.get("CDG_DATA_ROOT")
    if explicit:
        root = Path(explicit)
    elif on_databricks():
        root = Path(databricks_dir or "/tmp/cdg_data")
    else:
        root = Path(__file__).resolve().parents[3] / ".data"
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_secret(key: str, scope: str = "cdg-dr") -> str | None:
    """A secret from the Databricks secret scope, or $CDG_<KEY> locally. Never logged, never written to disk."""
    env_name = "CDG_" + key.upper()
    if os.environ.get(env_name):
        return os.environ[env_name]
    if on_databricks():
        try:
            import IPython  # type: ignore
            dbutils = IPython.get_ipython().user_ns.get("dbutils")
            return dbutils.secrets.get(scope, key) if dbutils else None
        except Exception:
            return None
    return None
