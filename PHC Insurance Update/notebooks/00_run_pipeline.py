# Databricks notebook source
# MAGIC %md
# MAGIC # 00 · DR-10 the one scheduled pipeline
# MAGIC This is what the Databricks job `dr10_main_pipeline` runs every 30 minutes (created paused). It calls the three commands in order:
# MAGIC 1. **setup** (`01_setup`): loads the mock FMS records and the test documents. Skipped once the database holds records.
# MAGIC 2. **daily** (`02_daily_ingestion`): query the FMS API -> cases, reminder drafts, call list -> check the pending cases (OCR -> markdown -> LLM -> 5 checks -> route).
# MAGIC 3. **weekly** (`03_weekly_reminders`): on Mondays.
# MAGIC Every step is idempotent. Leave `run_date` empty for today. For the demo run the three notebooks one at a time instead.

# COMMAND ----------

# MAGIC %pip install -q openpyxl rapidfuzz pdfplumber pypdf "opencv-python==4.10.0.84" "rapidocr-onnxruntime==1.2.3"

# COMMAND ----------

dbutils.widgets.text("run_date", "")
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

ctx = build_context(run_date=dbutils.widgets.get("run_date") or None)
result = pipeline.run_all(ctx)
for step, summary in result.items():
    print(step, summary)

# COMMAND ----------

import json
dbutils.notebook.exit(json.dumps(result, default=str))        # the summary, for a job run / the CLI
