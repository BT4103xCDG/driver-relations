# driver-relations

Workflows that help CDG's Driver Relations team keep driver and vehicle records up to date. Both run on simulated external systems, and in both, only an officer's approval can change a simulated FMS record.

| Workflow | What it does | Read more |
|---|---|---|
| **DR-10: PHC insurance update** | Finds private-hire cars with expiring insurance, emails reminders, reads returned documents with OCR and an LLM, runs its checks, and sends the results to an officer review app | [PHC Insurance Update/README.md](PHC%20Insurance%20Update/README.md) |
| **DR-13: Vocational license (taxi) update** | A Streamlit app that lists taxi drivers with expiring licences, checks them against simulated OneMotoring and Traffic Police portals, sends the first SMS reminder automatically, plans follow-up calls, and takes officer decisions and vehicle returns | [Vocational License (Taxi) Update/README.md](Vocational%20License%20(Taxi)%20Update/README.md) |

```
Common/                            Shared platform used by both (cdg_common)
PHC Insurance Update/              DR-10: code, notebooks, scripts, tests, docs, simulation
Vocational License (Taxi) Update/  DR-13: Streamlit app, setup step, config, mock data, src/dr13 package
```

## Run locally

Run every command from the repository root.

### Install

Use Python 3.10 to 3.12.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r Common/requirements.txt \
  -r "PHC Insurance Update/requirements.txt" \
  -r "PHC Insurance Update/simulation/requirements.txt" \
  -r "Vocational License (Taxi) Update/requirements.txt"
```

### DR-13: licence app

```bash
.venv/bin/python "Vocational License (Taxi) Update/Setup Simulated FMS.py"
CDG_RUN_DATE=2026-10-25 .venv/bin/python -m streamlit run "Vocational License (Taxi) Update/app.py"
```

This needs no login and no extra files. Data goes to `Vocational License (Taxi) Update/work/simulated_fms/`.

### DR-10: simulation demo

This is the quickest way to see DR-10 work over time, with simulated drivers replying to emails. It needs no login and no extra files, because a stand-in replaces the LLM.

```bash
# Start on day one, leaving the queue for you to work
.venv/bin/python "PHC Insurance Update/scripts/run_scenario.py" --start 2026-10-25 --days 1 --seed 3 --no-officers

# Open the app
.venv/bin/python -m streamlit run "PHC Insurance Update/simulation/app/main.py"
```

In the sidebar, turn off **Simulated officers work the queue**, then press **Next day** and watch the counts change. Data goes to `.data_scenario/`.

### DR-10: pipeline on the test documents

This needs two things first:

- **The test pack.** It is git-ignored, so get it from a teammate and place it at `PHC Insurance Update/Data/Mock PHC Insurance Test Pack/`.
- **A Databricks login for the LLM.** Run `databricks auth login --host https://<your-workspace>`. No API key is needed.

Run setup, then open the app so you can watch the later steps change it:

```bash
# Terminal 1: load the mock data
.venv/bin/python "PHC Insurance Update/scripts/setup.py" --root .data --date 2026-10-25

# Terminal 2: open the app, and leave it running
CDG_DATA_ROOT=.data CDG_RUN_DATE=2026-10-25 .venv/bin/python -m streamlit run "PHC Insurance Update/src/dr10/app/main.py"

# Terminal 1: read and route the 9 documents, then refresh the browser
.venv/bin/python "PHC Insurance Update/scripts/run_daily.py" --root .data --date 2026-10-25

# Terminal 1: chase unanswered rejections
.venv/bin/python "PHC Insurance Update/scripts/run_weekly.py" --root .data --date 2026-11-02
```

Always pass `--root .data`, because the scripts' default location is the folder above the repository.

### Tests

```bash
.venv/bin/pip install pytest duckdb
PYTHONPATH="Common:PHC Insurance Update/src" .venv/bin/python -m pytest Common/tests "PHC Insurance Update/tests"
```

