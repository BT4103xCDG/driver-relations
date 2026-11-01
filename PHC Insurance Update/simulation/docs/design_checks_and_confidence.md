# Design note: restored checks and a confidence threshold (for agreement before building)

Status: **proposal**. These changes touch the pipeline (`src/dr10/validate_insurance`, `src/dr10/ocr_extraction`), so they are built only after
the shared Git repo exists and the pipeline's author agrees. Nothing here is implemented yet.

## 1. Three checks come back, as soft checks

A soft failure sends the document to an officer (`NEEDS_REVIEW`). It never rejects a driver on its own.

| New | From the plan | Fails when | Reason code (new, soft) |
|---|---|---|---|
| R6 | V2 | The policy holder does not fuzzy-match the driver's name (≥ 0.9) or the onboarding holder; company holders are allowed | `HOLDER_MISMATCH` |
| R7 | V3 | The new cover does not start by the day after the current FMS expiry (a gap in cover) | `COVERAGE_GAP` |
| R8 | V5 | The insurer is not on the approved list, or the document shows no private-hire use | `INSURER_NOT_APPROVED`, `NO_PH_COVER` |

- The approved-insurer list is a config table, filled with assumed values until CDG provides one. `NO_PH_COVER` already exists in the reason catalogue as a hard reason; here it would be soft.
- V6 (policy-number format per insurer) is left out: there are no real formats without CDG samples.
- Changes: `checks.py` (three functions), `reason_catalog` in `config.yml`, tests. Routing is unchanged.

## 2. Confidence score and threshold τ (INS-7)

**Two independent readers:**
1. **Reader A (existing):** OCR (pdfplumber / RapidOCR) → markdown → text LLM fills the fields. It already records the OCR confidence.
2. **Reader B (new):** a vision model reads the document image directly and fills the same fields. Model: **`databricks-gemma-3-12b`** (the lightest vision model on the workspace).

**Per critical field** (vehicle number, expiry, policy holder):
- `conf_A`: Reader A's OCR confidence on the tokens behind the value, and whether the value is literally in the text (grounded)
- `conf_B`: Reader B's value, format-checked
- `agree`: whether A and B give the same value after normalising
- `field_conf` = a weighted mix of these, plus format validity (plate checksum, valid date)

**Document confidence** = the minimum over the critical fields. **Route:** all checks pass and confidence ≥ τ → `AUTO_VERIFIED`; below τ → `NEEDS_REVIEW` (new soft reason `LOW_CONFIDENCE`).

**Display (agreed):** the case review shows **Reader A's score, Reader B's score, then the final confidence**, field by field.

**Calibration:** sweep τ on generated documents (the rough photos especially), validate on the nine CDG test documents, and log the τ / coverage curve to MLflow. Pick τ for zero false accepts on the generated set, store it in `ref.thresholds`, and re-calibrate when CDG samples arrive.

## 3. Protecting the workspace's quota

Free Edition runs under a fair-usage quota; going over shuts down the workspace's compute for the rest of the day. Rules:
1. Reader B runs only on real documents (the test pack, later CDG samples). Simulated runs keep the stand-in reader.
2. Every Reader B result is stored by document hash and never requested twice.
3. A hard daily cap for Reader B in the existing `llm.budget` section of `config.yml`.
4. No live Reader B calls on demo day: show stored readings.

## 4. Open questions for the pipeline's author
- Where do the per-reader scores live: new columns on `dr10.extractions`, or a new table?
- Does Reader B go through `cdg_common/llm.py`? It needs an image-message variant of `complete_json`.
- Is the onboarding holder available in the mock FMS, for R6?
