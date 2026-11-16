# Databricks notebook source
# MAGIC %md
# MAGIC # 04 · DR-10 dashboard views
# MAGIC Creates the dashboard tiles as SQL views over `dr10.*` and `ops.*` tables (AI/BI dashboards read these). The app also has a
# MAGIC group-by (status / bucket / both) and sort (bucket (days to expiry) / cases) view of the open cases.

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

from dr10.app.dashboard import view_ddl

from dr10.paths import CONFIG_FILE
from cdg_common.config import Config

dbutils.widgets.text("catalog", Config.load(extra_dirs=[CONFIG_FILE]).get("databricks.catalog", "workspace"))
for statement in view_ddl(catalog=dbutils.widgets.get("catalog"), schema_suffix=os.environ["CDG_SCHEMA_SUFFIX"]):
    spark.sql(statement)
    print(statement.split("\n")[0])