These cover the shared platform and DR-10. Add the test pack first, because many DR-10 tests depend on it. Even with the pack, 5 tests are expected to fail on a fresh clone: 3 because of how OCR reads `Income.png`, and 2 because of a test image git does not track. The [DR-10 README](PHC%20Insurance%20Update/README.md#known-issues) explains both.

DR-13's tests cover its Databricks storage, the past-expiry worklist, vehicle returns and their dates, and the automatic first SMS, and run on their own:

```bash
.venv/bin/python -m pytest "Vocational License (Taxi) Update/tests"
```

## On Databricks

The same code runs on Databricks. What changes is where it runs and where state is kept.

| | Local | Databricks |
|---|---|---|
| **DR-10 pipeline** | `scripts/*.py`, started by hand | `notebooks/*.py`, started by hand or by a scheduled job |
| **DR-10 state** | Parquet files in `.data/` | Delta tables in `<catalog>.dr10`, `.ops` and `.ref` |
| **DR-10 documents** | Files in `.data/` | Unity Catalog volume `<catalog>.dr10.files` |
| **LLM** (DR-10 only) | Databricks endpoint, using your CLI login | The same endpoint, using the workspace identity |
| **Apps** | `streamlit run` on your laptop | Databricks Apps |
| **DR-13 state** | Files in `Vocational License (Taxi) Update/work/simulated_fms/` | The app's local disk, mirrored to Delta tables in `<catalog>.dr13` through a SQL warehouse |
| **Simulated FMS** | Local files | The compute's local disk, rebuilt from `mock_data/` for DR-10 and from the Delta tables for DR-13 |

### Current status

| Part | Status |
|---|---|
| DR-10 notebooks | `01_setup` and `02_daily_ingestion` ran end to end on serverless on 2026-11-16 with the live LLM (3 / 1 / 5 split), and the unit tests pass there |
| DR-10 scheduled job | Not yet run as a schedule. It should stay paused until a real FMS and mailbox replace the simulation |
| DR-10 review app | Ran on Databricks Apps on 2026-11-16 reading the Delta tables through a SQL warehouse. The app now runs the demo (`PHC Insurance Update/simulation/deploy/`), which needs no warehouse |
| DR-13 app | Has an `app.yaml` in its own folder, and its storage is tested against a stand-in warehouse, but it has not been run on Databricks Apps |

The DR-10 details are in [databricks.md](PHC%20Insurance%20Update/docs/how-to-run/databricks.md).

### Deploying from this repository

The DR-10 steps below were run on 2026-11-16. The DR-10 guide also mentions `tools/ws_sync.py`, `databricks.yml` and `resources/`, which exist only in the original `Capstone_Project_Code` workspace; they are not needed. Instead of a Git folder you can upload a copy with `databricks workspace import-dir <folder> /Users/<you>/<folder>`, and run a notebook with `databricks jobs submit` (a `notebook_task` with `base_parameters`).

**DR-10 pipeline**

1. Add this repository as a Git folder in your personal workspace. Git-ignored data stays out, including any local `Data/` folder.
2. Upload the test pack to `PHC Insurance Update/Data/Mock PHC Insurance Test Pack/` inside that folder. `01_setup` needs it.
3. In `PHC Insurance Update/config.yml`, check that `databricks.catalog` is a catalog where you can create schemas.
4. Run `01_setup`, `02_daily_ingestion` and `03_weekly_reminders` from `PHC Insurance Update/notebooks/`. Set the `schema_suffix` widget to `_test` to keep a separate copy of the tables.

**DR-10 review app**

1. The app uploads only its own folder, so first run `cp -R Common/cdg_common "PHC Insurance Update/src/cdg_common"`. This copy is git-ignored.
2. Deploy `PHC Insurance Update/` as a Databricks App, using its `app.yaml`, with a SQL warehouse attached as the `sql-warehouse` resource. If the notebooks used a `schema_suffix`, set the same `CDG_SCHEMA_SUFFIX` in `app.yaml`.
3. Give the app's identity `USE CATALOG`, `USE SCHEMA`, `SELECT`, `MODIFY` and `CREATE TABLE` on the `dr10` and `ops` schemas, and `READ VOLUME` on `dr10.files`. The full commands are in [databricks.md](PHC%20Insurance%20Update/docs/how-to-run/databricks.md), section 7. The workspace allows only 3 apps, and a stopped app still counts.

**DR-13 app**

1. Create the schema, `<catalog>.dr13` by default. Set `databricks.catalog` and `databricks.schema` in `Vocational License (Taxi) Update/config.yml` if yours differ.
2. Run `"Vocational License (Taxi) Update/scripts/vendor_common.sh"`. Only the DR-13 folder is uploaded, so this copies the shared `Common/cdg_common` into its `src/`. Run it before every deploy, because the copy does not update itself.
3. Deploy `Vocational License (Taxi) Update/` as a Databricks App, using its `app.yaml` and `requirements.txt`, with a SQL warehouse attached as the `sql-warehouse` resource.
4. Give the app's identity `CAN USE` on the warehouse, and `USE CATALOG`, `USE SCHEMA`, `CREATE TABLE`, `SELECT` and `MODIFY` on the schema.
5. Start the app. It seeds itself on first start, and rebuilds from the Delta tables after that.
