# Runbook

## The commands (demo: one after the other)
| Command | Local | Databricks notebook |
|---|---|---|
| 1 Setup (once; loads the mock records, opens the cases and creates reminder drafts, leaves the 9 documents unread in the mailbox) | `python "Shared/PHC Insurance Update/scripts/setup.py"` | `01_setup` |
| 2 Daily ingestion | `.../scripts/run_daily.py` | `02_daily_ingestion` |
| 3 Weekly reminders | `.../scripts/run_weekly.py` | `03_weekly_reminders` |
| The scheduled pipeline (all three; weekly on Mondays) | `.../scripts/run_pipeline.py` | `00_run_pipeline` (job `dr10_main_pipeline`, every 30 min, created paused) |
| Why did OCR / the LLM fail? | `.../scripts/ocr_check.py` | `06_ocr_check` |
Options: `--root .data` (where the mock FMS, mailbox and tables go), `--date YYYY-MM-DD` (default today; the mock data is dated around 2026-10-25), `setup.py --reset` reloads the mock records.

## Reminder review examples
Use a fresh data root and the sample date so the fixed examples are exactly 7, 14, and 30 days from expiry:

```bash
python "PHC Insurance Update/scripts/setup.py" --root .data_reminder_demo --date 2026-11-13
CDG_DATA_ROOT=.data_reminder_demo CDG_RUN_DATE=2026-11-13 python -m streamlit run "PHC Insurance Update/src/dr10/app/main.py"
```

The Dashboard and Reminders tabs show `SYN9010X` at D-7 with a missing email, `SYN9011X` at D-14 with a missing driver name, and `SYN9012X` as an eligible D-30 draft. Issues appear on the individual reminder drafts; the Reminders tab's **Sent** list tracks reminders sent on the selected run date. If reusing an existing data root, add `--reset` to the setup command to reload the updated mock FMS CSVs, then refresh the app with the same root and date.

## First time on Databricks
1. Run `Shared/Common/notebooks/00_setup_unity_catalog.py` (set `CDG_CATALOG` to a catalog you may create, e.g. `workspace` on Free Edition).
2. Nothing to configure for the LLM: on a cluster the Databricks model is reached with the notebook's own login.
3. Run `99_run_tests.py`, then the job `dr10_demo` (setup -> daily -> weekly -> dashboard views).

## Review app
Locally: `CDG_DATA_ROOT=.data .venv/bin/python -m streamlit run "Shared/PHC Insurance Update/src/dr10/app/main.py"` (restart it after code changes). On Databricks: `databricks bundle deploy -t demo`, then start `dr10-review-demo`.

## Troubleshooting
- Document unreadable/encrypted: a RESUBMISSION_REQUESTED case with the reason; see `dr10.extractions.flags`.
- `EXTRACTION_FAILED` ("the LLM could not be reached"): no model answered; the check detail says why. The scripts print the LLM status first. Fix the cause (`databricks auth login`, and `export DATABRICKS_CONFIG_PROFILE=<your profile>` if it is not the default profile), then run the daily command again: those documents are read again automatically. Also check `<root>/llm_usage.json` (budget used up?).
- Not sure why a document was read wrong: run the OCR check; it says OCR or LLM and why.
- Tests: `.venv/bin/python -m pytest` from the repo root, or notebook `99_run_tests`.
