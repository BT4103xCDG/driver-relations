# DR-10 PHC insurance update: how it works, start to end

What the code does today. File names are relative to `Shared/PHC Insurance Update/src/dr10/` unless stated. FMS and the mailbox are simulated; the OCR and the LLM are real.

---

## 0. The idea in one paragraph

Every day the system asks FMS (a mock API) for the private-hire car (PHC) vehicles whose insurance is expiring, overdue or missing. Each row becomes a **case**; the system prepares email reminders for identifiable insurance expiring within 30, 14 or 7 days. Officers can enable automatic delivery in the Reminders tab; valid pending drafts are sent when enabled, while drafts with issues remain flagged for review. Drivers can reply with a certificate of insurance (COI) or a cover note. The document is read by **OCR into a markdown file**, an **LLM fills a JSON of fields** from that markdown, and **five checks** decide whether the insurance is valid and not expired. A hard failure sends the document back to the driver, a soft failure sends it to an officer, a clean pass waits for a (bulk) approval. **One LLM call** then writes the summary of what failed. Only an officer approval can write to FMS. There is **no SMS and no automated calling**: drivers who cannot be emailed, and cases that are overdue or near expiry without a document, go on the officer's **call list** (a reminder to phone).

---

## 1. The commands and the whole flow

There are three commands you run one after the other (the demo), and one pipeline that runs all of them (what the schedule runs). All live in `pipeline.py`; each command has a script in `scripts/` and a notebook in `notebooks/`.

| Command | Script / notebook | Function | What it does |
|---|---|---|---|
| **1 SETUP** (once) | `scripts/setup.py`, `01_setup` | `pipeline.setup` | Loads the mock FMS records (`mock_data/fms/*.csv`), emails the 9 test documents to the DR mailbox as **unread mail**, and **seeds the ongoing operation**: one case per vehicle on the FMS list (77), reminder drafts, and the call list. The app already shows all of it; the 9 documents are the pending part |
| **2 DAILY** | `scripts/run_daily.py`, `02_daily_ingestion` | `pipeline.run_daily` | Query FMS -> cases, reminders, call list -> check the pending cases -> dashboard tables |
| **3 WEEKLY** | `scripts/run_weekly.py`, `03_weekly_reminders` | `pipeline.run_weekly` | Chase unanswered rejections, officer call list, cover-note watch |
| **THE PIPELINE** (scheduled, not the demo) | `scripts/run_pipeline.py`, `00_run_pipeline`, job `dr10_main_pipeline` (every 30 min, created **paused**) | `pipeline.run_all` | setup (skipped once the database has records) -> daily -> weekly on Mondays |

```
 setup (once)        mock_data/fms/*.csv ──► mock FMS database ──► 77 cases + reminder drafts + call list (the app is already populated)
                     9 test documents ──► DR mailbox as unread driver emails (pending)

 daily               ┌─ 0 FINISH any officer approval that stopped part-way (actions.reconcile)
                     ├─ 1 QUERY THE FMS API   ctx.fms.get_expiring_insurance(run_date, 60 days)
                     │     JSON list [{DRV_NM, DRV_IC_N (masked), VEH_REGN, MOBILE1_N, EMAIL, INS_EFFECTIVE, INS_EXPIRY}, ...]
                     │     = vehicles expiring within 60 days, overdue, or with no insurance on record
                     ├─ 2 CASES + REMINDERS   clean -> one case per vehicle (ops.cases) -> reminders (30/14/7 days); automatic delivery follows the saved Reminders-tab setting
                     │                        no email / overdue / uninsured / 7 days left without a document -> CALL LIST
                     ├─ 3 CHECK THE PENDING CASES
                     │     a read new driver emails; match each to a case (token, sender, plate); auto-replies, floods, oversized
                     │       files, duplicates and early renewals are handled first (section 4)
                     │     b OCR (text layer or RapidOCR) -> markdown file -> classify (COI / cover letter / other) -> LLM fills the JSON
                     │     c the checks (R1-R11) -> hard failure: RESUBMISSION_REQUESTED (driver emailed) | soft: NEEDS_REVIEW | none: AUTO_VERIFIED
                     │       one LLM call: "<n> hard and <m> soft checks failed. <reason>"
                     ├─ DAY 0  expired vehicles with no cover note running -> due for de-association (an officer removes them)
                     └─ 4 REFRESH the dashboard tables

 weekly (Mondays)    unanswered rejections get the next email; rejected cases near expiry -> call list; cover notes about to lapse are chased

 officer app         queue -> case review (hard / soft counts, summary, the checks) -> approve -> FMS write (needs an approval id) -> CLOSED
```

