# DR-13: Vocational license (taxi) update

A proof-of-concept Streamlit app for taxi vocational licence (TDVL) renewals. It lists drivers whose licence is expiring, checks them against simulated portals, sends the first SMS reminder automatically, plans follow-up calls, and lets an officer approve the FMS update or record a vehicle return.

Everything external is simulated: the FMS, OneMotoring, Traffic Police and Moobicast SMS. No real message is sent and no LLM is used. The bundled records are synthetic. The one exception is the optional [live OneMotoring check](#live-onemotoring-check), which looks up [Real Drivers](#real-drivers-demo) on the real site while a person solves each CAPTCHA.

## What it does

Each stage is a tab in the app. The officer's own work comes first, then the checks the app runs for them, then the dashboard.

| Tab | What it does |
|---|---|
| **Officer review** | An officer approves or rejects a proposed expiry change. Approval updates the simulated FMS with an audit record and closes the case |
| **Outstanding cases** | Shows all saved open cases, including ones outside the selected window. Filters: return due, overdue (past expiry), within or beyond the selected window, and drivers who reported a renewal. When a [vehicle return](#vehicle-returns) is due, an officer records it here, which closes the case |
| **Moobicast** | Lists the calls and contacts due (driver at 14 days before expiry, relief driver or next of kin at 7 days) and records their outcomes. When the officer records *Driver says renewed*, the app rechecks both portals straight away. Also shows the automatic first SMS, warns about drivers who cannot get it, and keeps the message and follow-up history |
| **FMS** | Lists drivers by entity (Comfort, CityCab, Real Drivers) whose expiry falls in the sidebar period (7, 14 or 60 days), warns about drivers with no expiry in FMS, and looks up a driver's FMS record and approved changes. Drivers whose licence has already expired stay on the list while their case is open, as `EXPIRED_NOT_RENEWED` |
| **OneMotoring** | Shows the simulated OneMotoring responses and, per driver, the app's reading and the simulated portal page. For Real Drivers it can also run the [live OneMotoring check](#live-onemotoring-check) |
| **Traffic Police** | Shows the simulated driving licence responses and, per driver, the app's reading and the simulated portal page |
| **Insights** | Shows dashboard charts over the saved case history, in the same look and expiry periods as DR-10's dashboard (`cdg_common.ui`, `cdg_common.buckets`). The saved cases themselves are under **Data behind these charts** at the bottom |

The portal tabs show only what each portal says. The app's own decisions (the outcomes below, combining OneMotoring, Traffic Police and age) are calculated and saved on every run, and shown where officers act on them: **Officer review** and **Outstanding cases**.

### What runs automatically

On every run, without an officer:

- **Checks:** every driver with an FMS expiry in the next **60 days**, plus drivers past expiry whose case is still open, is checked on both portals and evaluated. The sidebar period (7, 14 or 60 days) only filters what the tables show.
- **First SMS:** sent from 60 days before expiry to drivers who have not renewed, are active and have a mobile number. If that date was missed, it is sent on the next run, until the driver reaches the 14-day call stage; from then the call takes over. Each driver gets it once per licence cycle.
- **Recheck after a renewal claim:** recording *Driver says renewed* rechecks both portals at once. A driver's word never closes a case; only the portal does. An unconfirmed claim stays on the normal schedule and is flagged in Outstanding cases.
- **Return dates:** worked out for each case (see [Vehicle returns](#vehicle-returns)).
- **History:** every check is saved for Outstanding cases and Insights.

The sending step is one function, `run_automatic_steps` in [activity_steps.py](src/dr13/activity_steps.py), so a scheduled job (for example a weekly Databricks job, as in the To-Be process) could call it later. No scheduled job is built: the app runs these steps when it is opened.

Results, as officers see them (the code is what is saved; [labels.py](src/dr13/labels.py) holds the wording):

| On screen | Code | Meaning |
|---|---|---|
| Renewed: ready to approve | `READY_FOR_OFFICER_REVIEW` | OneMotoring shows a later expiry than FMS and the driving licence is valid. Goes to **Officer review** |
| Not renewed yet | `PENDING_RENEWAL` | OneMotoring shows the same expiry as FMS. The driver stays on the reminder and call schedule |
| Licence expired: return vehicle | `EXPIRED_NOT_RENEWED` | The FMS expiry has passed and OneMotoring shows no renewal. The driver must stop driving and the vehicle comes back today. This comes before every other result |
| Driving licence invalid | `DL_INVALID` | Traffic Police reports the driving licence as suspended, revoked, disqualified or expired. The vehicle comes back immediately |
| TDVL expired, suspended or revoked | `VL_INVALID` | OneMotoring reports the vocational licence as not valid. The vehicle comes back immediately |
| Not eligible to renew | `NOT_ELIGIBLE_RENEWAL` | OneMotoring says the driver cannot renew. Reminders stop and the case heads for the exit deadline |
| Age exit (75) | `AGE_LIMIT_EXIT` | The driver is 75 or older, today or at expiry (a legal limit in Singapore). No renewal SMS; the vehicle comes back by the last driving day |
| Manual review | `MANUAL_REVIEW` | The FMS inputs (for example a missing date of birth) or the OneMotoring response cannot be relied on |
| Manual review: driving licence | `DL_MANUAL_REVIEW` | The Traffic Police response is missing or unclear: for example no record found, or a valid status with a missing or past expiry |
| Rejected by officer | `OFFICER_REJECTED` | An officer rejected the proposed expiry change. FMS is unchanged and the case stays open |

On the OneMotoring tab alone, a renewal seen before the driving licence check shows as *Renewal found* (`POSSIBLE_RENEWAL`).

Drivers aged 65 or over at expiry also get a *Medical review* flag (`MEDICAL_REQUIRED`): a prompt for the officer, not proof that a medical is overdue. A result never changes FMS. Only an officer approval does.

### Vehicle returns

Following the As-Is process, some cases end with the vehicle coming back, or going to another hirer or relief driver:

| Route | Outcome | Return due |
|---|---|---|
| P6 invalid licence | `DL_INVALID`, `VL_INVALID` | Immediately |
| P7 non-renewal | `PENDING_RENEWAL`, `NOT_ELIGIBLE_RENEWAL` | From the exit deadline: the `RECOVERY` offset in `config.yml` before expiry (D-1). If D-1 is a weekend or Singapore public holiday, the working day before it (a Sunday or Monday expiry returns on Friday). Holidays: `Common/cdg_common/ref_data/sg_public_holidays.csv` |
| P8 age exit | `AGE_LIMIT_EXIT` | From the last driving day: the earlier of the licence expiry and the 75th birthday |
| Overdue | `EXPIRED_NOT_RENEWED` | Already past. Should not happen if the routes above worked |

A driver found renewed goes to officer review instead, and keeps the vehicle. In **Outstanding cases**, the officer records each return as *returned to depot* or *handed to another hirer / relief driver*. That closes the case and adds an audit record to `ops.case_events`. FMS is not changed: the return, refund and towing records CDG needs are still to be confirmed (Q4).

## Run it locally

Run every command from the **repository root**. Python 3.12 is tested.

```bash
# 1. Install
python3.12 -m venv .venv
.venv/bin/pip install -r "Vocational License (Taxi) Update/requirements.txt"

# Optional, only for the live OneMotoring check: the browser it drives
.venv/bin/python -m playwright install chromium

# 2. Create the simulated FMS (500 synthetic drivers, plus Real Drivers if Data/real_drivers.csv exists)
.venv/bin/python "Vocational License (Taxi) Update/Setup Simulated FMS.py"

# 3. Start the app
CDG_RUN_DATE=2026-10-25 .venv/bin/python -m streamlit run "Vocational License (Taxi) Update/app.py"
```

`CDG_RUN_DATE` pins the simulated "today" so results stay the same between runs. Leave it out to use today's date in Singapore. Audit timestamps always use the real time.

**Where the data goes:** `work/simulated_fms/` in this folder (`Vocational License (Taxi) Update/work/`). Running setup again keeps existing data, so delete that folder to start clean. `work/` is git-ignored, because it holds the Real Drivers' NRICs and dates of birth.

**Using the CDG report:** if `Data/CDG_VL_Report_500.xlsx` is in this folder, setup seeds from it instead of the synthetic [vl_report.csv](mock_data/fms/vl_report.csv). `Data/` is git-ignored, so the report stays out of the repository.

## Real Drivers (demo)

"Real Drivers" is a third entity for demonstrating renewals with drivers you supply. Their details are **not in the repository**: they come from a file you get privately and keep on your own computer.

**1. Get the file.** Ask the team for `real_drivers.csv` and save it as `Vocational License (Taxi) Update/Data/real_drivers.csv`. `Data/` is git-ignored, so it cannot be committed by accident. To make your own, use exactly these three columns, with this header row:

| Column | What to put |
|---|---|
| `Name` | The driver's name |
| `NRIC` | NRIC/FIN. It must pass the checksum and must not repeat another driver |
| `Date of Birth` | `DD/MM/YYYY`, for example `06/04/1963` or `6/4/1963` |

```csv
Name,NRIC,Date of Birth
TAN AH KOW,S1234567D,20/05/1970
```

**2. Build the simulated FMS.** Setup adds the drivers as the `Real Drivers` entity and fills in every other FMS field: each is an active hirer on daily rental with a valid TDVL and a placeholder mobile number. Their licence expiries are spread one per day starting 3 days after the run date (`CDG_RUN_DATE`, or today). So the first five always fall in the "Next 7 days" view, and up to 58 in "Next 60 days".

```bash
.venv/bin/python "Vocational License (Taxi) Update/Setup Simulated FMS.py"
```

Setup never changes tables that already exist. To pick up a new or changed file, or to move the expiry dates up to a new run date, delete `Vocational License (Taxi) Update/work/simulated_fms/` and run setup again. This clears saved cases, approvals and SMS.

Setup stops with a message if the columns are not exactly `Name`, `NRIC`, `Date of Birth`, or, naming the row, if an NRIC fails the checksum, a date of birth cannot be read, or an NRIC repeats.

**How the app treats Real Drivers:** the simulated OneMotoring check always says they are due for renewal, and the simulated Traffic Police check always gives a valid driving licence, so the renewal flow is not blocked. Without the file, the app has no Real Drivers and works as before.

## Live OneMotoring check

The OneMotoring tab has a **Live OneMotoring check (Real Drivers only)** panel. Run locally only, because it opens a browser window on the same computer. It is hidden in the Databricks App.

Pressing **Open OneMotoring and check N Real Driver(s)** opens the real [OneMotoring VL renewal page](https://onemotoring.lta.gov.sg/content/onemotoring/home/driving/vocational_licence/vocational_licence_renewal.html) in Edge (or Chrome or Chromium). Then, for each Real Driver in the current worklist, it:

1. fills NRIC and date of birth,
2. waits up to 5 minutes for a person to tick the CAPTCHA (nothing solves or skips it),
3. submits and saves the portal's answer,
4. presses Reset and moves to the next driver.

Results appear in the panel with the same columns as the simulated table. **Stop** ends the run after the current driver, and so does closing the browser window. Nothing is written to FMS, and the app's decisions (Officer review, Outstanding cases) still use the simulated responses. The live results are shown in this panel only.

Results are saved in `work/simulated_fms/onemotoring_live/` in this folder, which is git-ignored because it holds real licence data. Confirm with CDG that this use of the site is approved before running it with real drivers.

## Settings

Business settings are in [config.yml](config.yml):

| Setting | Default |
|---|---|
| Accepted driving licence classes | 3 and 3A |
| Medical check age | 65 |
| Exit age | 75 |
| First SMS | 60 days before expiry |
| Call task | 14 days before expiry |
| Relief or next-of-kin contact task | 7 days before expiry |
| Exit deadline (P7 vehicle return) | 1 day before expiry, moved to the working day before if that is a weekend or Singapore public holiday |

Environment variables:

| Variable | Purpose |
|---|---|
| `CDG_RUN_DATE` | Simulated date, as `YYYY-MM-DD` |
| `DR13_FMS_DATA_ROOT` | Use a different data folder |
| `DATABRICKS_WAREHOUSE_ID` | On Databricks, the SQL warehouse that writes the Delta tables. Setting it turns on the Delta mirror |
| `DR13_CATALOG`, `DR13_SCHEMA` | On Databricks, override `databricks.catalog` and `databricks.schema` in `config.yml` |

## On Databricks

The app is deployed from this folder with [app.yaml](app.yaml), as DR-10 is from its own folder. Before each deploy, run [scripts/vendor_common.sh](scripts/vendor_common.sh): only this folder is uploaded, so it copies the shared `Common/cdg_common` into `src/` (git-ignored; locally the app and tests use `Common/` directly). It has been deployed and run on Databricks Apps (app `dr13-review-dev`): it seeded itself on first start and restored from the Delta tables after a redeploy. The one-time setup (schema, warehouse resource, permissions) is in the [repository README](../README.md#deploying-from-this-repository).

To deploy a new version, from the repository root, with the [Databricks CLI](https://docs.databricks.com/dev-tools/cli/) signed in (`-p <profile>` if it is not your default):

```bash
# 1. Copy the shared code into this folder
"Vocational License (Taxi) Update/scripts/vendor_common.sh"

# 2. Make a clean copy to upload: never Data/ (real NRICs) or work/ (local data, including Real Drivers)
rsync -a --exclude Data --exclude work --exclude tests --exclude __pycache__ \
  "Vocational License (Taxi) Update/" /tmp/dr13_upload/

# 3. Upload it and deploy
databricks workspace import-dir /tmp/dr13_upload "/Workspace/Users/<you>/dr13_app" --overwrite
databricks apps deploy dr13-review-dev --source-code-path "/Workspace/Users/<you>/dr13_app"

# 4. Stop the app when you are done (it keeps running, and using compute, until stopped)
databricks apps stop dr13-review-dev
```

Starting a stopped app redeploys its last version first, so a new deploy may have to wait a few minutes for that to finish. Without the Real Drivers file, the deployed app has only Comfort and CityCab, and the live OneMotoring check is hidden there.

Its data is kept in Delta tables in `<catalog>.dr13`, written through a SQL warehouse, as DR-10's review app does. Unlike DR-10, the warehouse is never in an officer's wait. Earlier tests showed 1 to 3 seconds per warehouse statement, which was too slow for every click.

- **While running:** the app reads and writes its local disk, as it does on a laptop. A background thread copies each changed table to its own Delta table every few seconds. Saving problems are written to the app log (Compute > Apps > the app > Logs), not shown to officers.
- **First start:** if the schema has no saved data, the app seeds the simulated FMS itself, so the setup script is not needed.
- **After a restart:** it rebuilds its local files from the Delta tables before showing any data. If that fails, the app stops rather than seeding over saved data.
- **Only one instance may write.** If a second instance starts, for example during a redeploy, the older one stops saving and records this in the app log.

| Local data | Delta table |
|---|---|
| `tables/cdg_sim/fms_vl/drivers.parquet` and the other Parquet tables | `cdg_sim__fms_vl__drivers`, … |
| Each table in each SQLite database, such as `cases` in `analytics/case_history.sqlite3` | `case_history__cases`, … |
| Other files, such as review evidence JSON | `app_files` (path, encoding, content) |
| Which version of each table belongs to the last complete save | `_mirror_manifest` |

Each table is replaced in one statement, and `_mirror_manifest` is written last. A restore reads every table at the version the manifest names, so a save cut off halfway is never restored as a mix of two states. Each save rewrites a changed table in full. That is fine for the demo data but grows with the case history.

The tables can be queried like any other Delta table, but treat them as read-only. The app overwrites them on its next save.

## Not built yet (PoC scope)

Compared with the To-Be process, these steps are not in the app. Most need systems or data that were not provided:

- **A weekly scheduled run.** The checks and the first SMS run when the app is opened; `run_automatic_steps` is ready for a scheduled Databricks job.
- **Screenshots and OCR.** The app reads the (simulated) portals directly, instead of an officer uploading OneMotoring and Traffic Police screenshots for the agent to read. This is a design choice for the PoC.
- **Automatic FMS update.** An officer approves every FMS change; the agent does not update FMS on its own. Only the expiry, update status and update time are written (3 of the 23 FMS fields), and no screenshots are attached or kept for 3 years.
- **Messages:** individual follow-up SMS after the first one, and reading drivers' SMS replies.
- **Calls:** no Genesys or Webex integration; relief-driver and next-of-kin contact details are not in the data; call remarks stay in the app instead of being written to FMS.
- **After the deadline:** the relief-driver path (drives until 23:30, resigns, deposit refunded next working day), the "vehicle not returned" escalation (next of kin, GPS, towing), and closing the account or resigning the driver.
- **Checking age before the portals.** The age limit is applied, but together with the portal checks rather than before them.
- **Portal down:** a driver who cannot be checked is flagged for manual review; there is no email-to-LTA fallback.

## Code and documents

There is no `docs/` folder for DR-13 in this repository yet, so the code is the main reference.

| Topic | Where |
|---|---|
| App screens | [app.py](app.py) |
| Local setup step | [Setup Simulated FMS.py](Setup%20Simulated%20FMS.py) |
| Settings | [config.yml](config.yml) |
| Licence decision rules | [evaluation.py](src/dr13/evaluation.py), [combined_evaluation.py](src/dr13/combined_evaluation.py) |
| Simulated portals and SMS | [mock_onemotoring.py](src/dr13/mock_onemotoring.py), [mock_tpp.py](src/dr13/mock_tpp.py), [mock_moobicast.py](src/dr13/mock_moobicast.py) |
| Live OneMotoring check | [live_onemotoring.py](src/dr13/live_onemotoring.py) (browser session), [live_onemotoring_ui.py](src/dr13/live_onemotoring_ui.py) (app panel) |
| Entities, including Real Drivers | [fms_setup.py](src/dr13/fms_setup.py), [real_drivers.py](src/dr13/real_drivers.py) |
| Reminders and follow-ups | [reminders.py](src/dr13/reminders.py), [followups.py](src/dr13/followups.py), [rechecks.py](src/dr13/rechecks.py) |
| Automatic steps (first SMS) | [activity_steps.py](src/dr13/activity_steps.py) (`run_automatic_steps`), [reminders.py](src/dr13/reminders.py) |
| Officer-facing labels | [labels.py](src/dr13/labels.py) |
| Officer decisions and FMS updates | [officer_decisions.py](src/dr13/officer_decisions.py), [approvals.py](src/dr13/approvals.py), [fms_updates.py](src/dr13/fms_updates.py) |
| Vehicle returns and their dates | [vehicle_returns.py](src/dr13/vehicle_returns.py) |
| Databricks storage | [delta_state.py](src/dr13/delta_state.py), and the earlier warehouse-only storage in [storage_access.py](src/dr13/storage_access.py) |
| Tests | [tests/](tests/): Delta storage, past-expiry worklist and returns, return dates, automatic first SMS |
| Shared platform | [Common/README.md](../Common/README.md) |

The plan and data documents are not in this repository. They are in the original `Capstone_Project_Code` workspace, under `Shared/Vocational License (Taxi) Update/Plan/`: `DR13_Vocational_Licence_Plan.md`, `data_requirements_dr13.md`, `data_profile_drivers.md` and `output_schema_mapping.md`.

