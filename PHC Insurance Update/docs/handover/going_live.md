# DR-10 after handover: replacing the simulation with CDG's systems

The DR-10 app runs on simulated outside systems: a mock FMS, a mock mailbox, and (in the demo) simulated drivers and officers. Everything else is the code CDG keeps: case tracking, reminders, mail matching, OCR, the LLM reading, the checks, officer approval, FMS write-back and the dashboard. This page lists what to write, what to change and what to delete to run it on CDG's real FMS and Driver Relations mailbox.

The code was built for this swap. Pipelines only talk to two interfaces (`FmsInsClient` and `Mailbox` in `Common/cdg_common/adapters/base.py`), and one function (`build_context` in `src/dr10/context.py`) chooses which implementation they get. `tests/test_architecture.py` checks that no pipeline module imports the simulation.

## What is real today and what is simulated

| Part | Today | After handover |
|---|---|---|
| FMS: the expiry list, insurance records, the update after approval, de-association | Simulated (`src/dr10/simulate_connection/fms_db.py`, a SQLite file built from `mock_data/fms/*.csv`) | A connector to CDG's FMS (step 1) |
| Driver Relations mailbox: reading driver emails, sending reminders and replies | Simulated (`src/dr10/simulate_connection/mailbox.py`, `.eml` files) | A connector to the real mailbox (step 1) |
| Driver App log-in status (blocks de-association) | Simulated (`vehicles.csv` → `app_logged_in`) | Part of the FMS connector's `deassociate` / `get_assignment` |
| Drivers who reply, officers who work the queue, generated documents | Simulated (`simulation/`), demo only | Real people; delete |
| The 9 CDG test documents | Loaded into the mock mailbox by setup | Keep only as a regression set, or delete |
| LLM | **Real**: the Databricks model endpoint (`databricks-meta-llama-3-3-70b-instruct`) | Unchanged |
| Cases, audit trail, extractions, checks, routes, dashboard tables | **Real**: Delta tables in Unity Catalog | Unchanged |
| Documents and OCR text | **Real**: the Unity Catalog volume `dr10.files` | Unchanged |
| Officer app | **Real**: `src/dr10/app/main.py` on Databricks Apps, reading Delta through a SQL warehouse | Unchanged (two small edits in step 2) |

## Step 1: write the two connectors

Put them in a new package, for example `src/dr10/connectors/`, and register each one under the mode `"live"`, the same way `src/dr10/simulate_connection/main.py` registers the simulated ones under `"sim"`:

```python
from cdg_common.adapters import register
register("fms_ins", "live", lambda **settings: CdgFmsClient(**settings))
register("mailbox", "live", lambda **settings: CdgMailbox(**settings))
```

**`FmsInsClient`** (interface in `Common/cdg_common/adapters/base.py`; the simulated one in `simulate_connection/fms_db.py` shows the expected behaviour):

| Method | Must do |
|---|---|
| `get_expiring_insurance(run_date, window_days)` | Return the vehicles whose insurance expires within the window, is overdue, or is missing: one dict per vehicle with `DRV_NM`, `DRV_IC_N` (masked), `VEH_REGN`, `MOBILE1_N`, `EMAIL`, `INS_EFFECTIVE`, `INS_EXPIRY` (`None` when missing). |
| `get_expiry_report(...)` | The same as a DataFrame. |
| `get_policy(veh)` / `get_driver(veh)` | The current insurance record (including `policy_holder`, used by check R11) and the current driver (including `EMAIL`, `DRV_NM`). |
| `export_insurance_records()` | One row per vehicle, for the dashboard and check R8. A nightly extract is fine. |
| `update_insurance(veh, start, end, insurer, policy_no, approval_id, ...)` | Write the new insurance period. **Raise `PermissionError` unless `approval_id` is an officer approval in the audit trail** (the connector receives an `approval_checker` for this; keep the check). |
| `attach_evidence(veh, filename, data, approval_id)` | Attach the certificate to the vehicle record, with the same approval check. |
| `deassociate(veh, approval_id)` / `get_assignment(veh)` | Day 0: remove the vehicle from its driver after an officer approval; return `PENDING_LOGOUT` when the driver is still logged into the Driver App. |

**`Mailbox`**:

| Method | Must do |
|---|---|
| `fetch_new(since)` | Return unread driver emails as `EmailMessage` with attachments, and the raw headers in `headers` (used to ignore out-of-office and bounce replies). |
| `mark_processed(message_ids)` | Mark them read or move them, so the next run skips them. Mail beyond the per-sender limit is deliberately not marked and is read on the next run. |
| `send(message)` | Send from the Driver Relations address; return the message id. |
| `outbox()` | Sent mail, for the audit trail views (may read the Sent folder). |

