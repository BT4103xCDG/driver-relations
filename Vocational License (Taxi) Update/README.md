# DR-13: Vocational license (taxi) update

A proof-of-concept Streamlit app for taxi vocational licence (TDVL) renewals. It lists drivers whose licence is expiring, checks them against simulated portals, plans reminders and follow-ups, and lets an officer approve the FMS update.

Everything external is simulated: the FMS, OneMotoring, Traffic Police and Moobicast SMS. No real message is sent and no LLM is used. The bundled records are synthetic. The one exception is the optional [live OneMotoring check](#live-onemotoring-check), which looks up [Real Drivers](#real-drivers-demo) on the real site while a person solves each CAPTCHA.

## What it does

Each stage is a tab in the app. The officer's own work comes first, then the checks the app runs for them, then the dashboard.

| Tab | What it does |
|---|---|
| **Officer review** | An officer approves or rejects a proposed expiry change. Approval updates the simulated FMS with an audit record and closes the case |
| **Outstanding cases** | Shows all saved open cases, including ones outside the selected window. Filters: return due, overdue (past expiry), within or beyond the selected window, and drivers who reported a renewal. When a [vehicle return](#vehicle-returns) is due, an officer records it here, which closes the case |
| **Moobicast** | Previews and records simulated SMS reminders, plans follow-ups, records outcomes, and rechecks drivers who say they have renewed |
| **FMS** | Lists drivers by entity (Comfort, CityCab, Real Drivers) with an expiry in the next 7, 14, 30 or 60 days, and flags missing expiry dates. Drivers whose licence has already expired stay on the list while their case is open, as `EXPIRED_NOT_RENEWED` (return the vehicle). The portals keep being checked, so a driver who did renew, but whose FMS record is out of date, goes to officer review instead |
| **OneMotoring** | Runs a simulated licence enquiry per driver, parses the returned page, and evaluates the result. For Real Drivers it can also run the [live OneMotoring check](#live-onemotoring-check) |
| **Traffic Police** | Runs a simulated driving licence check and combines it with the OneMotoring result |
| **Insights** | Shows dashboard charts over the saved case history. The saved cases themselves are under **Data behind these charts** at the bottom |

Evaluation outcomes:

| Outcome | Meaning |
|---|---|
| `EXPIRED_NOT_RENEWED` | The FMS expiry has passed and OneMotoring shows no renewal. The driver must not drive: the next action is to stop driving and arrange the vehicle return today. This comes before every other outcome |
| `POSSIBLE_RENEWAL` | The portal shows a valid licence with a later expiry than FMS. It still needs the driving licence check and officer approval |
| `PENDING_RENEWAL` | The portal shows the same expiry as FMS, so the driver stays on the renewal worklist |
| `NOT_ELIGIBLE_RENEWAL` | The portal says the driver is not eligible. Reminders stop and an officer reviews the case |
| `VL_INVALID` | The licence is expired, suspended or revoked, so the case is escalated to an officer |
| `AGE_LIMIT_EXIT` | The driver is 75 or older, today or at expiry. Reminders stop and an officer reviews the exit arrangements |
| `MANUAL_REVIEW` | The inputs or the portal response cannot be relied on |

Drivers aged 65 or over at expiry also get a `MEDICAL_REQUIRED` flag. An evaluation never changes FMS. Only an officer approval does.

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

**Where the data goes:** `work/simulated_fms/`. Running setup again keeps existing data, so delete that folder to start clean. `work/` is not git-ignored, so take care not to commit it.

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

**2. Build the simulated FMS.** Setup adds the drivers as the `Real Drivers` entity and fills in every other FMS field: each is an active hirer on daily rental with a valid TDVL and a placeholder mobile number. Their licence expiries are spread one per day starting 3 days after the run date (`CDG_RUN_DATE`, or today). So the first five always fall in the "Next 7 days" view and up to 28 in "Next 30 days".

```bash
.venv/bin/python "Vocational License (Taxi) Update/Setup Simulated FMS.py"
```

Setup never changes tables that already exist. To pick up a new or changed file, or to move the expiry dates up to a new run date, delete `work/simulated_fms/` and run setup again. This clears saved cases, approvals and SMS.

Setup stops with a message if the columns are not exactly `Name`, `NRIC`, `Date of Birth`, or, naming the row, if an NRIC fails the checksum, a date of birth cannot be read, or an NRIC repeats.

**How the app treats Real Drivers:** the simulated OneMotoring check always says they are due for renewal, and the simulated Traffic Police check always gives a valid driving licence, so the renewal flow is not blocked. Without the file, the app has no Real Drivers and works as before.

## Live OneMotoring check

The OneMotoring tab has a **Live OneMotoring check (Real Drivers only)** panel. Run locally only, because it opens a browser window on the same computer. It is hidden in the Databricks App.

Pressing **Open OneMotoring and check N Real Driver(s)** opens the real [OneMotoring VL renewal page](https://onemotoring.lta.gov.sg/content/onemotoring/home/driving/vocational_licence/vocational_licence_renewal.html) in Edge (or Chrome or Chromium). Then, for each Real Driver in the current worklist, it:

1. fills NRIC and date of birth,
2. waits up to 5 minutes for a person to tick the CAPTCHA (nothing solves or skips it),
3. submits and saves the portal's answer,
4. presses Reset and moves to the next driver.

Results appear in the panel with the same columns as the simulated table. **Stop** ends the run after the current driver, and so does closing the browser window. Nothing is written to FMS, and the evaluation and officer review further down still use the simulated responses.

Results are saved in `work/simulated_fms/onemotoring_live/`, which is git-ignored because it holds real licence data. Confirm with CDG that this use of the site is approved before running it with real drivers.

### Settings

Business settings are in [config.yml](config.yml):

| Setting | Default |
|---|---|
| Accepted driving licence classes | 3 and 3A |
| Medical check age | 65 |
| Exit age | 75 |
| First SMS | 60 days before expiry |
| Call task | 14 days before expiry |
| Relief or next-of-kin contact task | 7 days before expiry |
| Recovery review task | 1 day before expiry |

Environment variables:

| Variable | Purpose |
|---|---|
| `CDG_RUN_DATE` | Simulated date, as `YYYY-MM-DD` |
| `DR13_FMS_DATA_ROOT` | Use a different data folder |
| `DATABRICKS_WAREHOUSE_ID` | On Databricks, the SQL warehouse that writes the Delta tables. Setting it turns on the Delta mirror |
| `DR13_CATALOG`, `DR13_SCHEMA` | On Databricks, override `databricks.catalog` and `databricks.schema` in `config.yml` |

## On Databricks

The app is deployed from the repository root with [app.yaml](../app.yaml). It has been tested against a stand-in warehouse, but not yet on Databricks. See the [repository README](../README.md#deploying-from-this-repository) for the steps.

Its data is kept in Delta tables in `<catalog>.dr13`, written through a SQL warehouse, as DR-10's review app does. Unlike DR-10, the warehouse is never in an officer's wait. Earlier tests showed 1 to 3 seconds per warehouse statement, which was too slow for every click.

- **While running:** the app reads and writes its local disk, as it does on a laptop. A background thread copies each changed table to its own Delta table every few seconds. The header shows when it last saved.
- **First start:** if the schema has no saved data, the app seeds the simulated FMS itself, so the setup script is not needed.
- **After a restart:** it rebuilds its local files from the Delta tables before showing any data. If that fails, the app stops rather than seeding over saved data.
- **Only one instance may write.** If a second instance starts, for example during a redeploy, the older one stops saving and says so.

| Local data | Delta table |
|---|---|
| `tables/cdg_sim/fms_vl/drivers.parquet` and the other Parquet tables | `cdg_sim__fms_vl__drivers`, … |
| Each table in each SQLite database, such as `cases` in `analytics/case_history.sqlite3` | `case_history__cases`, … |
| Other files, such as review evidence JSON | `app_files` (path, encoding, content) |
| Which version of each table belongs to the last complete save | `_mirror_manifest` |

Each table is replaced in one statement, and `_mirror_manifest` is written last. A restore reads every table at the version the manifest names, so a save cut off halfway is never restored as a mix of two states. Each save rewrites a changed table in full. That is fine for the demo data but grows with the case history.

The tables can be queried like any other Delta table, but treat them as read-only. The app overwrites them on its next save.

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
| Officer decisions and FMS updates | [officer_decisions.py](src/dr13/officer_decisions.py), [approvals.py](src/dr13/approvals.py), [fms_updates.py](src/dr13/fms_updates.py) |
| Vehicle returns for expired licences | [vehicle_returns.py](src/dr13/vehicle_returns.py) |
| Databricks storage | [delta_state.py](src/dr13/delta_state.py), and the earlier warehouse-only storage in [storage_access.py](src/dr13/storage_access.py) |
| Tests | [tests/test_delta_state.py](tests/test_delta_state.py) |
| Shared platform | [Common/README.md](../Common/README.md) |

The plan and data documents are not in this repository. They are in the original `Capstone_Project_Code` workspace, under `Shared/Vocational License (Taxi) Update/Plan/`: `DR13_Vocational_Licence_Plan.md`, `data_requirements_dr13.md`, `data_profile_drivers.md` and `output_schema_mapping.md`.

DR-13 has no automated tests in this repository.
