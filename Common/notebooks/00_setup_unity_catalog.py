# Databricks notebook source
# MAGIC %md
# MAGIC # 00 · Set up Unity Catalog (INS-2 / DL-2)
# MAGIC Creates the catalogs, schemas and volumes used by DR-10 and DR-13, and writes the `ref.*` configuration tables.
# MAGIC Safe to re-run (every statement is `IF NOT EXISTS`). On Databricks Free Edition you may not be allowed to create a
# MAGIC catalog; in that case set the `catalog` widget to a catalog you own (for example `workspace`) and re-run.
# MAGIC
# MAGIC Secrets (create once with the CLI): `databricks secrets create-scope cdg-dr`, then put `hash_salt` and
# MAGIC `drivers_xlsx_password` in it.

# COMMAND ----------

dbutils.widgets.text("catalog", "cdg_dr")
dbutils.widgets.text("sim_catalog", "cdg_sim")
catalog, sim_catalog = dbutils.widgets.get("catalog"), dbutils.widgets.get("sim_catalog")

import sys
_nb = dbutils.notebook.entry_point.getDbutils().notebook().getContext().notebookPath().get()
SHARED = "/Workspace" + _nb.split("/Common/")[0]
sys.path[:0] = [f"{SHARED}/Common"]

# COMMAND ----------

for cat in (catalog, sim_catalog):
    try:
        spark.sql(f"CREATE CATALOG IF NOT EXISTS {cat}")
    except Exception as err:                                  # Free Edition: no CREATE CATALOG privilege
        print(f"Could not create catalog {cat}: {err}\nUse an existing catalog via the widgets and re-run.")

schemas = {catalog: ["ref", "dr10", "dr13", "ops"], sim_catalog: ["fms_ins", "fms_vl", "mailbox", "moobicast", "onemotoring", "trafficpolice"]}
for cat, names in schemas.items():
    for schema in names:
        spark.sql(f"CREATE SCHEMA IF NOT EXISTS {cat}.{schema}")

for volume in ("fms_exports", "insurance_docs", "mailbox", "rosters", "portal_evidence", "sim"):
    spark.sql(f"CREATE VOLUME IF NOT EXISTS {catalog}.dr10.{volume}")
display(spark.sql(f"SHOW SCHEMAS IN {catalog}"))

# COMMAND ----------
# MAGIC %md ## Write the `ref.*` configuration tables
# MAGIC Defaults come from `Shared/Common/cdg_common/ref_data` and DR-10's `config.yml`. Edit a row in
# MAGIC `ref.thresholds` (for example `min_remaining_days`) and the next pipeline run picks it up: no code change.

# COMMAND ----------

import os
os.environ["CDG_CATALOG"] = catalog
sys.path[:0] = [f"{SHARED}/PHC Insurance Update/src"]
from cdg_common.config import Config
from cdg_common.storage import get_store
from dr10.paths import CONFIG_FILE

store = get_store()
Config.load(extra_dirs=[CONFIG_FILE]).write_to_store(store)
display(store.read("ref.thresholds"))

# COMMAND ----------
# MAGIC %md ## Column mask on PII (optional, needs privileges)
# MAGIC Example for the restricted clear-NRIC column in simulation/bronze tables:
# MAGIC ```sql
# MAGIC CREATE OR REPLACE FUNCTION cdg_dr.ops.mask_nric(v STRING) RETURN CASE WHEN is_account_group_member('cdg-team') THEN v ELSE concat(substr(v,1,4),'XXXXX') END;
# MAGIC ALTER TABLE cdg_sim.fms_ins.drivers ALTER COLUMN DRV_IC_N SET MASK cdg_dr.ops.mask_nric;
# MAGIC ```
