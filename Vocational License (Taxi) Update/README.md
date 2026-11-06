# DR-13: Vocational license (taxi) update

A proof-of-concept Streamlit app for taxi vocational licence (TDVL) renewals. It lists drivers whose licence is expiring, checks them against simulated portals, plans reminders and follow-ups, and lets an officer approve the FMS update.

Everything external is simulated: the FMS, OneMotoring, Traffic Police and Moobicast SMS. No real message is sent, no live portal is contacted, and no LLM is used. The bundled records are synthetic.

## What it does

Each stage is a tab in the app.

| Tab | What it does |
|---|---|
| **FMS** | Lists drivers by entity (Comfort, CityCab) with an expiry in the next 7, 14, 30 or 60 days, and flags missing expiry dates |
| **OneMotoring** | Runs a simulated licence enquiry per driver, parses the returned page, and evaluates the result |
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

# 2. Create the simulated FMS (500 synthetic drivers)
.venv/bin/python "Vocational License (Taxi) Update/Setup Simulated FMS.py"

# 3. Start the app
CDG_RUN_DATE=2026-10-25 .venv/bin/python -m streamlit run "Vocational License (Taxi) Update/app.py"
```

`CDG_RUN_DATE` pins the simulated "today" so results stay the same between runs. Leave it out to use today's date in Singapore. Audit timestamps always use the real time.

**Where the data goes:** `work/simulated_fms/`. Running setup again keeps existing data, so delete that folder to start clean. `work/` is not git-ignored, so take care not to commit it.

**Using the CDG report:** if `Data/CDG_VL_Report_500.xlsx` is in this folder, setup seeds from it instead of the synthetic [vl_report.csv](mock_data/fms/vl_report.csv). `Data/` is git-ignored, so the report stays out of the repository.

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
| Licence decision rules | [evaluation.py](../src/dr13/evaluation.py), [combined_evaluation.py](../src/dr13/combined_evaluation.py) |
| Simulated portals and SMS | [mock_onemotoring.py](../src/dr13/mock_onemotoring.py), [mock_tpp.py](../src/dr13/mock_tpp.py), [mock_moobicast.py](../src/dr13/mock_moobicast.py) |
| Reminders and follow-ups | [reminders.py](../src/dr13/reminders.py), [followups.py](../src/dr13/followups.py), [rechecks.py](../src/dr13/rechecks.py) |
| Officer decisions and FMS updates | [officer_decisions.py](../src/dr13/officer_decisions.py), [approvals.py](../src/dr13/approvals.py), [fms_updates.py](../src/dr13/fms_updates.py) |
| Databricks storage | [volume_state.py](../src/dr13/volume_state.py), [storage_access.py](../src/dr13/storage_access.py) |
| Shared platform | [Common/README.md](../Common/README.md) |

The plan and data documents are not in this repository. They are in the original `Capstone_Project_Code` workspace, under `Shared/Vocational License (Taxi) Update/Plan/`: `DR13_Vocational_Licence_Plan.md`, `data_requirements_dr13.md`, `data_profile_drivers.md` and `output_schema_mapping.md`.

DR-13 has no automated tests in this repository.
