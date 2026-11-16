# Databricks notebook source
# MAGIC %md
# MAGIC # 01b · DR-10 load the data
# MAGIC Loads the mock FMS records, opens the existing cases (reminder drafts prepared) and emails the 9 test documents to the DR mailbox, unread.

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
summary = pipeline.load_data(ctx)
print(summary)
display(ctx.store.read("ops.cases").head(20))

# COMMAND ----------

import json
dbutils.notebook.exit(json.dumps(summary, default=str))      # the summary, for a job run / the CLI
