# Databricks notebook source
# MAGIC %md
# MAGIC # 02 · DR-10 daily ingestion
# MAGIC 1. **Query the FMS API**: a JSON list of vehicles whose insurance is expiring, overdue or missing.
# MAGIC 2. Open or refresh one case per vehicle; create reminder drafts (30 / 14 / 7 days, overdue weekly) for officer review; no email, overdue, or 7 days left without a document -> officer CALL list.
# MAGIC 3. **Check the pending cases**: read new driver emails -> OCR -> markdown file -> LLM fields -> the 5 checks -> route; rejected drivers are emailed.
# MAGIC 4. Refresh the dashboard tables. LLM: the Databricks Foundation Model (no key needed on a cluster).

# COMMAND ----------

# MAGIC %pip install -q openpyxl rapidfuzz pdfplumber pypdf "opencv-python==4.10.0.84" "rapidocr-onnxruntime==1.2.3"

# COMMAND ----------

dbutils.widgets.text("run_date", "")                       # empty = today; a date (YYYY-MM-DD) replays that day
import os
import sys
_nb = dbutils.notebook.entry_point.getDbutils().notebook().getContext().notebookPath().get()
SHARED = "/Workspace" + _nb.split("/PHC Insurance Update/")[0]        # works from /Workspace/Shared or any copy of the project
sys.path[:0] = [f"{SHARED}/Common", f"{SHARED}/PHC Insurance Update/src"]
dbutils.widgets.text("schema_suffix", "")          # "_test" = work on a separate copy of the tables (dr10_test, ops_test ...)
os.environ["CDG_SCHEMA_SUFFIX"] = dbutils.widgets.get("schema_suffix")

# COMMAND ----------

from dr10 import pipeline
from dr10.context import build_context

ctx = build_context(run_date=dbutils.widgets.get("run_date"))
# On Databricks the mock FMS and mailbox are files on this compute's local disk (SQLite cannot live on a volume), so they are rebuilt from the
# mock data when this compute is new. Instant when they already exist. The cases and results are Delta tables and persist.
pipeline.setup(ctx)
result = pipeline.run_daily(ctx)
for step, summary in result.items():
    print(step, summary)

# COMMAND ----------

display(ctx.store.read("dr10.routes"))

# COMMAND ----------

import json
dbutils.notebook.exit(json.dumps(result, default=str))        # the summary, for a job run / the CLI
