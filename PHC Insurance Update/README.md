# DR-10: PHC insurance update

Automates the renewal of private-hire car (PHC) insurance records. It finds vehicles whose insurance is expiring, overdue or missing, prepares reminders for identifiable insurance expiring within 30, 14, or 7 days, reads the documents drivers send back, and prepares each case for an officer to approve. Officers can enable automatic delivery in the Reminders tab; valid pending reminders are sent when enabled, while reminders with issues stay flagged for review. Overdue and uninsured cases go to an officer's call list instead of receiving reminders. Only an officer approval can write to FMS.

FMS and the mailbox are simulated. The OCR and the LLM are real.

## What it does

1. **Finds the cases.** It queries the FMS for vehicles expiring within 60 days, overdue, or with no insurance on record, and opens one case per vehicle.
2. **Prepares driver reminders.** Drafts are created only for identifiable insurance expiring within 30, 14, or 7 days. Overdue and uninsured cases do not receive reminder emails; they go on the officer's call list. Officers can review and send eligible drafts individually or use **Send all**. There is no SMS or automated calling.
3. **Reads the documents.** OCR turns each document into markdown, and the LLM fills a JSON of fields from that markdown.
4. **Runs the checks.** R1-R5 decide whether the insurance is valid; R6-R11 only send a doubtful document to an officer.

   | Check | Question |
   |---|---|
   | R1 | Can it be read as an insurance certificate or cover note? |
   | R2 | Does the vehicle number match the case? |
   | R3 | Is the insurance not expired? |
   | R4 | Does it extend the cover FMS already holds? |
   | R5 | Does the AI's reading match the OCR text (no guessed or repaired values)? |
   | R6 | Does the document give a single expiry date? |
   | R7 | Does the new cover start without a gap? |
   | R8 | Is the policy number not used by another vehicle? |
   | R9 | Is the text free of instructions aimed at the model? |
   | R10 | Does it cover private-hire use? |
   | R11 | Is the policyholder the one FMS holds, or the driver? |

5. **Routes the result.**

   | Check result | Route | What happens next |
   |---|---|---|
   | Hard failure | `RESUBMISSION_REQUESTED` | The driver is emailed |
   | Soft failure | `NEEDS_REVIEW` | An officer reviews it |
   | All pass | `AUTO_VERIFIED` | It waits for officer approval, which can be done in bulk |

6. **Officer review.** A Streamlit app shows the queue, each case's checks and an LLM summary of what failed, and a dashboard. Approving a case writes to the FMS and closes it.

The details are in [how_it_works.md](docs/documentation/how_it_works.md).

## Run it locally

Run every command from the **repository root**.

### 1. Install

Use Python 3.10 to 3.12.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r Common/requirements.txt \
  -r "PHC Insurance Update/requirements.txt" \
  -r "PHC Insurance Update/simulation/requirements.txt"
```

### 2. Choose a demo

| | Pipeline demo | Simulation demo |
|---|---|---|
| Shows | The real pipeline on the nine test documents | Weeks of driver and officer email exchanges on generated documents |
| Needs the test pack | Yes | No |
| Needs a Databricks login | Yes, to read documents | No, a stand-in replaces the LLM |

### Pipeline demo

**Before you start:**

- **Add the test pack.** It holds fictional documents but is git-ignored, so it does not come with a clone. Get `Mock PHC Insurance Test Pack` from a teammate and place it at `PHC Insurance Update/Data/Mock PHC Insurance Test Pack/`. Without it, `setup.py` stops with `FileNotFoundError`. The phone photo used by `tests/test_ocr_regression.py` (`tests/data/`) is git-ignored the same way; without it those two tests are skipped.
- **Log in for the LLM.** Run `databricks auth login --host https://<your-workspace>`, and `export DATABRICKS_CONFIG_PROFILE=<profile>` if it is not your default profile. Without a login, documents that need the LLM go to `NEEDS_REVIEW` as `EXTRACTION_FAILED`. They are read again on the next daily run once the login works.

**Run the steps** in two terminals, so you can watch the app change:

```bash
# Terminal 1: load the mock FMS, put the 9 documents in the mailbox, open the cases
.venv/bin/python "PHC Insurance Update/scripts/setup.py" --root .data --date 2026-10-25

# Terminal 2: open the officer review app, and leave it running
CDG_DATA_ROOT=.data CDG_RUN_DATE=2026-10-25 .venv/bin/python -m streamlit run "PHC Insurance Update/src/dr10/app/main.py"

# Terminal 1: query FMS, draft reminders, read and check the documents, route them
.venv/bin/python "PHC Insurance Update/scripts/run_daily.py" --root .data --date 2026-10-25

# Terminal 1: chase unanswered rejections, update the call list
.venv/bin/python "PHC Insurance Update/scripts/run_weekly.py" --root .data --date 2026-11-02
```

| After | Refresh the browser and you see |
|---|---|
| Setup | The open cases and the call list. The 9 documents are still unread |
| Daily run | The 9 documents routed, and the status counts in the sidebar changed |
| Weekly run | Little change in the app, because this step mainly sends follow-up emails |

Always pass `--root .data`. The scripts' default location is the folder *above* the repository.

To start again, delete `.data`. To run all the steps in one command, as the schedule does, use `scripts/run_pipeline.py`.

