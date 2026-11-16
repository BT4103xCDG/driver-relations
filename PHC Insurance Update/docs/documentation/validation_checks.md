# The five validation checks: what each one reads and does

The checks decide whether a document proves valid, unexpired insurance for the right vehicle. They are in `src/dr10/validate_insurance/checks.py`, they run in this order, and they only read **one JSON** (the extraction) plus **three facts about the case**. You can try them yourself, without a database or an LLM, with `scripts/check_json.py` (below).

## 1. The input: the extraction JSON

This is the `extraction_json` column of `dr10.extractions` (one row per document). Example, a clean certificate (`examples/01_valid_certificate.json`):

```json
{
  "doc_type": "COI",                                  // COI | COVER_LETTER | OTHER   (keyword check on the OCR text, then the LLM)
  "fields": {                                         // what the LLM read from the OCR markdown; null = not found
    "vehicle_no": "SMH3292H", "policy_holder": "LIM KIM CHEW", "insurer": "ETIQA", "policy_no": "EM-26-123456",
    "start": "2026-11-01", "end": "2027-10-31", "issue": "2026-10-20"
  },
  "end_candidates": ["2027-10-31"],                   // every date the LLM saw labelled as an expiry
  "grounded": {"vehicle_no": true, "end": true, ...}, // is that value literally in the OCR text? (computed by the code, not the LLM)
  "ocr_conf": 1.0, "engine": "pdf_text",              // how it was read: pdf_text (text layer) | rapidocr (scan / photo)
  "markdown_uri": ".../markdown/<doc>.md",            // the OCR text the LLM was shown
  "flags": [],                                        // ENCRYPTED_DOC | UNREADABLE | EXTRACTION_FAILED
  "note": null                                        // why EXTRACTION_FAILED (what the LLM endpoint said)
}
```

The three facts about the case: the **vehicle** of the case, the **expiry FMS currently holds** for it (`INS_EXPIRY`, may be empty), and the **run date**.

## 2. The checks

| # | Check | Reads from the JSON | Compared with | Fails when | Reason code | Severity |
|---|---|---|---|---|---|---|
| R1 | Document can be read as an insurance certificate or cover note | `flags`, `doc_type` | | the PDF is encrypted | `ENCRYPTED_DOC` | hard |
| | | | | OCR found fewer than 40 characters | `UNREADABLE` | hard |
| | | | | `doc_type` is `OTHER` (not insurance) | `NOT_INSURANCE` | hard |
| | | | | the LLM did not answer (`EXTRACTION_FAILED`) | `EXTRACTION_FAILED` | soft |
| R2 | Vehicle number matches the case | `fields.vehicle_no` | the case's vehicle | no plate found | `MISSING_VEHICLE` | hard |
| | | | | a different plate | `VEHICLE_MISMATCH` | hard |
| R3 | Insurance is not expired | `fields.end`, `end_candidates`, `doc_type` | run date; `min_remaining_days` (30) | no expiry date | `MISSING_EXPIRY` | hard |
| | | | | the **latest** printed expiry is before the run date | `EXPIRED` | hard |
| | | | | fewer than 30 days of cover left (not for cover notes) | `EXPIRING_SOON` | soft |
| R4 | Extends the current FMS cover | `fields.end` | the expiry FMS holds | `end` is on or before it (an absurd year such as 2099 is treated as an OCR slip, not a failure) | `NOT_A_RENEWAL` | hard |
| R5 | The AI's reading matches the OCR text | `grounded.vehicle_no`, `grounded.end` | the OCR text | the plate or the expiry is not literally in the OCR text | `UNVERIFIED_EXTRACTION` | soft |

Each check gives **PASS**, **FAIL** (with a one-sentence reason that names the values) or **SKIPPED**. If R1 fails, R2 to R5 are skipped (nothing to judge). If there is no expiry date, R4 is skipped. If FMS holds no expiry for the vehicle, R4 passes (nothing to extend).

**Route** (`routing.decide`): any hard failure -> `RESUBMISSION_REQUESTED` (the driver is emailed the hard reasons); else any soft failure -> `NEEDS_REVIEW`; else `AUTO_VERIFIED`. No score is involved. A cover note that passes carries an **interim proposal** `min(max(FMS expiry, run date) + 1 month, issue date + 30 days)` and is approved one at a time, never in bulk.

