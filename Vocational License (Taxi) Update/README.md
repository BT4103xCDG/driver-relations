# DR-13: Vocational license (taxi) update

A proof-of-concept Streamlit app for taxi vocational licence (TDVL) renewals. It lists drivers whose licence is expiring, checks them against simulated portals, plans reminders and follow-ups, and lets an officer approve the FMS update.

Everything external is simulated: the FMS, OneMotoring, Traffic Police and Moobicast SMS. No real message is sent and no LLM is used. The bundled records are synthetic. The one exception is the optional [live OneMotoring check](#live-onemotoring-check), which looks up [Real Drivers](#real-drivers-demo) on the real site while a person solves each CAPTCHA.

## What it does

Each stage is a tab in the app.

| Tab | What it does |
|---|---|
| **FMS** | Lists drivers by entity (Comfort, CityCab, Real Drivers) with an expiry in the next 7, 14, 30 or 60 days, and flags missing expiry dates |
| **OneMotoring** | Runs a simulated licence enquiry per driver, parses the returned page, and evaluates the result. For Real Drivers it can also run the [live OneMotoring check](#live-onemotoring-check) |
| **Traffic Police** | Runs a simulated driving licence check and combines it with the OneMotoring result |
| **Moobicast** | Previews and records simulated SMS reminders, plans follow-ups, records outcomes, and rechecks drivers who say they have renewed |
| **Officer review** | An officer approves or rejects a proposed expiry change. Approval updates the simulated FMS with an audit record and closes the case |
| **Outstanding cases** | Shows all saved open cases, including ones outside the selected window |
| **Case history** | Shows saved cases and every observation made for them |
| **Insights** | Shows dashboard charts over the saved data |

Evaluation outcomes:

| Outcome | Meaning |
|---|---|
| `POSSIBLE_RENEWAL` | The portal shows a valid licence with a later expiry than FMS. It still needs the driving licence check and officer approval |
| `PENDING_RENEWAL` | The portal shows the same expiry as FMS, so the driver stays on the renewal worklist |
| `NOT_ELIGIBLE_RENEWAL` | The portal says the driver is not eligible. Reminders stop and an officer reviews the case |
| `VL_INVALID` | The licence is expired, suspended or revoked, so the case is escalated to an officer |
| `AGE_LIMIT_EXIT` | The driver is 75 or older, today or at expiry. Reminders stop and an officer reviews the exit arrangements |
| `MANUAL_REVIEW` | The inputs or the portal response cannot be relied on |

Drivers aged 65 or over at expiry also get a `MEDICAL_REQUIRED` flag. An evaluation never changes FMS. Only an officer approval does.

## Run it locally

Run every command from the **repository root**. Python 3.12 is tested.

```bash
# 1. Install
python3.12 -m venv .venv
.venv/bin/pip install -r "Vocational License (Taxi) Update/requirements.txt"

# Optional, only for the live OneMotoring check: the browser it drives
.venv/bin/python -m playwright install chromium

# 2. Create the simulated FMS (500 synthetic drivers, plus any Real Drivers you added)
.venv/bin/python "Vocational License (Taxi) Update/Setup Simulated FMS.py"

# 3. Start the app
CDG_RUN_DATE=2026-10-25 .venv/bin/python -m streamlit run "Vocational License (Taxi) Update/app.py"
```

`CDG_RUN_DATE` pins the simulated "today" so results stay the same between runs. Leave it out to use today's date in Singapore. Audit timestamps always use the real time.

**Where the data goes:** `work/simulated_fms/`. Running setup again keeps existing data, so delete that folder to start clean. `work/` is not git-ignored, so take care not to commit it.

**Using the CDG report:** if `Data/CDG_VL_Report_500.xlsx` is in this folder, setup seeds from it instead of the synthetic [vl_report.csv](mock_data/fms/vl_report.csv). `Data/` is git-ignored, so the report stays out of the repository.

## Real Drivers (demo)

"Real Drivers" is a third entity for demonstrating renewals with drivers you supply. Their details are **not in the repository** and must not be committed. Add them on your own computer only.

**Where to add them:** append one row per driver to the end of [mock_data/fms/vl_report.csv](mock_data/fms/vl_report.csv), after the 500 synthetic rows. Each row needs all 23 columns of that file:

| Column | What to put |
|---|---|
| `Entity` | `Real Drivers`, exactly |
| `NRIC` | The driver's NRIC/FIN. It must pass the checksum, and must not repeat another row |
| `Name` | The driver's name |
| `DOB` | Date of birth as `YYYY-MM-DD`. The live check needs it |
| `VL_Expiry_Date` | FMS licence expiry as `YYYY-MM-DD`. Pick a date inside the app's expiry window (next 7, 14, 30 or 60 days from the run date) or the driver will not appear in the worklist |
| `VL_Expiry_Date_LTA` | The same date as `VL_Expiry_Date` |
| `VL_ISSUE_D` | Issue date, for example 3 years before the expiry |
| `Driver_Type`, `RENTAL_TYPE_C` | `HIRER` and `DAILY`, or `RELIEF` and `RELIEF_SHIFT` |
| `Status` | `ACTIVE` |
| `AGE` | Age on the snapshot date |
| `MOBILE1_N` | A mobile number. Leaving every contact field blank flags the driver as missing contact details |
| `VL_TYPE_LTA`, `VL_STATUS_LTA`, `UPDATE_STATUS_FMS`, `VLCHECK_STATUS` | `TDVL`, `VALID`, `NOT_REQUIRED` and `MATCHED` |
| Everything else | Leave blank |

Copy an existing `MATCHED` row as a template if that is easier.

**Then rebuild the simulated FMS**, because setup never changes tables that already exist. This clears saved cases, approvals and SMS:

```bash
rm -rf work/simulated_fms
.venv/bin/python "Vocational License (Taxi) Update/Setup Simulated FMS.py"
```

**Keep them out of git:** after adding them, `vl_report.csv` shows as modified. Do not commit or push that change. If you need to commit something else, stage files by name rather than with `git add -A`.

**How the app treats Real Drivers:** the simulated OneMotoring check always says they are due for renewal, and the simulated Traffic Police check always gives a valid driving licence, so the renewal flow is not blocked. Everything else works as for other drivers.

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
| `DR13_STATE_VOLUME` | On Databricks, the Unity Catalog volume for backups |

## On Databricks

The app has code for running as a Databricks App, but this repository has no deployment definition for it yet and this path has not been tested from here. See the [repository README](../README.md#on-databricks) for what is needed.

With `DR13_STATE_VOLUME` set to a Unity Catalog volume path:

- **First start:** the app seeds the simulated FMS itself, so the setup script is not needed.
- **While running:** it works on the app's local disk, because SQLite cannot run on a volume. Changes are backed up to the volume every few seconds as `dr13_state.tar.gz`.
- **After a restart:** it restores the latest backup before showing any data. If that restore fails, the app stops rather than seeding over saved data.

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
| Entities, including Real Drivers | [fms_setup.py](src/dr13/fms_setup.py) |
| Reminders and follow-ups | [reminders.py](src/dr13/reminders.py), [followups.py](src/dr13/followups.py), [rechecks.py](src/dr13/rechecks.py) |
| Officer decisions and FMS updates | [officer_decisions.py](src/dr13/officer_decisions.py), [approvals.py](src/dr13/approvals.py), [fms_updates.py](src/dr13/fms_updates.py) |
| Databricks storage | [volume_state.py](src/dr13/volume_state.py), [storage_access.py](src/dr13/storage_access.py) |
| Shared platform | [Common/README.md](../Common/README.md) |

The plan and data documents are not in this repository. They are in the original `Capstone_Project_Code` workspace, under `Shared/Vocational License (Taxi) Update/Plan/`: `DR13_Vocational_Licence_Plan.md`, `data_requirements_dr13.md`, `data_profile_drivers.md` and `output_schema_mapping.md`.

DR-13 has no automated tests in this repository.
