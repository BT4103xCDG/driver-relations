# Runbook

## The commands (demo: one after the other)
| Command | Local | Databricks notebook |
|---|---|---|
| 1 Setup (once; loads the mock records, opens the 74 cases and sends the reminders, leaves the 9 documents unread in the mailbox) | `python "Shared/PHC Insurance Update/scripts/setup.py"` | `01_setup` |
| 2 Daily ingestion | `.../scripts/run_daily.py` | `02_daily_ingestion` |
| 3 Weekly reminders | `.../scripts/run_weekly.py` | `03_weekly_reminders` |
| The scheduled pipeline (all three; weekly on Mondays) | `.../scripts/run_pipeline.py` | `00_run_pipeline` (job `dr10_main_pipeline`, every 30 min, created paused) |
| Why did OCR / the LLM fail? | `.../scripts/ocr_check.py` | `06_ocr_check` |
Options: `--root .data` (where the mock FMS, mailbox and tables go), `--date YYYY-MM-DD` (default today; the mock data is dated around 2026-10-25), `setup.py --reset` reloads the mock records.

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