Credentials (FMS API key, mailbox account) come from a Databricks secret scope, never from code, `config.yml` or tables. Turn the contract tests `tests/test_fms_sim.py` and `tests/test_mailbox.py` into tests of the new classes (run against a test FMS and a test mailbox): they describe the behaviour the pipeline relies on.

## Step 2: switch the app and jobs to the real connectors

| File | Change |
|---|---|
| `src/dr10/context.py` | Default `mode` to `"live"` (or read it from an environment variable). Replace `from . import simulate_connection` with an import of your connector package. Pass the connector settings instead of the `sim:` folder and SQLite file names. |
| `config.yml` | Replace the `sim:` section with your connector settings (keep the Driver Relations address there). Remove `paths.test_pack_dir`, `paths.mock_data_dir` and `databricks.local_data_dir`. Remove `app.default_officer`. |
| `src/dr10/app/main.py` | Delete the block in `get_context` that rebuilds the mock FMS (`load_mock_fms`), and the lines at the top that read the data folder and run date from `st.session_state` (`cdg_root`, `cdg_run_date`, `cdg_read_only`; only the demo's Live / Simulation switch sets them). Replace the "Officer id" text box with the signed-in user: on Databricks Apps, `st.context.headers["X-Forwarded-Email"]`. |
| `app.yaml` | Delete `CDG_RUN_DATE` (the app then uses today's date) and any `CDG_SCHEMA_SUFFIX`. |
| `src/dr10/pipeline.py` | Delete `setup`, `clear` and `load_data`, and the `setup` call in `run_all`. |
| `notebooks/02_daily_ingestion.py`, `03_weekly_reminders.py` | Delete the `pipeline.setup(ctx)` line. |
| `notebooks/00_run_pipeline.py` | Runs `pipeline.run_all`: becomes daily, plus weekly on Mondays. This is the notebook the scheduled job runs. |

## Step 3: delete what only the simulation needs

| Path (under `PHC Insurance Update/`) | What it is |
|---|---|
| `simulation/` | The demo app (Emails page, the Live / Simulation worlds in `dr10_sim/worlds.py`, Next day / Next week, scenario builder), simulated drivers and officers, generated documents, the stand-in LLM reader, and `simulation/deploy/` (the demo deployment). |
| `src/dr10/simulate_connection/` | The mock FMS and mock mailbox (after step 1 replaces them). |
| `src/dr10/synthesise_mock_data/` | The setup loader: mock FMS records and test documents into the mock systems. |
| `mock_data/` | The synthetic FMS records. |
| `Data/Mock PHC Insurance Test Pack/` | The 9 CDG test documents. Keep them, together with `src/dr10/eval/`, `notebooks/06_ocr_check.py` and `scripts/ocr_check.py`, only if you want an OCR regression check; otherwise delete all four. |
| `notebooks/01_setup.py`, `01a_clear_db.py`, `01b_load_data.py` | Setup and reset of the simulated world. |
| `scripts/setup.py`, `scripts/run_scenario.py`, `scripts/send_test_email.py` | Local commands for the simulated world. |
| `tests/test_scenario.py`, `tests/test_setup.py` | Tests of the simulation and the setup loader. |
| `tests/conftest.py` (`mail_world`), `tests/helpers.py` (`StubLlm`) | Test fixtures built on the mock systems and the test pack. Rewrite the tests that use them against the new connectors, or keep the mock systems inside `tests/` only, as test doubles. |

After deleting, run the unit tests (`Common/notebooks/99_run_tests` on Databricks) and `tests/test_architecture.py`.

## Step 4: switch it on

1. Create the Delta schemas without a suffix (`dr10`, `ops`, `ref`) and the volume `dr10.files`; the first daily run creates the tables.
2. Grant the app's identity `USE CATALOG`; `USE SCHEMA`, `SELECT`, `MODIFY`, `CREATE TABLE` on `dr10` and `ops`; `READ VOLUME` on `dr10.files`. Grant the job's identity the same plus the secret scope.
3. Deploy the officer app (`docs/how-to-run/databricks.md`, section 7) and schedule `notebooks/00_run_pipeline.py` (every 30 minutes; it is safe to rerun: every step has idempotency keys).
4. Decide whether reminders send themselves (the toggle on the Reminders tab, off by default) or wait for an officer.
5. Pilot with a small set of real vehicles and one officer before widening it. Real certificates are messier than the test pack: watch the share of documents sent to an officer and the reasons.

## Decisions CDG still has to make

- The approved insurer list (no check uses one yet) and the policy-holder rule (check R11 accepts the FMS holder or the driver).
- The cover-letter extension formula (today: one month, capped at the cover note's issue date plus 30 days).
- Whether overdue and uninsured drivers should get an email as well as a phone call (today: call list only).
- Which of the soft checks R6-R11 to keep (`config.yml` → `checks.extra`).
- The Driver App log-out step for de-association: who calls the driver and how FMS learns they logged out.
