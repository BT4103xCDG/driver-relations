"""DR-10 PHC insurance update: automation of expiry tracking, document capture, extraction, checking and FMS update.

Package map (every folder has a main.py with the main logic of its step; the other files support it)
----------------------------------------------------------------------------------------------------
pipeline.py            setup / daily / weekly / run_all: the commands and the one scheduled pipeline
ingestion/             FMS query -> cases, email reminders and call list, mailbox ingestion
ocr_extraction/        OCR -> markdown -> LLM -> JSON fields
validate_insurance/    the 5 checks, routing (AUTO_VERIFIED / NEEDS_REVIEW / RESUBMISSION_REQUESTED), LLM summary, driver emails
actions/               main.py: officer approval -> FMS update; followup.py: weekly follow-up
app/                   main.py: Streamlit review app; service, dashboard, reporting behind it
eval/                  main.py: why did OCR / the LLM fail on a test document
simulate_connection/   the fake FMS database and the fake mailbox (only context.py may import these)
synthesise_mock_data/  setup: loads the mock FMS records and the test documents (no generators)
"""
WORKFLOW = "dr10"
