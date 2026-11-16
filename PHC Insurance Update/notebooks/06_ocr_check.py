# Databricks notebook source
# MAGIC %md
# MAGIC # 06 · DR-10 why did OCR / the LLM fail?
# MAGIC Reads the nine test documents and explains every failure in one sentence: OCR (no text, encrypted, a value missing from the OCR text), classification,
# MAGIC the LLM (no answer, a wrong value although the OCR text has it). About 8 LLM calls.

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

from dr10.context import build_context
from dr10.eval.main import check_documents

ctx = build_context(run_date=dbutils.widgets.get("run_date"))
report = check_documents(ctx)
display(report)

# COMMAND ----------

import json
dbutils.notebook.exit(report.to_json(orient="records"))
