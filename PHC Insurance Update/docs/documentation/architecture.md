# Architecture

## Layers
- `Shared/Common/cdg_common`: reusable across DR-10 and DR-13: storage (`get_store`: Delta on Databricks, parquet locally), config (`ref.*` tables), case model with append-only audit trail, plate/NRIC checks, dates, PII masking, metrics, adapter interfaces, and `llm.py` (the one LLM client). No simulations live here.
- `config.yml`: all settings of the workflow in one file. `misc/`: the plan documents and the real sample report (not used by the code).
- `src/dr10`: the DR-10 workflow. `pipeline.py` has the commands (`setup`, `run_daily`, `run_weekly`, `run_all`); each folder has a `main.py` with the main logic of its step and supporting files next to it.
  - `ingestion/`: FMS query (JSON list) -> cases, reminder drafts and the call list, mailbox ingestion.
  - `ocr_extraction/`: OCR -> markdown file -> LLM -> JSON fields. No other extractor, no merge, no confidence score.
  - `validate_insurance/`: the checks (R1-R5, then R6-R11), routing from hard / soft failures, one LLM summary, driver emails.
  - `actions/`: officer approval -> FMS write, weekly follow-up. `app/`: Streamlit app, dashboard, reporting. `eval/`: why OCR / the LLM failed.
  - `simulate_connection/`: the fake FMS (SQLite, also the report API) and the fake mailbox (`.eml`). Only `context.py` may import it (`tests/test_architecture.py`).
  - `synthesise_mock_data/`: the setup loader (csv -> mock FMS, test documents -> mailbox). It generates nothing.
- `notebooks/`, `scripts/`: the same commands for Databricks and for the laptop. `resources/*.yml` (repo root): the demo job, the paused scheduled pipeline, the OCR check, the app.

## Data flow
setup: `mock_data/fms/*.csv` -> mock FMS; test documents -> DR mailbox.
daily: FMS API JSON list -> `ops.cases` + reminder drafts / call list -> automatic D-30/D-14/D-7 delivery when enabled in `ops.reminder_settings` -> `dr10.inbound_docs` -> OCR + markdown + LLM (`dr10.extractions`) -> five checks (`dr10.check_results`) + route and summary (`dr10.routes`) -> officer review / approval -> FMS update (needs a valid `approval_id`) -> gold views for the dashboard.
Every state change is an event in `ops.case_events`; nothing is edited in place.

## Safety design
- No FMS write without an officer approval recorded in the audit trail.
- Auto-verification only when every check passes, including "the extracted values are really written in the document". If no LLM answers, the document goes to an officer (`EXTRACTION_FAILED`), never rejected unread.
- The LLM only reads and explains; routing never depends on a model score. Cover notes are never bulk-approved.
- No SMS and no automated calls: the officer call list is a reminder to phone.
- Automatic insurance reminders are off by default; enabling them sends eligible pending drafts, while drafts with identification issues remain pending.
- Idempotent steps: re-running creates no duplicate cases, reminder drafts, events or LLM calls.
- PII is masked in logs; real driver data stays out of git. Only OCR text of insurance documents is sent to the LLM, never database rows.
