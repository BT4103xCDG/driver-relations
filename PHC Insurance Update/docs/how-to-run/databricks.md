# Test DR-10 on Databricks

Most of this was tried in a real workspace (Free Edition, serverless compute, catalog `workspace`) on 2026-10-26: the unit tests, the setup, weekly and dashboard-view notebooks, the review-queue check and the OCR check. Section 10 lists what was **not** verified yet.

## 0. What runs where

| Part | Where it lives on Databricks | Why |
|---|---|---|
| The code | a workspace folder you upload (`/Workspace/Users/<you>/cdg_dr10_test`) | tested copy, never `/Workspace/Shared` |
| Cases, audit trail, extractions, checks, routes, dashboard tables | **Delta tables** in `<catalog>.dr10`, `<catalog>.ops`, `<catalog>.ref` | they must outlive any compute; `config.yml` -> `databricks.catalog` (default `workspace`), `$CDG_CATALOG` overrides |
| Driver documents and the OCR markdown | the Unity Catalog **volume** `<catalog>.dr10.files` | plain files work on volumes, so the paths stored in the tables stay valid |
| The mock FMS (SQLite) and the mock mailbox (`.eml`) | the compute's **local disk** `/tmp/cdg_dr10` | SQLite fails on a volume (`disk I/O error`, verified), so it cannot live there. The setup step rebuilds it from `mock_data/` on every new compute (instant). The notebooks 02, 03 and 05 call setup themselves |
| The LLM | the Databricks Foundation Model endpoint, reached with the workspace's own identity | no key, no secret; the SDK's runtime authentication (verified on serverless) |
| A separate test copy of the tables | set the widget `schema_suffix` to `_test` (or `$CDG_SCHEMA_SUFFIX`) | tables become `dr10_test`, `ops_test`, ... and the volume `dr10_test.files`: your real tables are not touched |

## 1. Prerequisites

1. The Databricks CLI, logged in: `databricks auth login --host https://<your-workspace>` (then `databricks current-user me` works).
2. A catalog you may create schemas in (on Free Edition: `workspace`; set `databricks.catalog` in `config.yml` if yours differs).
3. The model endpoint exists: `databricks serving-endpoints list | grep llama-3-3-70b`.
4. Serverless (or a cluster with Python 3.10+). On the first run `%pip install` takes a few minutes.

## 2. Upload the code

```bash
cd Capstone_Project_Code
python3 tools/ws_sync.py deploy "/Workspace/Users/<you>/cdg_dr10_test" Common "PHC Insurance Update"
```
The first upload sends about 150 files one by one (about 6 minutes); later runs send only what changed. It **never uploads** `misc/` (the real sample report) or the real report files, and it refuses `/Workspace/Shared`. (The bundle route, `databricks bundle deploy -t dev`, also works: `databricks bundle validate -t dev` passes; it creates the jobs paused.)

## 3. Check the environment: run the unit tests on Databricks

