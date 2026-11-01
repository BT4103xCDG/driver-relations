# Tuning without code changes

Every setting is in `Shared/PHC Insurance Update/config.yml`; each threshold has a comment saying what it does. Edit the file, or write a row to the
`ref.thresholds` table (rows with the same name win), and the next run uses it.
- `thresholds`: minimum remaining days, cover-note limits, report window, follow-up and call-task days, OCR limits, `llm_max_chars`, officer-time seconds.
- `reminder_calendar`: reminder offsets and the call-task day.
- `reason_catalog`: the driver wording of each reason and which reasons an officer may pick when sending a document back (the hard ones). The severity that decides the route is set in `validate_insurance/checks.py`.
- `templates`: email text.
- `llm`: the Databricks endpoint, the usage budget (requests and tokens per minute and per day), answer sizes. `sim`: mailbox address and folders. `app`: page title and defaults. `paths`: where the test documents and mock records are.
- `Shared/Common/cdg_common/ref_data/bucket_boundaries.csv`: the "bucket (days to expiry)" labels. `mock_data/fms/*.csv`: the mock FMS records (edit, then `setup.py --reset`).
