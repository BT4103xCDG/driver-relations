# How the OCR reading is validated, where it shows, and the statuses

A document goes through six gates between the driver's email and a route. Each gate has a status that is stored, so you can see **where** a document stopped and **why**. The OCR itself is not trusted on faith: its text must clear gates 2 to 5 before anything is routed as good.

```
 email attachment
   │ 1 INTAKE        is it a real, new, readable file?                          inbound_docs.status, is_encrypted
   ▼
   │ 2 READ (OCR)    text layer (pdf_text) or RapidOCR (scan / photo)           extractions.engine, ocr_conf, flags UNREADABLE / ENCRYPTED_DOC
   ▼                 the text is written to a markdown file                     extractions.markdown_uri
   │ 3 CLASSIFY      does the text look like an insurance document?             extractions.doc_type  COI / COVER_LETTER / OTHER
   ▼
   │ 4 LLM           the model fills the JSON fields from the markdown          extractions.flags EXTRACTION_FAILED, extractions.note
   ▼
   │ 5 GROUNDING     is each value literally in the OCR text?                   extractions.extraction_json -> grounded
   ▼
   │ 6 CHECKS        R1 (readable) and R5 (grounded) turn the above into        check_results.status / reason, routes.route
   ▼                 PASS / FAIL, then the route and the case status
```

## 1. Statuses, gate by gate

**1. Intake** (`dr10.inbound_docs.status`, set in `ingestion/mail_ingest.py`)

| Status | Meaning |
|---|---|
| `NEW` | a usable attachment, waiting to be read |
| `DUPLICATE` | same file (SHA-256) as an earlier one: recorded, never read twice (`duplicate_of` says which) |
| `IGNORED_NOISE` | a signature / logo image (small, or named like one): ignored |
| `MATCHED_NO_DOC` / `UNMATCHED` | a text-only email: nothing to read; matched to a case or waiting for an officer |
| `is_encrypted` = true | a PDF that needs a password: it will be flagged `ENCRYPTED_DOC` |

**2. Read** (`ocr_extraction/ocr.py` -> `dr10.extractions`)

| Column | Values | Meaning |
|---|---|---|
| `engine` | `pdf_text` | the PDF has a text layer: read directly, `ocr_conf` = 1.0 |
| | `rapidocr` | a scan or photo: OCR; `ocr_conf` = the mean confidence of the lines kept (lines under `ocr_min_confidence` = 0.5 are dropped) |
| | `pdf` / `none` | the file could not be opened / is an unsupported type |
| `flags` | `ENCRYPTED_DOC` | password-protected PDF |
| | `UNREADABLE` | fewer than `unreadable_min_chars` (40) characters, or the OCR raised an error |

**3. Classify** (`ocr_extraction/classify.py` -> `extractions.doc_type`): `COI` (certificate of insurance), `COVER_LETTER` (cover note), `OTHER`. It needs at least 3 of 8 insurance words (insurance, insured, policy, cover, certificate, vehicle, registration, premium) in the text with spaces and punctuation removed, so run-together OCR such as `MOTORCOVERNOTE` still counts. `OTHER` is never sent to the LLM (no tokens spent).

**4. LLM** (`ocr_extraction/llm_fields.py`): `flags` contains `EXTRACTION_FAILED` when no answer came back; `extractions.note` says why (for example "not logged in", a 429, over budget). The document is not rejected: an officer reads it, and the next daily run reads it again once the model answers.

**5. Grounding** (`extraction_json -> grounded`): for each field, `true` = the value is literally in the OCR text (a plate as letters and digits, a date in any common format), `false` = the LLM returned it but it is not in the text (a guess, or it repaired an OCR slip), `null`/absent = nothing extracted.

**6. Checks** (`dr10.check_results`): only two of the five checks judge the reading.

| Check | Status | Reason code | Severity | When |
|---|---|---|---|---|
| R1 | FAIL | `ENCRYPTED_DOC` | hard | encrypted PDF |
| R1 | FAIL | `UNREADABLE` | hard | fewer than 40 characters |
| R1 | FAIL | `NOT_INSURANCE` | hard | classified `OTHER` |
| R1 | FAIL | `EXTRACTION_FAILED` | soft | the LLM did not answer |
| R5 | FAIL | `UNVERIFIED_EXTRACTION` | soft | the plate or the expiry date is not literally in the OCR text |
| both | PASS / SKIPPED | | | PASS; SKIPPED when R1 failed (R2 to R5 are skipped) |

