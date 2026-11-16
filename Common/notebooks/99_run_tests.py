# Databricks notebook source
# MAGIC %md
# MAGIC # 99 · Run the unit tests on the cluster
# MAGIC Installs the dependencies and runs pytest against `Shared/Common/tests` and the DR-10 tests.

# COMMAND ----------

# MAGIC %pip install -q "pandas>=2.2" "numpy>=1.26" "pyarrow>=15" pytest duckdb streamlit pyyaml openpyxl rapidfuzz pdfplumber pypdf reportlab "opencv-python==4.10.0.84" "rapidocr-onnxruntime==1.2.3"

# COMMAND ----------

dbutils.widgets.text("fail_fast", "false")
import subprocess, sys, os
_nb = dbutils.notebook.entry_point.getDbutils().notebook().getContext().notebookPath().get()
SHARED = "/Workspace" + _nb.split("/Common/")[0]
env = dict(os.environ, PYTHONPATH=":".join([f"{SHARED}/Common", f"{SHARED}/PHC Insurance Update/src"]), CDG_DATA_ROOT="/tmp/cdg_test_data", PYTHONDONTWRITEBYTECODE="1")   # workspace folders cannot hold __pycache__
targets = [f"{SHARED}/Common/tests", f"{SHARED}/PHC Insurance Update/tests"]
result = subprocess.run([sys.executable, "-m", "pytest", *targets, "-q", "-p", "no:cacheprovider", "--rootdir", "/tmp", "-x" if dbutils.widgets.get("fail_fast") == "true" else "-q", "--tb=short"],
                        env=env, capture_output=True, text=True)
print(result.stdout[-6000:], result.stderr[-2000:])

# COMMAND ----------

import json
# Return the summary so a job / CLI run can read it: the run is only 'green' when every test passed.
output = result.stdout + result.stderr
crash = output.find("Fatal Python error")                                       # a native crash: keep the start of the trace (it names the crashing frame)
summary = {"returncode": result.returncode, "tail": output[crash:crash + 3500] if crash >= 0 else output[-3500:]}
if result.returncode != 0:
    raise AssertionError("tests failed:\n" + summary["tail"])
dbutils.notebook.exit(json.dumps(summary))
