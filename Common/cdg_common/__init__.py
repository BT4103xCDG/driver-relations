"""Shared platform code for the CDG Driver Relations automation (DR-10 insurance, DR-13 licence).

Modules
-------
env        runtime detection (Databricks vs local) and data-root resolution
storage    TableStore abstraction: parquet locally, Delta (Unity Catalog) on Databricks
config     ref.* configuration tables (reminder calendar, thresholds, templates, ...)
nric / vehicle / dates / pii / logging_utils   small, heavily tested utilities
buckets    days-to-expiry classification (AR1)
cases      generic case model + append-only audit trail
metrics    per-step timing logger (AR3)
adapters   interfaces to external systems (FMS, mailbox, SMS) + factory
"""

__version__ = "0.1.0"