Every step is idempotent (events carry idempotency keys), so a run every 30 minutes is safe: the FMS query only creates what is new, reminder drafts are created once per step, and the LLM is only called for documents not read yet.

**Folders** (each has a `main.py` with the main logic of its step; the other files support it):

| Folder | `main.py` | Supporting files |
|---|---|---|
| `ingestion/` | `run_fms_query`: FMS JSON list -> clean -> cases | `clean.py`, `cases.py`, `reminders.py`, `mail_ingest.py` |
| `ocr_extraction/` | `extract_pending`, `extract_document`: OCR -> markdown -> LLM | `ocr.py`, `markdown.py`, `classify.py`, `llm_fields.py`, `fields.py`, `patterns.py` |
| `validate_insurance/` | `route_pending`: check each extracted document, route it | `checks.py` (the 5 checks), `routing.py`, `summary.py`, `responses.py` |
| `actions/` | `approve`, `bulk_approve`, `request_resubmission`, `escalate`, `deassociate`, `reconcile`: the officer and the FMS write | `followup.py` (weekly) |
| `app/` | the Streamlit review app | `service.py`, `dashboard.py`, `reporting.py` |
| `eval/` | `check_documents`: why did OCR / the LLM fail on a test document | none (one file) |
| `simulate_connection/` | wires the fake FMS and fake mailbox into the adapter factory | `fms_db.py`, `mailbox.py` |
| `synthesise_mock_data/` | the setup loader: CSV -> mock FMS, test documents -> mailbox. **Generates nothing.** | `test_documents.py` |

`context.py` is the composition root (store, config, clock, `ctx.fms`, `ctx.mailbox`, `ctx.llm`, metrics); pipeline code only uses the adapter interfaces, never the simulations (`tests/test_architecture.py`).

---

## 2. Case identity and life cycle

**Case id:** `DR10-<PLATE>-<YYYYMMDD of the current FMS expiry>`, or `…-NEW` when FMS has no expiry (`tokens.py`). A new FMS expiry opens a new case and the old open one becomes `SUPERSEDED`. Every outbound subject starts with `[DR10-…]` so a reply links back to its case.

| Status | Meaning | Can move to |
|---|---|---|
| `NEW` | Case opened from the FMS list | REMINDED, ESCALATED, DOC_RECEIVED |
| `REMINDED` | At least one reminder emailed | REMINDED, ESCALATED, DOC_RECEIVED |
| `DOC_RECEIVED` | A document arrived, being processed | AUTO_VERIFIED, NEEDS_REVIEW, RESUBMISSION_REQUESTED, ESCALATED |
| `AUTO_VERIFIED` | Every check passed; waits for approval | FMS_UPDATED, INTERIM_COVER, NEEDS_REVIEW, RESUBMISSION_REQUESTED, ESCALATED |
| `NEEDS_REVIEW` | A soft check failed: an officer decides | FMS_UPDATED, INTERIM_COVER, RESUBMISSION_REQUESTED, ESCALATED |
| `RESUBMISSION_REQUESTED` | A hard check failed; driver emailed the reason | itself, ESCALATED, REMINDED |
| `INTERIM_COVER` | Cover note accepted; FMS extended; official COI still due | FMS_UPDATED, ESCALATED, itself |
| `ESCALATED` | On the officer **call list** | REMINDED, itself, CLOSED, RESUBMISSION_REQUESTED |
| `FMS_UPDATED` → `CLOSED` / `SUPERSEDED` | FMS written, driver acknowledged / replaced by a newer cycle | final |