Open `Common/notebooks/99_run_tests` in the workspace and run it, or:
```bash
bash tools/run_notebook.sh "/Workspace/Users/<you>/cdg_dr10_test/Common/notebooks/99_run_tests"
```
It installs the libraries, runs `pytest` on `Common/tests` and `PHC Insurance Update/tests` against local parquet (never against your Delta tables), and fails the run if a test fails. Takes about 11 minutes on serverless. Tests that need files that are not uploaded (the repo's `resources/`, `misc/`) skip themselves.

## 4. Run the demo: three notebooks, in this order

Open each notebook in `PHC Insurance Update/notebooks/` and click **Run all** (or use `tools/run_notebook.sh "<path>" run_date=2026-10-25 schema_suffix=_test`). Set the widget `schema_suffix` to `_test` the first time so you work on a separate copy.

| # | Notebook | What it does | You should see (run date 2026-10-25) |
|---|---|---|---|
| 1 | `01_setup` | loads `mock_data/fms/*.csv` into the mock FMS, emails the 9 test documents, opens cases and creates reminder drafts | `fms: loaded, 311 vehicles`, `documents: 9 delivered`, `cases ... created 77` |
| 2 | `02_daily_ingestion` | FMS query, reminders, reads the 9 documents (OCR, LLM), the 5 checks, routing | `3_extract extracted 9`, `3_route routed 9: 4 NEEDS_REVIEW, 5 RESUBMISSION_REQUESTED` (the same split as on a laptop; 3 / 1 / 5 with only R1-R5) |
| 3 | `03_weekly_reminders` | follow-ups, call list, compliance gaps | `compliance_gaps 0`; follow-ups appear once a week has passed (run again with `run_date=2026-11-02`) |

Each notebook ends with `dbutils.notebook.exit(<json summary>)`, so a job run or `tools/run_notebook.sh` prints the result.

## 5. Look at the results

Run in a SQL editor (add `_test` to the schema names if you used the suffix):
```sql
SELECT status, COUNT(*) AS cases FROM workspace.ops.cases WHERE workflow = 'dr10' GROUP BY status ORDER BY cases DESC;
SELECT doc_key, engine, ROUND(ocr_conf, 2) AS ocr_conf, doc_type, flags, note FROM workspace.dr10.extractions;
SELECT doc_key, rule_id, name, status, severity, reason, detail FROM workspace.dr10.check_results ORDER BY doc_key, rule_id;
SELECT route, primary_reason, hard_failed, soft_failed, summary FROM workspace.dr10.routes;
SELECT * FROM workspace.dr10.gold_insurance_cases ORDER BY days_to_expiry;
```
More notebooks:
- `04_dashboard_views` creates the dashboard tiles as SQL views `<catalog>.dr10.v_*` (point an AI/BI dashboard at them).
- `05_review_app_check` shows the review queue the app will show.
- `06_ocr_check` reads the 9 test documents and explains every failure; on Databricks it reads 8 of 9 correctly, and names the Income scan as an OCR error (the plate is not in the OCR text).

## 6. The scheduled pipeline (the production entry point)

`00_run_pipeline` runs `pipeline.run_all(ctx)`: setup, daily, and weekly on Mondays. Run it once by hand to see it work; the Databricks job `dr10_main_pipeline` (every 30 minutes, created **paused**) runs this same notebook. Unpause it only when the simulation is replaced by the real FMS and mailbox.

## 7. The review app

Run on Databricks Apps on 2026-11-16 (app `dr10-review-hl`, reading tables with the suffix `_hl`). The workspace allows **3 apps** in total and a stopped app still counts, so delete an unused one first (Compute > Apps > the app > ⋮ > Delete).

1. The app deploys only its own folder, so copy the shared code into it before uploading: `cp -R Common/cdg_common "PHC Insurance Update/src/cdg_common"`.
2. If the notebooks ran with a `schema_suffix`, uncomment `CDG_SCHEMA_SUFFIX` in `app.yaml` and give it the same value.
3. Create the app with the SQL warehouse as its `sql-warehouse` resource:
   `databricks apps create --json '{"name": "<app>", "resources": [{"name": "sql-warehouse", "sql_warehouse": {"id": "<warehouse id>", "permission": "CAN_USE"}}]}'`
4. Grant the app's identity (`service_principal_client_id` in `databricks apps get <app>`): `USE CATALOG` on the catalog; `USE SCHEMA`, `SELECT`, `MODIFY` and `CREATE TABLE` on `dr10<suffix>` and `ops<suffix>` (and `ref<suffix>` if it exists); `READ VOLUME` on `dr10<suffix>.files`.
5. `databricks apps deploy <app> --source-code-path "/Workspace/Users/<you>/<folder>/PHC Insurance Update"`.

The app rebuilds its mock FMS on its own disk when it starts. FMS changes made in the app are therefore not seen by the notebooks and are lost when the app restarts; the cases and the audit trail are Delta tables and persist.

## 8. Reset and clean up

The pipeline never drops anything. To start clean, drop the tables yourself:
```sql
DROP SCHEMA workspace.dr10_test CASCADE;  DROP SCHEMA workspace.ops_test CASCADE;  DROP SCHEMA workspace.ref_test CASCADE;   -- the test copy
```
(without the suffix: `dr10`, `ops`, `ref`). Delete the uploaded folder from the workspace UI.

## 9. Problems found while testing, and the fix

| Symptom | Cause | Fix (already in the code) |
|---|---|---|
| the test notebook dies with `Fatal Python error: Aborted` in `import cv2` | `opencv-python` 4.11+ and 5.x abort on Databricks (an OpenSSL FIPS self-test fails) | `opencv-python==4.10.0.84` is pinned in `requirements.txt` and every notebook's `%pip` |
| `sqlite3.OperationalError: disk I/O error` | SQLite on a UC volume | the mock FMS lives on local disk; documents and markdown on the volume |
| `DELTA_METADATA_MISMATCH ... void` on the second write | a column empty in the first batch was typed `void` | the Delta store now types empty columns as string, casts appends to the table's types, and repairs old `void` tables |
| every document `EXTRACTION_FAILED`, "not logged in" | the notebook context has no token on serverless | the SDK's default authentication is used (works on serverless and on a laptop) |
| `FileNotFoundError ... /tmp/...pdf` | documents stored on another compute's local disk | documents now go to the volume †; a stored file that is gone is reported (`UNREADABLE`, "file not found"), never a crash |
| every message ingested again after a restart | a new compute rebuilds the mock mailbox with the same message ids | a message id already in `inbound_docs` is skipped † |
| the Income scan differs between laptop and Databricks | RapidOCR output depends on library versions | the document classifier works on run-together text; tests tolerate the difference |

† fixed in the code and covered by local tests, but not run live on Databricks yet.

## 10. What has not been verified yet

Verified on 2026-11-16 from this repository (a personal folder, tables with the suffix `_hl`, serverless): `01_setup`; `02_daily_ingestion` with the live LLM on clean tables, ending in the 3 / 1 / 5 split with no LLM failures; the unit tests (`99_run_tests`); the review app on Databricks Apps, reading the Delta tables through the SQL warehouse.

Not verified yet:

- `00_run_pipeline` was run by hand on serverless and completed (setup, daily and, on a Monday, weekly), but as a scheduled job it has not been run. `03_weekly_reminders` was not part of the 2026-11-16 run.
- The tables the first test runs created (`workspace.dr10`, `workspace.ops`, no suffix) hold stale rows from before the fixes. Drop them (section 8) and use `schema_suffix=_test` for a clean run.
- A cluster (only serverless was used), and anything on `/Workspace/Shared`.
