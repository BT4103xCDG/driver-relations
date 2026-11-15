# Databricks notebook source
# DL-3: create and read local fake FMS tables. No uploads or Databricks changes.

# COMMAND ----------
from pathlib import Path
import sys

if "__file__" in globals():
    activity_folder = Path(__file__).resolve().parent
elif (Path.cwd() / "config.yml").is_file():
    activity_folder = Path.cwd()
else:
    activity_folder = Path.cwd() / "Vocational License (Taxi) Update"

project_root = activity_folder.parent
# Shared/Common locally; Common/ at the top of the driver-relations repo.
sys.path[:0] = [str(project_root / "Shared" / "Common"), str(project_root / "Common"), str(activity_folder / "src")]
from cdg_common.storage import LocalTableStore
from dr13.fms_input import seed_source
from dr13.fms_setup import initialise_local_fms, read_fms_report
from dr13.real_drivers import real_drivers_path

# COMMAND ----------
# Data/CDG_VL_Report_500.xlsx when present, otherwise the synthetic mock_data/fms/vl_report.csv.
source_file = seed_source(activity_folder)
print(f"Seeding from: {source_file.relative_to(project_root)}")
from dr13.runtime import build_runtime
runtime = build_runtime(project_root)
data_root = runtime.root
# Optional, git-ignored Data/real_drivers.csv: added as the "Real Drivers" entity.
real_drivers_file = real_drivers_path(activity_folder)
if real_drivers_file.is_file():
    print(f"Adding Real Drivers from: {real_drivers_file.relative_to(project_root)} (licence expiries from {runtime.run_date:%d %b %Y})")
result = initialise_local_fms(source_file, data_root, real_drivers=real_drivers_file, run_date=runtime.run_date)
print("Created local fake FMS tables." if result.created else "Using existing fake FMS tables; no data was reset."
      + (" Delete 'Vocational License (Taxi) Update/work/simulated_fms' to pick up Real Drivers changes." if real_drivers_file.is_file() else ""))
for table_name, count in result.row_counts.items():
    print(f"{table_name}: {count} records")
print(f"\nStored locally under: {data_root / 'tables' / 'cdg_sim' / 'fms_vl'}")

# COMMAND ----------
store = runtime.store
fms_report = read_fms_report(store)
print(f"\nRead back {len(fms_report)} drivers with all 23 FMS fields plus internal driver_id.")
print("First five records (selected columns for readability):")
print(fms_report[["driver_id", "Entity", "Name", "Driver_Type", "Status", "VL_Expiry_Date"]].head(5).to_string(index=False))
# fms_report contains the complete current report for later worklist queries.
# No expiry filtering, portal lookup or licence updates happen in this step.