Hard -> `RESUBMISSION_REQUESTED` (the driver is emailed); soft -> `NEEDS_REVIEW`; none -> `AUTO_VERIFIED` (`dr10.routes.route`, and the case status).

**Note:** `ocr_conf` is recorded and shown but **no check uses it**. The quality gate is grounding (gate 5): a poor scan whose plate and expiry are still readable passes, a good-looking scan whose plate was misread does not.

## 2. Where it shows

| Where | What you see |
|---|---|
| The review app, **Case review** | under the case title: "Read by pdf_text / rapidocr (OCR confidence n%) · classified COI · flags · note"; each field "found in the document" / "NOT found literally in the document" / "not extracted"; the five checks with the reason; an expander **"What the OCR read"** with the markdown the LLM saw; the document image next to it |
| The review app, **Queue** | the `reasons` column (for example `UNVERIFIED_EXTRACTION`, `EXTRACTION_FAILED`, `UNREADABLE`) and the status filter |
| `<root>/markdown/<doc_key>.md` | the exact text OCR produced (and what the LLM was given) |
| `dr10.extractions` | `engine, ocr_conf, flags, note, doc_type, markdown_uri, extraction_json` and the extracted fields |
| `dr10.check_results`, `dr10.routes` | the per-check status and the route with the one-sentence summary |
| `scripts/ocr_check.py` / notebook `06_ocr_check` | for the nine test documents, one verdict each (below) |

Handy queries (Databricks SQL; locally read the same tables from `<root>/tables/dr10/*.parquet`):

```sql
-- how every document was read
SELECT doc_key, engine, ROUND(ocr_conf, 2) AS ocr_conf, doc_type, flags, note FROM workspace.dr10.extractions;
-- documents the OCR / LLM did not get through cleanly
SELECT e.doc_key, e.flags, c.rule_id, c.reason, c.detail
FROM workspace.dr10.extractions e JOIN workspace.dr10.check_results c USING (doc_key)
WHERE c.status = 'FAIL' AND c.rule_id IN ('R1', 'R5');
-- what the five checks said about one document
SELECT rule_id, name, status, severity, reason, detail FROM workspace.dr10.check_results WHERE doc_key = '<doc_key>' ORDER BY rule_id;
```

## 3. Checking the OCR against known answers (`eval/main.py`)

Because the nine test documents have known values, `scripts/ocr_check.py` can say not only that a reading failed but **which part failed**. Per document: `ok`, `stage`, `reason`, one sentence.

| stage | reason | Meaning |
|---|---|---|
| OK | OK | vehicle and expiry read correctly (an illegible photo that was flagged unreadable is also OK) |
| OCR | `ENCRYPTED` | password-protected PDF |
| OCR | `NO_TEXT` | OCR found too little text (or text where an illegible document was expected) |
| OCR | `OCR_ERROR` | the printed value is not in the OCR text, so the model could not have read it (or only recovered it by repair); the message names what OCR read instead, for example "vehicle_no: SFB2552D is not in the OCR text (the OCR read 'SF825520')" |
| CLASSIFY | `NOT_RECOGNISED` | text was read but does not look like insurance |
| LLM | `LLM_NO_ANSWER` | no answer; the message gives the endpoint's reason |
| LLM | `LLM_ERROR` | the value IS in the OCR text but the model returned something else |

## 4. Symptom -> what it means -> what to do

| You see | Status | What it means | What to do |
|---|---|---|---|
| "NOT found literally in the document" for the plate or expiry; `UNVERIFIED_EXTRACTION` | R5 FAIL (soft), `NEEDS_REVIEW` | the OCR misread (or the model repaired) the value | open the image and the markdown expander; correct the value when approving |
| `EXTRACTION_FAILED`, note "not logged in" / "no LLM provider configured" | R1 FAIL (soft), `NEEDS_REVIEW` | the model could not be reached | fix the login (`databricks auth login`) and run the daily command again: it reads these documents again |
| `UNREADABLE` | R1 FAIL (hard), `RESUBMISSION_REQUESTED` | almost no text: a blurry or tiny photo | the driver is emailed to send a clear copy |
| `ENCRYPTED_DOC` | R1 FAIL (hard) | password-protected PDF | the driver is emailed for an unlocked copy |
| `NOT_INSURANCE` | R1 FAIL (hard) | the text does not look like insurance | the driver is emailed to send the right document (an officer can also pick it from the Queue with the status filter) |
| `engine = rapidocr` and a low `ocr_conf` but all checks pass | none | a poor scan that still gave the right plate and date | nothing is flagged; look at the markdown if you doubt it |
