"""TableStore: one tiny interface for tables, parquet files locally and Delta tables on Databricks.

Table names are 'schema.table' (catalog defaults to cdg_dr) or 'catalog.schema.table'. Pipeline code only
ever sees pandas DataFrames, so the same code runs in unit tests and on a cluster.
"""
from __future__ import annotations

import os
import tempfile
import time

from abc import ABC, abstractmethod
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Iterator, Sequence

import pandas as pd

try:
    import fcntl
except ImportError:                                           # Windows
    fcntl = None
    import msvcrt


class StoreBusy(RuntimeError):
    """Another process held the table's write lock for longer than the timeout. Nothing was written: try again."""


class TableStore(ABC):
    @abstractmethod
    def read(self, name: str, default: pd.DataFrame | None = None) -> pd.DataFrame | None: ...

    @abstractmethod
    def write(self, name: str, df: pd.DataFrame, mode: str = "overwrite") -> None: ...

    @abstractmethod
    def exists(self, name: str) -> bool: ...

    def append(self, name: str, df: pd.DataFrame) -> None:
        self.write(name, df, mode="append")

    def delete_where(self, name: str, column: str | None = None, value: str | None = None) -> None:
        """Delete the rows whose `column` equals `value` (every row when no column is given). The table and its schema stay."""
        df = self.read(name)
        if df is None:
            return
        self.write(name, df.iloc[0:0] if column is None else df[df[column] != value])

    def upsert(self, name: str, df: pd.DataFrame, keys: Sequence[str]) -> None:
        """Insert new rows and replace rows whose key columns match (idempotent)."""
        existing = self.read(name)
        if existing is None or existing.empty:
            self.write(name, df.drop_duplicates(list(keys), keep="last"))
            return
        merged = pd.concat([existing, df], ignore_index=True).drop_duplicates(list(keys), keep="last")
        self.write(name, merged.reset_index(drop=True))

    def require(self, name: str) -> pd.DataFrame:
        df = self.read(name)
        if df is None:
            raise KeyError(f"table not found: {name}")
        return df

    def lock(self, name: str, timeout: float = 30.0):
        """Hold the write lock of a table while reading, changing and writing it back (a read-modify-write). Stores without a lock of their
        own return a no-op; Delta still makes each single write atomic there."""
        return nullcontext()

    def invalidate(self) -> None:
        """Forget cached reads, so the next read sees what other processes wrote. A no-op for stores that do not cache."""


class LocalTableStore(TableStore):
    """Parquet files under <root>/tables/<schema>/<table>.parquet."""

    def __init__(self, root: str | Path):
        self.root = Path(root) / "tables"

    def _path(self, name: str) -> Path:
        parts = name.split(".")
        return self.root.joinpath(*parts[:-1]) / f"{parts[-1]}.parquet"

    def exists(self, name: str) -> bool:
        return self._path(name).exists()

    def read(self, name: str, default: pd.DataFrame | None = None) -> pd.DataFrame | None:
        path = self._path(name)
        return pd.read_parquet(path) if path.exists() else default

    def write(self, name: str, df: pd.DataFrame, mode: str = "overwrite") -> None:
        """Write to a temporary file next to the table, then rename it over the table: a crash mid-write leaves the old table whole."""
        path = self._path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if mode == "append" and path.exists():
            df = pd.concat([pd.read_parquet(path), df], ignore_index=True)
        elif mode not in ("overwrite", "append"):
            raise ValueError(f"unsupported mode {mode}")
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
        os.close(handle)
        try:
            df.reset_index(drop=True).to_parquet(temporary, index=False)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    @contextmanager
    def lock(self, name: str, timeout: float = 30.0) -> Iterator[None]:
        """An OS file lock per table (<root>/tables/.locks/<table>.lock). The OS releases it if the holder dies, so a crash never leaves
        the table locked. Waits up to `timeout` seconds, then raises StoreBusy."""
        path = self.root / ".locks" / f"{name}.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+") as handle:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    if fcntl is not None:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    else:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise StoreBusy(f"{name} is being written by another process; nothing was saved, try again") from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(handle, fcntl.LOCK_UN)
                else:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