**Expected result:** the daily run should route the nine documents as 4 `NEEDS_REVIEW` and 5 `RESUBMISSION_REQUESTED` (3 / 1 / 5 with only checks R1-R5). See [Known issues](#known-issues) for why `Income.png` can shift this to 3 needs review / 6 sent back.

The mock FMS dates move with the run date (setup shifts them from `sim.mock_data_as_of`), so the reminder review examples appear on any day. Automatic delivery is off by default and can be enabled in the Reminders tab. The mock fleet includes D-7, D-14, and D-30 cases, shown on the Reminders tab; missing-email and missing-name issues appear on their individual reminder drafts and are not sent automatically. If reusing an existing data root, run setup with `--reset` to reload the mock FMS CSVs.

### Simulation demo

```bash
# Open the officer app with the Emails page and the Live / Simulation switch
CDG_DATA_ROOT=.data_demo .venv/bin/python -m streamlit run "PHC Insurance Update/simulation/app/main.py"
```

When the app starts it simulates the history from 25 Oct 2026 up to today once (about a minute): drivers reply, reminders go out, and simulated officers work the queue until 5 days before today, so the latest documents are left for you. Today always opens with at least one document where the AI and the OCR disagree (Needs officer review), so that check can be shown. Then the sidebar offers two worlds, each with the **Officer review** and **Emails** pages:

- **Live**: today in Singapore, the way an officer would use it. Only today can be changed. It is kept between restarts and moves on with the real date; it starts again from the history when the code changes.
- **Simulation**: a sandbox with the same history. Pick any day (past, today or ahead) and change anything; **Next day**, **Next week** and **Restart simulation** are in the sidebar. It is rebuilt each time the app starts. Delete the `CDG_DATA_ROOT` folder to rebuild Live too.

Today's work shows three lists, each case on exactly one: **In progress**, **Expired** (insurance ran out; remove the vehicle from FMS) and **Closed** (renewed, or removed from FMS). Click a row to open the case in a window.

To measure the whole process instead of watching it, run all 28 days in one go and write the business-value report:

```bash
.venv/bin/python "PHC Insurance Update/scripts/run_scenario.py" --start 2026-10-25 --days 28 --seed 3
.venv/bin/python "PHC Insurance Update/scripts/run_scenario.py" --baseline
```

Do not pass `--root .data` here. `--start` clears the DR-10 data under its root, and the default `.data_scenario` keeps your pipeline demo safe.

The stand-in reads every document perfectly, so the simulation shows how the process behaves, not how accurate the reading is. Only the pipeline demo measures reading accuracy.

### Tests

Add the test pack first, because many tests depend on it.

```bash
.venv/bin/pip install pytest duckdb
PYTHONPATH="Common:PHC Insurance Update/src" .venv/bin/python -m pytest Common/tests "PHC Insurance Update/tests"
```

With the pack on a fresh clone, 5 tests are expected to fail, for the reasons under [Known issues](#known-issues).

## On Databricks

The same functions run through the notebooks in [notebooks/](notebooks/). State moves to Delta tables and a Unity Catalog volume, and the LLM uses the workspace's own identity, so no key is needed. See [databricks.md](docs/how-to-run/databricks.md) for the full guide, and the [repository README](../README.md#on-databricks) for what deploying from this repository still needs.

## Known issues

- **`Income.png` depends on the OCR library versions.** On a clean Python 3.12 install, OCR misses the vehicle number on this scan, so it routes to `RESUBMISSION_REQUESTED` instead of `NEEDS_REVIEW`. Three tests fail for this reason: one in `test_pipeline.py` and two in `test_routing_pipeline.py`.
- **Two OCR tests need a file git does not track.** `tests/data/phone_photo_1551x2017.jpg` is caught by the `**/Data/` ignore rule on case-insensitive filesystems such as macOS. Those tests fail on a fresh clone.
- **Some documents describe the older folder layout.** They use a `Shared/` prefix, which you can drop, and they mention `tools/`, `resources/`, `databricks.yml` and `pytest.ini`, which are not in this repository.

## Documents

| Topic | Document |
|---|---|
| Start-to-end explanation | [how_it_works.md](docs/documentation/how_it_works.md) |
| Components, data flow and safety design | [architecture.md](docs/documentation/architecture.md) |
| Commands and troubleshooting | [runbook.md](docs/documentation/runbook.md) |
| Scripts and notebooks compared | [how-to-run/README.md](docs/how-to-run/README.md) |
| Testing on Databricks | [databricks.md](docs/how-to-run/databricks.md) |
| The five checks, with examples | [validation_checks.md](docs/documentation/validation_checks.md) |
| Replacing the simulation with CDG's FMS and mailbox (after handover) | [going_live.md](docs/handover/going_live.md) |
| Deploying the demo app (simulation included) on Databricks | [simulation/deploy/README.md](simulation/deploy/README.md) |
| How OCR results are validated | [ocr_validation.md](docs/documentation/ocr_validation.md) |
| LLM endpoint, prompts and budget | [llm_guide.md](docs/documentation/llm_guide.md) |
| Changing settings in `config.yml` | [threshold_guide.md](docs/documentation/threshold_guide.md) |
| Replacing the simulated FMS and mailbox | [adapter_swap_guide.md](docs/documentation/adapter_swap_guide.md) |
| Assumptions and limits | [assumptions_and_limits.md](docs/documentation/assumptions_and_limits.md) |
| Plan and ticket list | [DR10_PHC_Insurance_Plan.md](docs/plan/DR10_PHC_Insurance_Plan.md) |
| Data requirements and profile | [data_requirements_dr10.md](docs/plan/data_requirements_dr10.md), [data_profile_vf_report.md](docs/plan/data_profile_vf_report.md) |
| Simulation demo run-book | [demo_runbook.md](simulation/docs/demo_runbook.md) |
| Simulation assumptions and limits | [simulation assumptions_and_limits.md](simulation/docs/assumptions_and_limits.md) |
| Simulation check and confidence design | [design_checks_and_confidence.md](simulation/docs/design_checks_and_confidence.md) |
