# Databricks notebook source
# MAGIC %md
# MAGIC # 01 · DR-10 setup (once)
# MAGIC Loads the mock FMS records (`mock_data/fms/*.csv`: drivers, vehicles, insurance policies) into the mock FMS database and emails the nine
# MAGIC test-pack documents to the DR mailbox, one driver email per document. Nothing is generated. Re-running does nothing unless `reset` is set.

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

dbutils.widgets.dropdown("reset", "no", ["no", "yes"])
ctx = build_context(run_date=dbutils.widgets.get("run_date"))
summary = pipeline.setup(ctx, reset=dbutils.widgets.get("reset") == "yes")
print(summary)
display(ctx.fms.table("insurance_policies").head(20))

# COMMAND ----------

import json
dbutils.notebook.exit(json.dumps(summary, default=str))      # the summary, for a job run / the CLI