class SparkTableStore(TableStore):
    """Delta tables in Unity Catalog (cdg_dr.<schema>.<table>). Requires an active SparkSession."""

    def __init__(self, spark, catalog: str | None = None, schema_suffix: str = ""):
        self.spark = spark
        self.catalog = catalog or os.environ.get("CDG_CATALOG", "cdg_dr")
        self.schema_suffix = schema_suffix                      # "_test" puts every table in dr10_test / ops_test ...: a separate copy for testing

    def _fq(self, name: str) -> str:
        parts = name.split(".")
        return name if len(parts) == 3 else f"{self.catalog}.{parts[0]}{self.schema_suffix}.{parts[1]}"

    def exists(self, name: str) -> bool:
        return bool(self.spark.catalog.tableExists(self._fq(name)))

    def read(self, name: str, default: pd.DataFrame | None = None) -> pd.DataFrame | None:
        if not self.exists(name):
            return default
        return self.spark.table(self._fq(name)).toPandas()

    def write(self, name: str, df: pd.DataFrame, mode: str = "overwrite") -> None:
        fq = self._fq(name)
        schema = ".".join(fq.split(".")[:2])
        self.spark.sql(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        clean = df.reset_index(drop=True).copy()
        sdf = self.spark.createDataFrame(clean.astype(object).where(clean.notna(), None))
        sdf = self._typed(sdf, fq, mode)
        writer = sdf.write.format("delta").mode(mode)
        if mode == "overwrite":
            writer = writer.option("overwriteSchema", "true")
        writer.saveAsTable(fq)

    def delete_where(self, name: str, column: str | None = None, value: str | None = None) -> None:
        if not self.exists(name):
            return
        where = "" if column is None else f" WHERE {column} = '{_sql_text(value)}'"
        self.spark.sql(f"DELETE FROM {self._fq(name)}{where}")

    def _typed(self, sdf, fq: str, mode: str):
        """Give every column a real type. A column that is empty in this batch is inferred as `void` (NullType): written first, it fixes the
        table's column as void forever and the next batch (which has values) is refused with DELTA_METADATA_MISMATCH. So empty columns become
        string, and an append is cast to the column types the table already has."""
        from pyspark.sql import functions as F, types as T
        for f in sdf.schema.fields:
            if isinstance(f.dataType, T.NullType):
                sdf = sdf.withColumn(f.name, F.col(f.name).cast("string"))
        if mode == "append" and self.exists(fq):
            self._repair_void_columns(fq)
            for f in self.spark.table(fq).schema.fields:
                if f.name in sdf.columns and sdf.schema[f.name].dataType != f.dataType:
                    sdf = sdf.withColumn(f.name, F.col(f.name).cast(f.dataType))
        return sdf


    def _repair_void_columns(self, fq: str) -> None:
        """A table written by an older version of this store can hold `void` columns (see _typed). Rewrite it once with those columns as string
        (they hold only nulls, so nothing is lost); without this every later append is refused."""
        from pyspark.sql import functions as F, types as T
        table = self.spark.table(fq)
        if not any(isinstance(f.dataType, T.NullType) for f in table.schema.fields):
            return
        fixed = table.select([F.col(f.name).cast("string").alias(f.name) if isinstance(f.dataType, T.NullType) else F.col(f.name) for f in table.schema.fields])
        fixed.cache().count()
        fixed.write.format("delta").mode("overwrite").option("overwriteSchema", "true").saveAsTable(fq)


def _sql_text(value) -> str:
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def _sql_literal(value) -> str:
    if value is None or (not isinstance(value, (str, bytes)) and pd.isna(value)):
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return repr(value)
    return f"'{_sql_text(value)}'"


def _missing(err: Exception) -> bool:
    return any(code in str(err) for code in ("TABLE_OR_VIEW_NOT_FOUND", "SCHEMA_NOT_FOUND", "cannot be found"))


class WarehouseTableStore(TableStore):
    """Delta tables read and written through a SQL warehouse (Statement Execution API). For code that has no Spark session, such as a Databricks App:
    the app's own identity needs CAN USE on the warehouse and USE / SELECT / MODIFY on the schemas."""

    def __init__(self, warehouse_id: str, catalog: str, schema_suffix: str = "", client=None):
        from databricks.sdk import WorkspaceClient
        self.w = client or WorkspaceClient()
        self.warehouse_id, self.catalog, self.schema_suffix = warehouse_id, catalog, schema_suffix
        self.cache_seconds = float(os.environ.get("CDG_READ_CACHE_SECONDS", "20"))     # every query is a round trip to the warehouse (1-3 s) and
        self._cache: dict[str, tuple[float, pd.DataFrame | None]] = {}                 # a Streamlit page reads the same tables several times per rerun

    def _fq(self, name: str) -> str:
        parts = name.split(".")
        return name if len(parts) == 3 else f"{self.catalog}.{parts[0]}{self.schema_suffix}.{parts[1]}"

    def invalidate(self) -> None:
        self._cache.clear()

    def _run(self, sql: str):
        from databricks.sdk.service.sql import StatementState
        res = self.w.statement_execution.execute_statement(statement=sql, warehouse_id=self.warehouse_id, wait_timeout="50s")
        while res.status.state in (StatementState.PENDING, StatementState.RUNNING):
            res = self.w.statement_execution.get_statement(res.statement_id)
        if res.status.state != StatementState.SUCCEEDED:
            raise RuntimeError(f"{res.status.error.message if res.status.error else res.status.state}  [{sql[:120]}]")
        return res

    def exists(self, name: str) -> bool:
        try:
            self._run(f"SELECT 1 FROM {self._fq(name)} LIMIT 0")
            return True
        except RuntimeError as err:
            if _missing(err):
                return False
            raise

    def read(self, name: str, default: pd.DataFrame | None = None) -> pd.DataFrame | None:
        import time
        hit = self._cache.get(name)
        if hit and time.time() - hit[0] < self.cache_seconds:
            return default if hit[1] is None else hit[1].copy()
        try:
            res = self._run(f"SELECT * FROM {self._fq(name)}")
        except RuntimeError as err:
            if _missing(err):
                self._cache[name] = (time.time(), None)
                return default
            raise
        cols = [c.name for c in res.manifest.schema.columns]
        kinds = {c.name: str(c.type_name.value if hasattr(c.type_name, "value") else c.type_name) for c in res.manifest.schema.columns}
        rows = list(res.result.data_array or []) if res.result else []
        df = pd.DataFrame(rows, columns=cols)
        for col, kind in kinds.items():
            if kind in ("INT", "LONG", "SHORT", "BYTE"):
                df[col] = pd.to_numeric(df[col]).astype("Int64") if df[col].notna().all() else pd.to_numeric(df[col])
            elif kind in ("DOUBLE", "FLOAT", "DECIMAL"):
                df[col] = pd.to_numeric(df[col])
            elif kind == "BOOLEAN":
                df[col] = df[col].map({"true": True, "false": False})
        df = df.astype(object).where(df.notna(), None) if len(df) else df
        self._cache[name] = (time.time(), df)
        return df.copy()

    def write(self, name: str, df: pd.DataFrame, mode: str = "overwrite") -> None:
        self._cache.clear()                                   # a write may change any table the caller reads next
        fq = self._fq(name)
        if mode not in ("overwrite", "append"):
            raise ValueError(f"unsupported mode {mode}")
        if df.empty:
            if mode == "overwrite" and self.exists(name):
                self._run(f"DELETE FROM {fq}")
            return
        if not self.exists(name):
            raise RuntimeError(f"{fq} does not exist: the table has to be created by a job first (this store only reads and writes rows)")
        cols = ", ".join(f"`{c}`" for c in df.columns)
        values = ",\n".join("(" + ", ".join(_sql_literal(v) for v in row) + ")" for row in df.itertuples(index=False, name=None))
        self._run(f"INSERT {'OVERWRITE' if mode == 'overwrite' else 'INTO'} {fq} ({cols}) VALUES {values}")

    def delete_where(self, name: str, column: str | None = None, value: str | None = None) -> None:
        self._cache.clear()
        if self.exists(name):
            self._run(f"DELETE FROM {self._fq(name)}" + ("" if column is None else f" WHERE {column} = '{_sql_text(value)}'"))


def get_store(root: str | Path | None = None, catalog: str | None = None, schema_suffix: str = "") -> TableStore:
    """Delta store on Databricks (when a Spark session is active), parquet store otherwise. `catalog` (else $CDG_CATALOG, else cdg_dr) is the Unity Catalog
    catalog; `schema_suffix` (else $CDG_SCHEMA_SUFFIX) is appended to every schema name, for a separate test copy of the tables."""
    from .env import data_root, get_spark, on_databricks

    spark = get_spark() if on_databricks() else None
    if spark is not None and root is None:
        return SparkTableStore(spark, os.environ.get("CDG_CATALOG") or catalog, os.environ.get("CDG_SCHEMA_SUFFIX", schema_suffix))
    return LocalTableStore(root or data_root())