After the checks, **one LLM call** summarises the failures; the first sentence ("2 hard and 1 soft checks failed.") is computed by the code.

## 3. Try it: `scripts/check_json.py`

```bash
.venv/bin/python "Shared/PHC Insurance Update/scripts/check_json.py" \
    "Shared/PHC Insurance Update/docs/documentation/examples/02_expired.json" \
    --vehicle SMH3292H --fms-expiry 2026-10-31 --date 2026-10-25
```
It prints the five checks (with what each one reads), the route, the summary (without the LLM) and the proposal. Real documents: take `extraction_json` from `dr10.extractions` (`SELECT extraction_json FROM workspace.dr10.extractions WHERE doc_key = '...'`), save it to a file, and use the vehicle and FMS expiry of that document's case.

## 4. The example files and what they give (run date 2026-10-25, vehicle SMH3292H, FMS expiry 2026-10-31)

| File in `examples/` | What is special | R1 | R2 | R3 | R4 | R5 | Route | Reasons |
|---|---|---|---|---|---|---|---|---|
| `01_valid_certificate.json` | a good certificate to 2027-10-31 | PASS | PASS | PASS | PASS | PASS | AUTO_VERIFIED | none |
| `02_expired.json` | expired 2026-02-01 | PASS | PASS | **FAIL** | **FAIL** | PASS | RESUBMISSION_REQUESTED | EXPIRED, NOT_A_RENEWAL |
| `03_wrong_vehicle.json` | plate SMH3293K | PASS | **FAIL** | PASS | PASS | PASS | RESUBMISSION_REQUESTED | VEHICLE_MISMATCH |
| `04_plate_not_in_the_text.json` | the plate is not literally in the OCR text (`grounded.vehicle_no` false) | PASS | PASS | PASS | PASS | **FAIL** | NEEDS_REVIEW | UNVERIFIED_EXTRACTION |
| `05_cover_note.json` | a cover note | PASS | PASS | PASS | PASS | PASS | AUTO_VERIFIED | none; proposal is interim to 2026-11-19 |
| `06_expiring_soon.json` | expires 2026-11-10 (16 days) | PASS | PASS | **FAIL** (soft) | PASS | PASS | NEEDS_REVIEW | EXPIRING_SOON |
| `07_llm_did_not_answer.json` | `flags: [EXTRACTION_FAILED]`, empty fields | **FAIL** (soft) | skipped | skipped | skipped | skipped | NEEDS_REVIEW | EXTRACTION_FAILED |
| `08_not_an_insurance_document.json` | `doc_type: OTHER` | **FAIL** | skipped | skipped | skipped | skipped | RESUBMISSION_REQUESTED | NOT_INSURANCE |
| `09_unreadable.json` | `flags: [UNREADABLE]` | **FAIL** | skipped | skipped | skipped | skipped | RESUBMISSION_REQUESTED | UNREADABLE |

Edit any value in a copy of a file and run the script again to see which check reacts; for example change `fields.end` in `01` to `2026-10-31` and R4 fails with `NOT_A_RENEWAL`.

## 5. Where the results are stored and shown

- `dr10.check_results`: one row per document per check, in order: `rule_id, name, status, severity, reason, detail` (`status` is PASS / FAIL / SKIPPED).
- `dr10.routes`: one row per document: `route, primary_reason, reasons, hard_failed, soft_failed, summary`.
- The review app, case window (click a case on Today's work): the hard / soft / passed counts, the summary, and the five checks with a tick, a cross or a dash and the reason.
- The values in `config.yml` that change the checks: `thresholds.min_remaining_days`, `cover_note_days`, `interim_extension_months`.

## 6. What the checks deliberately do not check

Policy-holder name against the driver, approved insurer, policy-number format, period length, private-hire wording, a gap between the old and the new cover, conflicting dates, scan quality. A valid policy in someone else's name, or with a gap in cover, passes. To add one back, write a function in `checks.py`, add it to `CHECKS` and `READS`, and add its reason to `reason_catalog` in `config.yml`.