**Audit trail** (`cdg_common/cases.py`): `ops.cases` (current state) and `ops.case_events` (append-only: who, what, when, from/to, reason, payload, idempotency key, approval id).

---

## 3. Daily step 1-2: FMS list → cases → reminder drafts (`ingestion/`)

1. **Query, not email.** `run_fms_query` calls `ctx.fms.get_expiring_insurance(run_date, 60)`; the mock FMS returns the JSON list above. Nothing is parsed from text and the list is not stored.
2. **Clean** (`clean.py`): plate upper-cased and checksum-tested (`cdg_common/vehicle.py`), duplicates dropped, `days_to_expiry`, **bucket (days to expiry)** from `Shared/Common/cdg_common/ref_data/bucket_boundaries.csv` (`EXPIRED`, `0-1`, `2-7`, `8-14`, `15-30`, `31-60`, `>60`), exception codes `NO_INSURANCE_ON_RECORD`, `OVERDUE`, `NO_EMAIL`, `DATA_ERROR`, `RENTAL_ENDED`.
3. **Cases** (`cases.py`): one case per vehicle per policy cycle; `dr10.gold_insurance_cases` is the flat view the app reads.
3b. **Day 0** (`deassociation.py`, at the end of the daily run, after the day's documents are routed): once a vehicle's insurance has expired it is **due** to be de-associated from its driver in FMS (`DEASSOCIATION_DUE`, queue column **FMS** = `due for removal`). Nothing is removed automatically: an officer removes vehicles in the Queue tab with **Bulk de-associate** (like bulk approve) or one case at a time with **De-associate from FMS** (`actions/main.deassociate`); each removal is an officer approval in the audit trail. A cover note the driver has sent (auto-verified, needs review or approved, not sent back) keeps the vehicle off the list until the cover note's end date has passed too (`DEASSOCIATION_HELD`, `kept: cover note`). A driver still logged into the Driver App blocks the removal: the case goes on the **call list** (`DEASSOCIATION_BLOCKED`, `logged in: call driver`), and after the call the officer presses **Driver has logged out**. The case and the driver stay known to DR-10 (FMS keeps the last driver), so reminders and calls continue; approving a valid renewal associates the vehicle again. FMS logs these changes in `assignment_log`, apart from `update_log`. In the mock data, `vehicles.csv` → `app_logged_in` marks the logged-in drivers.
4. **Reminders** (`reminders.py`, calendar `reminder_calendar.csv`), only for cases in `NEW`, `REMINDED`, `ESCALATED` with identifiable insurance expiring within 30, 14, or 7 days (only the most advanced due reminder is kept). Overdue and uninsured vehicles do not receive reminders; they remain on the officer call list. Automatic delivery is off by default and is saved in `ops.reminder_settings`. When enabled, daily runs send eligible D-30/D-14/D-7 reminders, and enabling it immediately sends eligible pending drafts. The Reminders tab also lets an officer review or send drafts manually. Drafts with missing driver email/name, vehicle registration, or required expiry date remain flagged and are never auto-sent. A reminder the mail server refuses is logged on its case (`REMINDER_SEND_FAILED`), stays pending and is tried again on the next run; it never stops the daily run or the other reminders. A case goes on the **call list** once (`CALL_TASK_CREATED`, status `ESCALATED`, next action `CALL`) when it has no email, is overdue or uninsured, or has no document 7 days or less before expiry.

---

## 4. Daily step 3a: reading the mailbox (`ingestion/mail_ingest.py`)

A message is matched to a case by (1) the `[DR10-…]` token, (2) the sender address equal to a driver email in FMS (exactly one open case), (3) a single plate in subject/body, and later (4) the plate **inside** the document. Otherwise it is `UNMATCHED` and an officer links it in the app. Images under 200×120 or named like a signature/logo are `IGNORED_NOISE`; identical files are `DUPLICATE`; others are stored under `insurance_docs/<date>/` and PDFs are tested for encryption. Text-only replies are stored and not extracted (an officer reads them). Table: `dr10.inbound_docs`.

What drivers actually send is handled before anything is read (thresholds in `config.yml`):

- **Automatic replies** (out-of-office, mail-server notices, `no-reply` senders) are recorded as `IGNORED_AUTO_REPLY` and never reach an officer.
- **Floods:** mail from one address beyond `max_emails_per_sender_per_day` (30) stays in the mailbox for the next run.
- **Large files:** an attachment over `max_attachment_mb` (20) is `TOO_LARGE`, not read, and the driver is asked for a smaller file.
- **Duplicates:** the same file twice for the same case is `DUPLICATE`; sent again after it was rejected, the driver is told why it still cannot be accepted (`already_rejected_email`). The same file for two vehicles (a fleet schedule) is read for each.
- **No attachment:** an email without a document for a case still waiting for one gets a short reply (`no_attachment_email`); an officer also reads it.
- **Early renewal:** a document for a vehicle with no case yet opens the case the FMS query would open later, if its FMS expiry is within `early_renewal_window_days` (90).

Each automatic reply is sent once (`AUTO_REPLY_SENT` with an idempotency key).

---

## 5. Daily step 3b: OCR → markdown → LLM → JSON (`ocr_extraction/main.py`)

1. **Read the file** (`ocr.py`): PDFs with a text layer use `pdfplumber`; scans and photos use **RapidOCR** (`rapidocr-onnxruntime`, pinned to 1.2.3 because 1.4.x reads the Income scan's plate differently; no Tesseract). Encrypted PDF → `ENCRYPTED_DOC`; fewer than 40 characters → `UNREADABLE`.
2. **Markdown** (`markdown.py`): `<root>/markdown/<doc_key>.md` (`## Page n`, `Label   Value` rows become `| a | b |`).
3. **Classify** (`classify.py`): a keyword check on the title block gives `COI`, `COVER_LETTER` or `OTHER`. **`OTHER` is never sent to the LLM.**
4. **LLM** (`llm_fields.py`): the first 3,500 characters of the markdown plus a fixed prompt; the model returns JSON `vehicle_no, policy_holder, insurer, policy_no, start, end, issue, end_candidates, doc_type`. The answer is normalised (ISO dates, plate repaired against its checksum) and every value is checked to be **literally in the document text** (`grounded`).
5. **No LLM answer**: `EXTRACTION_FAILED` (a soft failure, so an officer reads it; it is never rejected unread). The reason the endpoint gave is stored (`note`) and shown in the check's detail. The next daily run **reads those documents again as soon as an LLM is available** and re-routes them; while none is available nothing is retried.

Output: `dr10.extractions`. There is no second extractor, no merge and no score.

**The LLM client** (`Shared/Common/cdg_common/llm.py`): the Databricks Foundation Model endpoint (`databricks-meta-llama-3-3-70b-instruct`); never Claude. Locally it uses your Databricks CLI login, on a cluster the notebook context: no key in the project. Usage is held to the budget in `config.yml` (`llm.budget`: 30 requests and 20,000 tokens a minute, 2,000 requests and 1,000,000 tokens a day, counted in `<root>/llm_usage.json`; a call that would exceed it is not sent). A full pass over the 9 test documents is about 8 field calls plus the summaries, about 12K tokens. See `llm_guide.md`.

---

## 6. Daily step 3c: the checks and the route (`validate_insurance/`)

`checks.run_checks` runs these in order. Each gives **PASS**, **FAIL** (one-sentence reason) or **SKIPPED**.

| # | Check | Fails when | Reason code | Severity |
|---|---|---|---|---|
| R1 | Document can be read as an insurance certificate or cover note | PDF encrypted / OCR found almost no text / not an insurance document / the LLM did not answer | ENCRYPTED_DOC, UNREADABLE, NOT_INSURANCE (hard); EXTRACTION_FAILED (soft) | a failure skips R2-R11 |
| R2 | Vehicle number matches the case | none found / a different plate | MISSING_VEHICLE, VEHICLE_MISMATCH | hard |
| R3 | **Insurance is not expired** | no expiry / every printed expiry is in the past / fewer than 30 days of cover left (not for cover notes) | MISSING_EXPIRY, EXPIRED (hard); EXPIRING_SOON (soft) | |
| R4 | Extends the current FMS cover | ends on or before the expiry FMS holds | NOT_A_RENEWAL | hard |
| R5 | The AI's reading matches the OCR text | the AI and the OCR disagree: the plate or expiry the AI returned is not in the OCR text (it guessed or repaired a misread) | UNVERIFIED_EXTRACTION | soft |

**Route** (`routing.decide`): any hard failure → `RESUBMISSION_REQUESTED` (the driver is emailed the hard reasons); else any soft failure → `NEEDS_REVIEW`; else `AUTO_VERIFIED`. It depends on the failures only, never on a score. A cover note passes the checks and carries an **interim proposal** `min(max(current_expiry, run_date) + 1 month, issue + 30 days)`; cover notes are never bulk-approved.

**Summary** (`summary.py`): when something failed, **one LLM call** receives the failed checks and returns 2-3 sentences. The stored text is `"<n> hard and <m> soft checks failed. <reason>"` (counts computed by the code). It is shown in the app and never changes the route; if no LLM answers, the failures are listed instead. A clean document costs no tokens.

Tables: `dr10.check_results` (one row per document per check: `rule_id, name, status, severity, reason, detail`) and `dr10.routes` (route, reasons, `hard_failed`, `soft_failed`, summary).

**Further checks R6-R11** run after R1-R5 (listed in `config.yml` → `checks.extra`; remove one to switch it off). They cover what plan rule I3 asks to verify beyond the vehicle and the dates. Each one is **soft**: a failure sends the document to an officer, never back to the driver:

| # | Check | Fails when | Reason code |
|---|---|---|---|
| R6 | The document gives a single expiry date | a second, conflicting expiry printed on the document (an edited date) | CONFLICTING_EXPIRY |
| R7 | The new cover starts without a gap | a new policy that starts days after the old cover ends | COVERAGE_GAP |
| R8 | The policy number is not used by another vehicle | the same policy number already on file for a different vehicle | POLICY_REUSED |
| R9 | No instructions hidden in the document text | text written to steer the LLM ("ignore previous instructions" …), flagged `SUSPICIOUS_TEXT` at extraction | SUSPICIOUS_TEXT |
| R10 | The document covers private-hire use | no private-hire wording (private hire, PHV / PHC, hire or reward, hirer's business) in the document text | PH_USE_NOT_SHOWN |
| R11 | The policyholder matches FMS | the holder on the document matches neither the holder FMS has on file nor the driver (fuzzy, so OCR slips still match) | HOLDER_MISMATCH |

With R6-R11 on, the 9 test documents route 0 auto-verified / 4 needs review / 5 sent back: documents 004 (two expiry dates), 006 (a 2-day gap), the Etiqa cover note (period end and 30-day validity, no private-hire wording) and the Income scan (plate misread) go to an officer, which is what the CDG test pack expects of them. With R1-R5 only it was 3 / 1 / 5, and 004, 006 and Etiqa were auto-verified.

**Not checked:** the approved insurer (CDG's list is still to come), the policy-number format, the period length, OCR scan quality. Add a check to `checks.py` (and its reason to `reason_catalog`) if CDG needs one.

---

## 7. Officer, FMS update, follow-up (`actions/`, `app/`)

- **Approve** (`actions/main.approve`): only `AUTO_VERIFIED` / `NEEDS_REVIEW`. The officer may edit start, end, insurer, policy number, holder (kept in `dr10.officer_corrections`). An `APPROVED` event with an id is written and flushed; `ctx.fms.update_insurance` **refuses the write unless that id exists in the audit trail**; the document is attached; officer time is logged. A cover note → `INTERIM_COVER`; a COI → `FMS_UPDATED`, acknowledgement emailed, `CLOSED`. It runs in three saved steps (`attrs.pending_approval`): the approval; then FMS and the matching case status; then the driver's email and closing. If it stops part-way, approving again or the daily run's first step (`reconcile`) finishes the same approval, so nothing is approved, written to FMS or emailed twice. If two officers change the same case at once, the second save is refused (`ConcurrentCaseUpdate`) and the officer is asked to reload, instead of one change silently overwriting the other.
- **Bulk approve**: `AUTO_VERIFIED` only, not cover notes. **Request resubmission**: needs a hard reason. **Escalate**: puts the case on the call list.
- **Weekly** (`actions/followup.py`): unanswered rejections get the next email every 7 days; a rejected case with 7 days or less to expiry goes on the call list; a cover note with 4-10 days left is chased, with 3 or fewer escalated. The weekly command also reports `compliance_gaps` (vehicles already lapsed that no open case is handling): it must be 0.
- **App** (`app/main.py`): *Today's work* with three lists, each case on exactly one (`app/case_status.py`): **In progress** (insurance still running), **Expired** (lapsed, no renewal approved: remove the vehicle from FMS, by hand) and **Closed** (Renewed, or Removed from FMS). Every row shows Status, Insurance and one Next action; a document waiting for an officer comes first. Click a row to open the case in a window: document image, status and next action, hard / soft / passed counts, the summary, each field marked as matching the OCR text or not (check the image), the checks, actions (approve, ask the driver to resend with an editable email, record a call, remove from FMS, add to the call list, mark done for today, remarks), the OCR text and the AI's answer side by side, and the history newest first. A tick shows the cases an officer acted on today. *Case review* is the same list over every case, with search; *Reminders* (automatic-delivery toggle, pending drafts by type, message edits to fix identification issues, per-message send when all inputs are valid, **Send all** which skips drafts with issues, and a sent-reminder log filtered to the last 7, 14 or 30 days), *Unmatched mail* (link to a case, open a case for a vehicle that has none, file an email with no attachment as a note, or dismiss with a reason), and *Dashboard* (four cards: open cases, ready for an officer, needs attention, at risk; open cases by status and by days to expiry; follow-up activity, including reminders sent and reminders waiting; performance: auto-verified share, days to FMS update, 5-day SLA; the open-case backlog per day; and, in expanders, the table **grouped** by status, bucket or both and **sorted** by bucket or by number of cases, every SQL tile, and a CSV download).

---

## 8. The mock systems, and what "synthesise-mock-data" does

- **Mock FMS**: SQLite `<root>/sim/fms_ins.sqlite` (drivers, vehicles, insurance_policies, attachments, update_log), which is also the expiry-report API. It is filled by the setup command from `mock_data/fms/*.csv` (311 vehicles, 300 policies; 300 generic, 8 test-document vehicles, and 3 reminder-review examples). Edit the CSVs to change the world, then `setup --reset`.
- **Mock mailbox**: real `.eml` files in `<root>/sim/mailbox/eml/` plus a SQLite index. Incoming = the driver emails the setup command places; outgoing = what the pipeline "sends" (nothing leaves the machine).
- **`synthesise_mock_data/`** used to contain the generators (fleet, documents, emails). Those are deleted: the records now live in the CSVs and the documents are the 9 CDG test-pack files in `Data/Mock PHC Insurance Test Pack/`. The folder now only loads them.

---

## 9. Tables and files (local parquet in `<root>/tables/`; Delta tables in the catalog named in `config.yml` on Databricks)

`ops.cases`, `ops.case_events` (audit), `ops.run_metrics`, `dr10.gold_insurance_cases`, `dr10.inbound_docs`, `dr10.extractions`, `dr10.check_results`, `dr10.routes`, `dr10.officer_corrections`, `dr10.fms_insurance_policies`, `dr10.daily_snapshot`. Nothing else is recorded.

**Where things live on Databricks** (`config.yml`, `databricks:`): the Delta tables above are in `<catalog>.dr10` and `<catalog>.ops` (catalog `workspace` by default; `$CDG_CATALOG` overrides); the driver documents and the OCR markdown are on the Unity Catalog volume `<catalog>.dr10.files` (so the paths stored in the tables outlive the compute); the mock FMS and mailbox are SQLite and `.eml` files on the compute's local disk (`/tmp/cdg_dr10`), rebuilt from the mock data by the setup step on every new compute, because SQLite fails on a volume with "disk I/O error". See `../how-to-run/databricks.md`.

---

## 10. Configuration: one file, `Shared/PHC Insurance Update/config.yml`

Everything that is not code is in `config.yml`; nothing is hard-coded in the modules. An environment variable wins for per-machine choices (`CDG_DATABRICKS_MODEL`, `CDG_DATA_ROOT`, `CDG_OFFICER`), and a table `ref.thresholds` in the store overrides any threshold without a code change.

| Section | Holds | Read by |
|---|---|---|
| `app` | page title, layout, default officer, statuses hidden in the queue by default, dashboard default group / sort | `app/main.py` |
| `sim` | the Driver Relations mailbox address, the simulation folder, the mock FMS database file, the mailbox folder, the time stamped on the test-document emails | `simulate_connection/`, `context.py`, `synthesise_mock_data/main.py`, the email senders |
| `paths` | the test-pack folder and the mock-data folder (relative to the file) | `paths.py` |
| `llm` | the Databricks endpoint, our usage budget, answer sizes for the two calls | `cdg_common/llm.py`, `ocr_extraction`, `validate_insurance/summary.py` |
| `thresholds` | `min_remaining_days` 30, `cover_note_days` 30, `interim_extension_months` 1, `report_window_days` 60, `resubmission_followup_days` 7, `call_task_days` 7, `ocr_min_confidence` 0.5, `unreadable_min_chars` 40, `llm_max_chars` 3500, `chase_no_insurance` 1, `review_seconds_per_case` 45, `bulk_approve_seconds_per_case` 4, `early_renewal_window_days` 90, `max_attachment_mb` 20, `max_emails_per_sender_per_day` 30 (each has a comment) | checks, reminders, follow-up, extraction |
| `reminder_calendar` | reminders at 30 / 14 / 7 days and the 7-day call task | `ingestion/reminders.py`, `app/main.py` |
| `checks` | `extra`: the checks R6-R11 that run after R1-R5 (all six by default) | `validate_insurance/checks.py` |
| `reason_catalog`, `templates` | driver wording of each reason and the hard reasons an officer may pick; the eleven email templates (no SMS). `overdue_email` and `no_insurance_email` are not sent any more: overdue and uninsured vehicles are call-list only | `validate_insurance/responses.py`, `actions/main.py`, `app/main.py` |

Shared across workflows and still in `Shared/Common/cdg_common/ref_data/`: `bucket_boundaries.csv` (the "bucket (days to expiry)" labels) and `sg_public_holidays.csv`.

---

## 11. Checking why a document failed (`eval/main.py`, `scripts/ocr_check.py`, notebook 06)

One file, five steps per test document: OCR gives text → it looks like insurance → the LLM answers → the vehicle read is the one printed → the expiry read is the one printed. A failure is reported as the stage (`OCR`, `CLASSIFY`, `LLM`), a reason (`ENCRYPTED`, `NO_TEXT`, `NOT_RECOGNISED`, `LLM_NO_ANSWER`, `OCR_ERROR` = the printed value is not in the OCR text, `LLM_ERROR` = it is in the OCR text but the model returned something else) and one sentence. Example: the Income scan prints the plate `SFB2552D` but OCR reads `SF825520`, so the verdict is `OCR_ERROR` even though the model repaired it. Capped at 20 documents.

---

## 12. Limits

- The data is synthetic plus 9 test-pack documents; real documents will be messier.
- One LLM reads every document; a confident wrong answer is only caught by the checks. R6-R11 send doubtful documents (two expiry dates, a gap, a reused policy number, no private-hire wording, another holder) to an officer; the insurer and the policy-number format are not checked.
- One model endpoint and no fallback: if Databricks is down or over budget, documents wait for an officer and are read again on the next run. The endpoint may be billed on a paid workspace.
- Tested on Databricks serverless (Delta store, live LLM, the review app on Databricks Apps); not tested on a classic cluster, or with a real FMS or mailbox.
- DR-13 still uses SMS (see `docs/PROJECT_SUMMARY.md` at the repo root).
