# Databricks notebook source
# MAGIC %md
# MAGIC # 05 · DR-10 officer review app
# MAGIC The review queue, case review (hard / soft counts, one summary, the 5 checks in order), bulk approval and the dashboard run as a Databricks App
# MAGIC (`resources/dr10_app.yml`, entry point `src/dr10/app/main.py`). This notebook checks the service layer the app uses.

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
from dr10.app import service
from dr10.context import build_context

ctx = build_context(run_date=dbutils.widgets.get("run_date"))
pipeline.setup(ctx)                      # the mock FMS lives on this compute: rebuild it if this compute is new
queue = service.ReviewService(ctx, officer_id="demo.officer").queue()
print(len(queue), "cases in the queue")
display(queue.head(50))
