# Shared platform (`cdg_common`)

Code shared by DR-10 (insurance) and DR-13 (licence). Import path: add `Shared/Common` to `sys.path`.

| Module | Purpose |
|---|---|
| `storage` | `TableStore`: parquet locally, Delta (Unity Catalog) on Databricks. Same pipeline code in both |
| `config` + `ref_data/` | `ref.*` tables: thresholds, reminder calendar, approved insurers, holidays, templates. Edit a row, behaviour changes |
| `cases` | Case model with an append-only audit trail (`ops.cases`, `ops.case_events`); idempotent; approvals gate FMS writes |
| `metrics` | Per-step timing (`ops.run_metrics`), the AR3 baseline source |
| `buckets` | Days-to-expiry classification (AR1) |
| `nric`, `vehicle`, `dates`, `pii`, `logging_utils` | Validated utilities (NRIC and plate checksums, OCR plate repair, SG working days, PII hashing/redaction) |
| `adapters` | Interfaces for FMS / mailbox / SMS and a factory. Real connectors replace the simulations here |

## Run the tests
```
python3 -m venv .venv && .venv/bin/pip install -r Shared/Common/requirements-dev.txt
.venv/bin/python -m pytest          # from the repository root; pytest.ini sets the import paths
```
On Databricks run the notebook `notebooks/99_run_tests`.

## Conventions
* Dates in tables are ISO strings (`YYYY-MM-DD`), timestamps `YYYY-MM-DDTHH:MM:SS`.
* Only `nric_hash` or masked NRICs go into silver/gold tables; logs are redacted automatically.
* Pipeline modules depend on `adapters` interfaces, never on a simulated class (enforced by `test_architecture.py`).
