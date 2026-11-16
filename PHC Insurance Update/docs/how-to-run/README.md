# How to run DR-10

| Where | Document |
|---|---|
| On Databricks (test the whole thing in your own workspace) | [databricks.md](databricks.md) |
| On your laptop (demo: setup, daily, weekly, the app) | [../documentation/runbook.md](../documentation/runbook.md) |

## Scripts and notebooks: the same thing in two wrappers

`scripts/` and `notebooks/` do **not** hold different logic. Both are thin wrappers that call the same functions in `src/dr10/pipeline.py`. The logic is in `src/dr10/`; the wrappers only adapt it to where it runs.

| | `scripts/*.py` (your laptop) | `notebooks/*.py` (Databricks) |
|---|---|---|
| Started by | you, in a terminal | you in the workspace, or a Databricks job |
| Finds the code by | `scripts/_common.py` adds `src/` and `Common/` to the path | the first cells add `<workspace folder>/Common` and `.../PHC Insurance Update/src` to the path (`sys.path`) |
| Installs libraries | the virtual environment | a `%pip install` cell |
| Inputs | command-line options (`--root`, `--date`, `--reset`) | widgets (`run_date`, `reset`) |
| Shows results by | `print` | `print` and `display()` |
| Stores state in | `<root>/tables/*.parquet` (a local folder, `.data` by default) | Delta tables in the catalog named in `config.yml` (`databricks.catalog`) |

| Step | Script | Notebook | Function they call |
|---|---|---|---|
| Setup | `scripts/setup.py` | `01_setup` | `pipeline.setup(ctx)` |
| Daily | `scripts/run_daily.py` | `02_daily_ingestion` | `pipeline.run_daily(ctx)` |
| Weekly | `scripts/run_weekly.py` | `03_weekly_reminders` | `pipeline.run_weekly(ctx)` |
| The scheduled pipeline | `scripts/run_pipeline.py` | `00_run_pipeline` | `pipeline.run_all(ctx)` |
| Dashboard views | | `04_dashboard_views` | `view_ddl(...)` |
| App check | | `05_review_app_check` | `ReviewService(...).queue()` |
| Why did OCR / the LLM fail | `scripts/ocr_check.py` | `06_ocr_check` | `eval.main.check_documents(ctx)` |
| Try the checks on a JSON | `scripts/check_json.py` | | `validate_insurance.main.check_json(...)` |
| Put a test email of your own in the simulated mailbox (local) | `scripts/send_test_email.py` | | `ctx.mailbox.deliver(...)` |

## Where `result = pipeline.run_all(ctx)` runs

```python
from dr10 import pipeline          # imports Shared/PHC Insurance Update/src/dr10/pipeline.py
result = pipeline.run_all(ctx)     # setup (skipped once done) -> daily -> weekly (Mondays)
```
These two lines are in **`notebooks/00_run_pipeline.py`**. That notebook is what the Databricks job **`dr10_main_pipeline`** (`resources/dr10_jobs.yml`) runs every 30 minutes (the job is created paused). Locally the same call is in **`scripts/run_pipeline.py`**. `from dr10 import pipeline` works because an earlier cell in the notebook put `<workspace folder>/PHC Insurance Update/src` on `sys.path`. So: schedule -> job -> notebook `00_run_pipeline` -> `pipeline.run_all` -> `setup`, `run_daily`, `run_weekly`.
