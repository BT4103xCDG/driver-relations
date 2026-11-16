# Databricks notebook source
# MAGIC %md
# MAGIC # 03 · DR-10 weekly reminders
# MAGIC Mondays. Unanswered rejections get the next email; rejected cases near expiry go on the officer CALL list (a reminder to phone: nothing is dialled or
# MAGIC texted); a cover note about to lapse without the official certificate is chased, then escalated.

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
summary = pipeline.run_weekly(ctx)
print(summary)

# COMMAND ----------

gold = ctx.store.read("dr10.gold_insurance_cases")
display(gold[gold["next_action"] == "CALL"][["case_id", "VEH_REGN", "DRV_NM", "bucket", "days_to_expiry", "status", "channel"]].sort_values("days_to_expiry"))

# COMMAND ----------

import json
dbutils.notebook.exit(json.dumps(summary, default=str))
