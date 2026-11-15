# DR-10 · PHC (Private Hire Car / Virtual Fleet) Insurance Update: Scrum Plan

**Project:** BT4103 Team 5 × ComfortDelGro (Zig) · Driver Relations Department
**Platform:** Databricks (Unity Catalog, Workflows, OCR/LLM extraction, MLflow, Databricks App, AI/BI dashboard)
**Companion plan:** [DR13_Vocational_Licence_Plan.md](../../../Vocational%20License%20(Taxi)%20Update/Plan/DR13_Vocational_Licence_Plan.md). INS-2 and DL-2 cover the same shared platform setup; build it once.

---

## 1. Context

Two Driver Relations officers spend 8 h/day each on 300–500 PHC insurance cases a day. The current process:
1. FMS emails a **"PHC Rental INS Expire alert report"** listing vehicles whose insurance is expiring.
2. Officers email drivers asking for the renewed certificate of insurance (COI).
3. They check each document by eye: policy holder, insurer, policy no., vehicle reg, insurance period. They also cross-check it against FMS and the driver's onboarding file.
4. They chase drivers for missing, expired, blurry or encrypted documents.
5. They accept a cover letter as interim proof (valid for 30 days).
6. They update the start and end dates in FMS (searched by vehicle reg), attach the COI and send an acknowledgement.
7. They track everything in a spreadsheet.

The mailbox has no fixed checking time, and about 1% of documents need follow-up.

**MVP goal:**
1. Find expiring cases automatically from the FMS report.
2. Send reminders.
3. Capture driver emails and attachments on a fixed schedule.
4. Extract the fields with OCR/LLM and a **confidence score**.
5. Validate against FMS and onboarding.
6. Route each document: auto-verify, review or resubmission.
7. Write to FMS only after officer approval.
8. Give officers one queue and a dashboard.
9. Measure the gain against the manual baseline (AR3).

### Ground assumptions
| # | Assumption |
|---|---|
| A1 | **No real system access.** FMS, the DR mailbox and Moobicast are **simulated** behind adapter interfaces. A real connector can replace a simulated one later. |
| A2 | **FMS = a fake SQL database** (`cdg_sim.fms_ins`). Its schema is **specific to DR-10** (§4.2) and separate from the DR-13 vocational-licence FMS schema. |
| A3 | The FMS expiry report arrives **as an email** (from `report@ctpl.com.sg`) with a fixed-width text table. `VF Report Data.xlsx` is the same report in tabular form. Both formats are ingested. |
| A3b | **Report layout (changed 23-24 Oct 2026):** the *PHC Insurance* sheet has 7 columns (`DRV_NM, DRV_IC_N, VEH_REGN, MOBILE1_N, EMAIL, INS_EFFECTIVE, INS_EXPIRY`). `BIZ_PA` and `RENTAL_END` from the original report are gone; the parser accepts both layouts. |
| A4 | **`DRV_IC_N` is masked** (`S823XXXXX`), so the case key is **`VEH_REGN`**. Driver identity is matched on name plus vehicle, not on NRIC. |
| A5 | **Insurance documents:** samples have been requested from CDG (INS-1). Until they arrive, or if they never do, we build representative COIs and cover letters from sample screenshots and generate a larger synthetic, labelled corpus from those (agreed at the 23 Oct 2026 supervisor consultation). |
| A6 | Mailbox: a simulated inbox (table plus `.eml` files), or optionally a throwaway fake DR account read over IMAP. The **two-way exchange** of reminders, driver replies, resubmission requests and acknowledgements between the department and drivers is simulated end to end. |
| A7 | **Data availability:** the data available so far is limited, so the team proceeds on reasonable, documented assumptions (§9) so the project is not delayed further. The academic supervisor is following up with CDG directly on the outstanding data. |
| A8 | Insurance details are extracted from **both the email body and the attachments** (PDFs and images). If a stage cannot be made realistic, its input or output is simulated and labelled as simulated. |
| A9 | The **internal data store** that the bot updates is the fake FMS database (`cdg_sim.fms_ins`), together with the case and audit tables in `cdg_dr`. |

### 1.1 Data status and requests to CDG
| Item | Status | Fallback if not received |
|---|---|---|
| FMS PHC insurance expiry report | ✅ Screenshot plus `VF Report Data.xlsx` (50 rows) | n/a: synthetic report scaled from the sample |
| Sample external insurance documents (COIs, cover letters) | ⏳ Requested from the CDG Data Team (INS-1) | Generate from sample screenshots / public layouts (INS-4) |
| Sample driver emails (submissions, replies) | ⏳ Requested (INS-1) | Synthetic emails (INS-4) |
| Onboarding insurance records, approved insurer list, which vehicles on the report are in scope | ⏳ Requested (INS-1) | Synthetic onboarding records; configurable insurer list and scope |

### 1.2 Interim-presentation milestone
Due the week after the 23 Oct 2026 supervisor consultation. It needs:
- this concrete plan: deliverables, scope, assumptions and implementation approach;
- the data-requirements request sent to CDG (INS-1);
- a feasible end-to-end workflow, shown with representative (synthetic) data, plus its expected business value;
- a clear list of **assumptions, limitations and simulated components** (§9).

---

## 2. Scrum conventions

- **Ticket fields:**
  - ID (`INS-n`, numbered straight through all phases), title, phase, story points (SP, relative effort), owner role, dependencies;
  - description;
  - tasks;
  - acceptance criteria.
- **Owner roles:**
  - **PL**: platform / simulation;
  - **INa / INb**: DR-10 developers;
  - **UX**: app, dashboard, evaluation and docs.
- **Definition of Done (every ticket):**
  - Code is in the repo, with notebooks as thin wrappers.
  - pytest tests are added and passing.
  - The job or table is declared in `databricks.yml`.
- **Ordering rule:** a ticket starts only when all its dependencies are Done. Phases run in order. Tickets inside a phase can run in parallel unless they depend on each other.

---

## 3. Implementation phases (order of build)

| Phase | Goal | Tickets | Exit criterion |
|---|---|---|---|
| **Phase 1: Data requests, foundation and simulated world** | Data request sent to CDG; platform and fake FMS, report, mailbox and documents ready | INS-1 (runs alongside) · INS-2 → INS-3 → INS-4 | Data request submitted; the fake report email and synthetic driver emails with COIs land in the sim inbox |
| **Phase 2: Core pipeline** | Report → cases → reminders → document capture → extraction → validation and routing | INS-5 → INS-6 → INS-7 → INS-8 | Every inbound document is extracted, scored and routed |
| **Phase 3: Officer workflow, testing and handover** | Approval and FMS update, UI, evaluation, handover | INS-9 → INS-10 → INS-11 | Acceptance targets met; demo ready |

### Dependency graph
```
INS-1 (data request; any samples received refine INS-3 / INS-4)
INS-2 → INS-3 → INS-4
INS-3 → INS-5 → INS-6 (also needs INS-4) → INS-7 → INS-8
INS-8 → INS-9 ⇄ INS-10 (app approval drives the FMS write) → INS-11
```

---

## 4. Reference

### 4.1 Business rules (tickets cite these IDs)
| # | Rule |
|---|---|
| I1 | The report is PHC-only by definition. The current report has **no `BIZ_PA` column** (dropped in the *PHC Insurance* sheet); an optional `BIZ_PA` scope filter in config applies if the column returns. |
| I2 | Reminders at D-30, D-14 and D-7 before `INS_EXPIRY` (config). |
| I3 | Verify **policy holder, insurer, cert/policy no., vehicle reg, insurance period (start/end)**, and private-hire use. |
| I4 | Cross-check against FMS (vehicle, current expiry) and the **onboarding file** (holder). |
| I5 | The document is assumed genuine once the driver acknowledges it; doubtful cases are verified with the driver. |
| I6 | Images or PDFs accepted; OCR used. Auto-accept only above the **confidence threshold τ**. |
| I7 | **Cover letter**: valid for 30 days. Extend FMS validity by **1 month**; send a further reminder for the official COI. |
| I8 | Unsatisfactory document → templated email asking for the right document; cases reviewed weekly. |
| I9 | On success: update insurance start/end in FMS (searched by vehicle reg), attach the COI, send the acknowledgement. |
| I10 | About 1% of documents are invalid, expired or **encrypted**; these are handled explicitly. |
| I11 | Report rows with `INS_EXPIRY` already in the past are **overdue**: highest priority, escalated straight away. |
| I12 | If the report carries `RENTAL_END` (old 8-column layout) and it is before `run_date` → `RENTAL_ENDED`: flagged for officer confirmation, not chased. Not applicable to the current 7-column layout. |
| I13 | Blank `INS_EFFECTIVE` / `INS_EXPIRY` → `NO_INSURANCE_ON_RECORD`: the driver is asked for a first certificate, unless config `chase_no_insurance` is 0. All 25 blank rows in the sample are `OWNR` / `PRIM` in the old layout, i.e. possibly not rentals: **to confirm with CDG**. |

### 4.2 FMS schema for DR-10 (from the PHC Rental INS Expire alert report)

**Report columns** (email body, fixed width; and `VF Report Data.xlsx`):

| Column | Example | Notes |
|---|---|---|
| `DRV_NM` | `CHUA LAY KEONG` | Uppercase full name. Used for the policy-holder match. |
| `DRV_IC_N` | `S801XXXXX` | **Masked**: prefix + 3 digits only. Not usable as a key (A4). |
| `VEH_REGN` | `SMH3292H` | **Case key.** Validate the checksum letter. |
| `MOBILE1_N` | `84163774` | 8 digits. SMS channel. |
| `EMAIL` | `bratchua@gmail.com` | May be **blank** (e.g. many `PRIM` rows) → SMS / officer channel. Mixed case. |
| `INS_EFFECTIVE` | `2025-04-06` | Start of current insurance. Synthesised by the team (expiry minus 12 or 18 months). Blank = no insurance on record (I13). |
| `INS_EXPIRY` | `2026-04-06` | `YYYY-MM-DD`. Many sample rows are already past (I11). |

**Fake FMS tables (`cdg_sim.fms_ins`):**

| Table | Columns |
|---|---|
| `phc_ins_report` | the 8 report columns above, plus `report_date` (generated snapshot) |
| `vehicles` | `VEH_REGN, fleet_type (PHC / Virtual Fleet), current_driver_id` |
| `drivers` | `driver_id, DRV_NM, DRV_IC_N (clear in sim; masked in the report), MOBILE1_N, EMAIL` |
| `insurance_policies` | `VEH_REGN, insurer, policy_no, policy_holder, INS_START, INS_EXPIRY, doc_type, interim_flag` (record updated by the bot) |
| `onboarding_insurance` | `VEH_REGN, driver_id, policy_holder, insurer, policy_no, onboard_date` (I4 reference) |
| `attachments` / `update_log` | COI files and an audit of every bot write |

**Draft case and output fields (`dr10.gold_insurance_cases`):**
`case_id, VEH_REGN, DRV_NM, INS_EXPIRY (current), days_to_expiry, bucket, status, exception_codes, proposed_INS_START, proposed_INS_EXPIRY, insurer, policy_no, confidence, evidence_uri, fms_update_status, fms_update_dt, ack_sent_at`.

---

## 5. Backlog

### Phase 1: Data requests, foundation and simulated world

#### INS-1 · Data requirements and sample request to CDG
- **Phase** 1 · **SP** 3 · **Owner** INa + UX · **Depends on**: none (ongoing)
- **Description:** Consolidate the data fields identified in the discovery session, submit the requirements to CDG's Data Team, and ask for representative samples so the solution can be developed and validated on realistic inputs. Supervisor action item from the 23 Oct 2026 consultation.
- **Tasks:**
  - Write a data-requirements sheet (`Plan/data_requirements_dr10.md`). For each item, give the field name, description, source system, example, and whether it is mandatory:
    - FMS insurance report fields (§4.2);
    - FMS insurance record fields updated by officers (start/end, insurer, policy no., attachment);
    - onboarding insurance fields;
    - the fields checked on external insurance documents (I3).
  - Request representative samples, redacted if needed:
    - external insurance documents: COIs from the main insurers, cover letters, and examples of invalid, expired and encrypted documents;
    - driver submission emails;
    - whether vehicles with blank insurance dates are in scope (see I13);
    - the approved insurer list.
  - Submit the request to CDG's Data Team and keep a request log (date sent, owner, status, follow-up). Keep the supervisor informed, since they are following up with CDG directly.
  - When samples arrive: update the INS-3 / INS-4 generators and re-check the assumptions register (§9).
- **Acceptance criteria:**
  - [ ] The data-requirements sheet covers every field used in §4.2 and I3, each with a description and source.
  - [ ] The request has been submitted to CDG's Data Team and is recorded in the request log.
  - [ ] Each requested item shows a status (received / pending / not available) and its fallback (§1.1), and the status is reviewed every week.

#### INS-2 · Platform foundation (shared with DL-2)
- **Phase** 1 · **SP** 13 · **Owner** PL · **Depends on**: none
- **Description:** Set up the Databricks workspace and the shared building blocks once, so both DR-10 and DR-13 use them.
- **Tasks:**
  - **Repository and bundle:**
    - Add `Shared/Common/` with `common/`, `adapters/`, `synth/`.
    - Add `tests/` and `resources/`.
    - Add a `demo` target to `databricks.yml`.
    - Add `requirements.txt`: `msoffcrypto-tool, openpyxl, pdfplumber, pypdf, reportlab, pillow, rapidfuzz, pytesseract, beautifulsoup4, streamlit, mlflow`.
    - Add a Tesseract init script.
  - **Unity Catalog:**
    - Catalog `cdg_dr`, with schemas `ref`, `dr10`, `dr13`, `ops` and volume `raw/{fms_exports, insurance_docs, mailbox, rosters, portal_evidence}`.
    - Catalog `cdg_sim` (simulated systems).
    - Secret scope `cdg-dr`.
    - Column masks on PII for non-team users.
  - **Utilities:**
    - `vehicle.is_valid_reg()` (SG checksum letter);
    - `nric.is_valid()` / `generate_fake()`;
    - `pii.hash()`;
    - `dates.parse_any()`;
    - `dates.prev_working_day()` / `next_working_day()` (SG holidays);
    - log redaction.
  - **Config tables:**
    - `ref.reminder_calendar` (I2);
    - `ref.thresholds` (τ, holder fuzzy 0.9, cover letter 30 days, extension 1 month);
    - `ref.approved_insurers`;
    - `ref.biz_pa` (code, description, `in_scope`, `channel`);
    - `ref.templates`;
    - `ref.sg_public_holidays`;
    - `ref.status_codes`.
  - **Case model:**
    - Generic case table plus append-only `ops.case_events`.
    - `case_state.transition()` with allowed transitions and idempotent MERGE.
  - **Expiry bucketing (AR1):** `bucket(expiry_date, run_date)` → `>60 | 60–31 | 30–15 | 14–8 | 7–2 | 1–0 | EXPIRED`.
  - **Metrics logger (AR3):** `metrics.step()` → `ops.run_metrics`, including `officer_seconds`.
  - **Adapter interfaces:**
    - `FmsInsClient`, `Mailbox`, `SmsGateway`;
    - a `get_client(name, mode="sim")` factory.
  - **CI:** pytest runs on every push.
- **Acceptance criteria:**
  - [ ] `databricks bundle deploy -t dev` succeeds, and the setup notebook is safe to re-run.
  - [ ] ≥ 20 utility unit tests pass. Every `VEH_REGN` in `VF Report Data.xlsx` passes the checksum or is listed as a data finding.
  - [ ] Changing a config row (for example τ) changes behaviour on the next run without a code change.
  - [ ] Illegal case transitions raise an error, and re-running a job creates no duplicate cases or events.
  - [ ] Bucket boundary tests pass at 60, 31, 30, 15, 14, 8, 7, 2, 1, 0 and −1 days.
  - [ ] No pipeline module imports a `Sim*` class directly.

#### INS-3 · Fake FMS and the PHC insurance expiry report
- **Phase** 1 · **SP** 8 · **Owner** INa · **Depends on** INS-2
- **Description:** Profile the real report sample and build a fake FMS that produces the same report at realistic volume, delivered the way FMS delivers it (by email).
- **Tasks:**
  - **Profile `Data/VF Report Data.xlsx`** (50 rows, 8 columns):
    - blank share per column and the rows with no insurance on record;
    - policy term (`INS_EXPIRY` minus `INS_EFFECTIVE`);
    - share of past `INS_EXPIRY` rows;
    - what the previous 8-column layout (`BIZ_PA`, `RENTAL_END`) says about the uninsured rows;
    - `VEH_REGN` checksum pass rate;
    - name formats (`BIN`, `B`, bracketed names);
    - the IC mask pattern.
    - Also record the email's fixed-width layout (column start positions, dashed separator).
    - Write it all to `Plan/data_profile_vf_report.md`, with the open questions for CDG.
  - **Fake FMS DDL (§4.2):** `phc_ins_report`, `vehicles`, `drivers`, `insurance_policies`, `onboarding_insurance`, `attachments`, `update_log`.
  - **`SimFmsInsClient`:**
    - `get_expiry_report(run_date)`, `get_policy()`, `get_onboarding()`;
    - `update_insurance(VEH_REGN, start, end, insurer, policy_no, approval_id)`;
    - `attach_evidence()`.
    - Writes need an officer approval recorded in `case_events`.
    - Every write is logged.
  - **Report generator** (`synth/vf_report_gen.py`, seeded):
    - about 3,000 vehicles;
    - blank-email and no-insurance rates as parameters, policy terms of 12 or 18 months;
    - expiries from −60 to +90 days;
    - overdue and rental-ended rows;
    - checksum-valid regs.
    - Ground truth goes to `cdg_sim.truth_dr10_vehicles`.
  - **Daily report email** "PHC Rental INS Expire alert report" from `report@ctpl.com.sg`, with a fixed-width body, placed in the sim inbox. Also write an `.xlsx` copy to `raw/fms_exports`.
- **Acceptance criteria:**
  - [ ] The profile document lists every column with type, null %, value set or range, and role.
  - [ ] The fake report has the same columns and formats as the sample (masked IC, blanks preserved), and distributions are within ±5% of the profile.
  - [ ] FMS writes without an officer approval are rejected, and each successful write has one `update_log` row.
  - [ ] Generation is reproducible from the seed.

#### INS-4 · Simulated mailbox, synthetic insurance documents and driver emails
- **Phase** 1 · **SP** 13 · **Owner** INb · **Depends on** INS-3 (samples from INS-1 improve it but don't block it)
- **Description:** Build the labelled document corpus and the inbox it arrives in, and simulate the two-way department ↔ driver email exchange. If CDG's sample documents haven't arrived, build the templates from sample screenshots (A5). Start with 5 hand-made placeholder COIs so Phase 2 isn't blocked.
- **Tasks:**
  - **Mailbox:**
    - `cdg_sim.mailbox.inbox` / `outbox`, plus `.eml` files and attachments in the Volume;
    - `SimMailbox.fetch_new(since)` (watermark) and `send()`;
    - optional `ImapMailbox` for a fake DR account behind the same interface.
  - **COI and cover-letter generator:**
    - One `reportlab` template per insurer layout.
    - Fields: policy holder (`DRV_NM` or a company), insurer, policy no., `VEH_REGN`, period, private-hire clause.
    - Each document is linked to a fake FMS vehicle.
    - Degradations: rotation, blur, JPEG noise, phone-photo perspective, low contrast, multi-page.
    - Edge cases:
      - wrong vehicle; expired; coverage gap; holder mismatch;
      - unapproved insurer; no private-hire clause;
      - cover letter; non-insurance file; duplicate;
      - **encrypted PDF (~1%)**.
    - About 2,000 documents, with labels in `dr10.synth_labels`, split into dev and test.
  - **Driver email generator:** variants:
    - with or without the `[DR10-<case_id>]` token;
    - sender differs from the FMS `EMAIL`;
    - forwarded thread;
    - 0–3 attachments (including signature images);
    - free-text body;
    - late or duplicate submissions.
- **Acceptance criteria:**
  - [ ] The corpus mix is about 80% clean, 19% edge/degraded and 1% encrypted (±2%), every document is labelled, and dev and test splits do not overlap.
  - [ ] `fetch_new` returns only unprocessed mail, with attachments as bytes plus MIME type. Switching to IMAP is a config change only.
  - [ ] ≥ 10% of emails have no token, ≥ 5% come from an address not in FMS, and every email links to ground truth.

---

### Phase 2: Core pipeline

#### INS-5 · Report ingestion, case opening and reminders (FR1, AR1, FR4)
- **Phase** 2 · **SP** 8 · **Owner** INa · **Depends on** INS-3
- **Description:** Replaces officers reading the alert-report email and sending reminders by hand.
- **Tasks:**
  - **Job `dr10_ingest_report`:**
    - Pick up the report email (sender `report@ctpl.com.sg`) or an `.xlsx` drop.
    - Parse the fixed-width body using the INS-3 layout spec. If a long name shifts the columns, fall back to a regex anchored on `VEH_REGN`.
    - Output `dr10.bronze_ins_report`.
  - **Cleaning and scope:**
    - Uppercase and checksum-check `VEH_REGN` (invalid → `DATA_ERROR`).
    - Lowercase emails; blank email → `channel = SMS_ONLY`.
    - Apply the optional `BIZ_PA` scope when that column is present (I1).
    - `RENTAL_END < run_date` → `RENTAL_ENDED` when that column is present (I12); blank insurance dates → `NO_INSURANCE_ON_RECORD` (I13).
    - `INS_EXPIRY < run_date` → `OVERDUE`, top priority (I11).
    - Dedupe on `VEH_REGN`.
    - Bucket the case.
  - **Open or refresh** `dr10.gold_insurance_cases`: one open case per vehicle per policy cycle.
  - **Reminders** at the I2 offsets:
    - Email subject `[DR10-<case_id>] Insurance renewal for <VEH_REGN>`, and/or SMS, according to `channel`.
    - Overdue (and uninsured) cases go straight on the officer call list; they get no reminder email (changed in Nov 2026, #8).
    - Stop once the case is closed.
    - Every send is logged in `case_events`.
- **Acceptance criteria:**
  - [ ] All 50 sample rows parse correctly from both the email text and the xlsx, and generated reports parse with 100% field accuracy. A re-sent report is not loaded twice.
  - [ ] Rule tests pass. For example: `SMH3292H` with `INS_EXPIRY 2026-04-06` on run date 2026-09-22 → `OVERDUE`; blank `EMAIL` → `SMS_ONLY`.
  - [ ] When a `BIZ_PA` scope is configured, out-of-scope codes create no cases. Re-runs create no duplicates.
  - [ ] Reminders go out on their scheduled days, tokens are unique, `SMS_ONLY` cases never get an email, and nothing is sent after closure.

#### INS-6 · Mailbox ingestion, OCR and field extraction
- **Phase** 2 · **SP** 13 · **Owner** INb · **Depends on** INS-4, INS-5
- **Description:** Poll the mailbox on a fixed schedule (fixing the "no fixed time to check email" pain point). Turn the **email content and the attachments** (PDFs and images) into structured fields.
- **Tasks:**
  - **Job `dr10_ingest_mail`**, every 30 min:
    - `fetch_new()` → save attachments to `raw/insurance_docs/{date}/` → `dr10.bronze_inbound_docs`.
    - Match to a case, in order:
      1. subject token;
      2. sender email = FMS `EMAIL`;
      3. `VEH_REGN` found in the body or document.
      - Otherwise → `UNMATCHED` queue.
    - Dedupe by sha256.
    - `pypdf.is_encrypted` → `ENCRYPTED_DOC` and an auto-reply (I10).
    - Drop signature and logo images.
  - **OCR:**
    - Digital PDFs: `pdfplumber` text layer.
    - Images and scans: deskew, then Tesseract (or `ai_parse_document`) with per-token confidence.
  - **Email-body extraction:** pick up insurance details that drivers type into the email itself, for example "policy renewed with X, valid till 31/12/2027, vehicle SMH3292H". Store them as a separate source. They can corroborate attachment values but never replace a missing document.
  - **Field extraction** with two independent extractors:
    - (a) rules: regex plus anchors per insurer;
    - (b) LLM: `ai_query` with a JSON schema.
    - Classify `doc_type` ∈ {COI, COVER_LETTER, OTHER}.
    - Output `dr10.silver_extractions` (I3 fields, with per-extractor values).
- **Acceptance criteria:**
  - [ ] ≥ 98% of synthetic emails match the correct case, duplicates are processed once, and 100% of encrypted documents are detected and answered.
  - [ ] Every non-encrypted document yields text or `UNREADABLE`, and character accuracy is ≥ 98% on clean dev documents.
  - [ ] Per-field dev accuracy is reported for (a), (b) and the combination. Doc-type accuracy is ≥ 98%. Output is always schema-valid.
  - [ ] Values extracted from the email body are stored with `source = EMAIL_BODY`. A case whose only evidence is the email body is never auto-verified.

#### INS-7 · Confidence scoring and threshold calibration (AR2)
- **Phase** 2 · **SP** 5 · **Owner** INb · **Depends on** INS-6
- **Description:** Decide, with evidence, when a document can be auto-accepted.
- **Tasks:**
  - Per-field confidence combines:
    - OCR confidence;
    - format validity (`VEH_REGN` checksum, dates, start < end);
    - agreement between (a) and (b);
    - agreement with the FMS row.
  - Overall confidence = minimum over the critical fields (`vehicle_no, period_end, policy_holder`).
  - Sweep τ on the dev set and log to MLflow: accuracy above τ, coverage and a reliability plot.
  - Choose τ for ≥ 99.5% field accuracy on auto-accepted documents. Save it to `ref.thresholds`.
- **Acceptance criteria:**
  - [ ] An MLflow run contains the τ/coverage curve and the reliability plot.
  - [ ] The chosen τ is stored in config.
  - [ ] **0 false accepts** on the dev set at τ.

#### INS-8 · Validation rules and routing (FR2, FR3, I6, I8)
- **Phase** 2 · **SP** 8 · **Owner** INa · **Depends on** INS-6, INS-7
- **Description:** Check extracted data against FMS and onboarding, then send each document to the right path automatically.
- **Tasks:**
  - **Rules** (`validate.py` → `dr10.silver_validations`):
    - V1: document vehicle = case `VEH_REGN`.
    - V2: holder fuzzy-matches `DRV_NM` or the onboarding holder (≥ 0.9; company holders allowed). If the document shows an NRIC, compare it with the masked `DRV_IC_N` prefix as a weak signal.
    - V3: renewal with no gap: `period_end > current INS_EXPIRY` and `period_start ≤ INS_EXPIRY + 1 day`.
    - V4: not expired; `period_end ≥ run_date + 30d`.
    - V5: insurer is approved; private-hire use is covered.
    - V6: consistent with the onboarding record; policy-no. pattern matches the insurer.
    - V7: cover letter → `INTERIM_COVER`; proposed expiry = current + 1 month (capped at letter date + 30 days) (I7).
  - **Routing:**
    - All rules pass and confidence ≥ τ → `AUTO_VERIFIED`.
    - Soft failure or low confidence → `NEEDS_REVIEW`, with reasons.
    - Hard failure (wrong vehicle, expired, encrypted, unreadable, not insurance) → `RESUBMISSION_REQUESTED`, with a reason-specific email (SMS if there is no email).
- **Acceptance criteria:**
  - [ ] Every rule has positive and negative tests, and every injected edge case fails the correct rule.
  - [ ] Routing matches the expected route in `synth_labels` for ≥ 97% of documents.
  - [ ] **No hard-failure document is ever `AUTO_VERIFIED`.**

---

### Phase 3: Officer workflow, testing and handover

#### INS-9 · FMS update, acknowledgement and weekly follow-up (FR5, FR6, I7, I9)
- **Phase** 3 · **SP** 5 · **Owner** INa · **Depends on** INS-8, INS-10
- **Description:** Replaces the manual FMS search and update, attachment, acknowledgement and weekly spreadsheet review.
- **Tasks:**
  - **On approval:**
    - `update_insurance(VEH_REGN, start, end, insurer, policy_no)`;
    - `attach_evidence()`, with the file renamed `<VEH_REGN>_<period_end>.pdf`;
    - acknowledgement email or SMS;
    - close the case.
  - **Interim cover:** extend the expiry by 1 month only and keep the case open.
  - **Weekly follow-up job:**
    - next reminder for `RESUBMISSION_REQUESTED` and `INTERIM_COVER` cases;
    - ≤ 7 days with no valid document, or `OVERDUE` → officer call list;
    - cover letter near day 30 → escalate;
    - `RENTAL_ENDED` → officer confirmation task.
- **Acceptance criteria:**
  - [ ] FMS end state matches the truth for every approved document, and every write is logged.
  - [ ] Exactly one acknowledgement per closed case.
  - [ ] In the scenario run, no vehicle reaches expiry without a verified document or an escalation task.

#### INS-10 · Officer review app and dashboard
- **Phase** 3 · **SP** 8 · **Owner** UX · **Depends on** INS-8
- **Description:** One place for officers to work the queue, and visibility for management. Replaces the tracking spreadsheet.
- **Tasks:**
  - **Databricks App (Streamlit), DR-10 tab:**
    - queue with filters (bucket, insurer, status, reason);
    - document preview next to the editable extracted fields, with confidence colours;
    - report row (`DRV_NM, VEH_REGN, INS_EFFECTIVE, INS_EXPIRY`);
    - rule ticks and crosses;
    - actions: Approve / Edit & approve / Request resubmission / Escalate;
    - bulk approve for `AUTO_VERIFIED`;
    - unmatched-email queue with a manual case link;
    - case history.
  - **AI/BI dashboard:**
    - open cases by bucket and insurer;
    - overdue count;
    - inbound documents per day;
    - straight-through %;
    - review and resubmission reasons;
    - at-risk vehicles;
    - SLA (3–5 days);
    - backlog trend;
    - **updated insurance information**: a per-vehicle view of current insurer, policy no., start/end and last update;
    - **document validity status**: valid / interim cover / expired / invalid / awaiting;
    - **processing status**: received → extracted → routed → approved → FMS updated.
- **Acceptance criteria:**
  - [ ] Every action records the officer id in `case_events`, and edits are stored as officer corrections.
  - [ ] Once FMS is updated, the dashboard shows the updated insurance details and the document validity and processing status for every vehicle.
  - [ ] 100 auto-verified documents can be approved in one action, and the queue loads in < 3 s for 2,000 cases.
  - [ ] Every dashboard tile is reproducible from a documented SQL query.

#### INS-11 · Scenario run, evaluation, baseline comparison and handover
- **Phase** 3 · **SP** 8 · **Owner** INb + UX · **Depends on** INS-9, INS-10
- **Description:** Prove it works, measure the gain and hand over.
- **Tasks:**
  - **Scenario runner** `run(start_date, weeks, seed)`:
    - generates the daily report email;
    - simulates driver replies (on time, late, wrong document, cover letter, none) and officer approvals.
  - **Held-out evaluation:** per-field accuracy, doc-type accuracy, calibration, straight-through % at τ. Logged to MLflow.
  - **Baseline comparison (AR3):**
    - manual: 2 officers × 8 h for 300–500 cases a day → minutes per case;
    - automated: runtime plus review and approval seconds from `ops.run_metrics`;
    - backlog impact vs the 3–5 day SLA.
  - **Descriptive and trend analysis** on the generated data, to show business insights and the value of the solution:
    - expiry volume by month and by insurer;
    - share of overdue vehicles;
    - driver response lag after each reminder;
    - resubmission rate and reasons;
    - cover-letter usage;
    - straight-through rate over time;
    - backlog before vs after.
    - Clearly label everything as based on synthetic data.
  - **Handover:** architecture diagram, job runbooks, adapter-swap guide, threshold-tuning guide, template catalogue, data profile, automation-boundary table, assumptions register (§9).
  - **Live demo:** report email → case → reminder → driver reply → extraction → routing → approval → FMS updated → dashboard.
- **Acceptance criteria:**
  - [ ] 4 simulated weeks at 300–500 cases a day finish in < 30 min, and are reproducible from the seed.
  - [ ] **0 false accepts** on the held-out test set, and the FMS end state matches the truth.
  - [ ] The baseline report shows minutes per case, officer-hours per day, % straight-through and backlog trend, with assumptions stated.
  - [ ] The descriptive and trend analysis is presented, with each insight tied to a business decision and the synthetic-data caveat stated.
  - [ ] A teammate can deploy and run the demo from the docs alone.

---

## 6. Automation boundary
| Step | Automated | Officer-owned |
|---|---|---|
| Report ingestion, scope, overdue / rental-ended flags | ✅ | confirms rental-ended |
| Reminders (email/SMS) | ✅ | |
| Mail intake, matching, dedupe, encrypted handling | ✅ | unmatched queue |
| Extraction, rules, confidence routing | ✅ | low-confidence review |
| Resubmission and acknowledgement messages | ✅ | |
| FMS update | ✅ after approval | ✅ approves (bulk for high confidence) |
| Doubtful authenticity | flags | ✅ |

## 7. Open items (TBC with CDG)
1. Are vehicles with blank insurance dates in scope (I13)? In the old layout they were all `OWNR` / `PRIM`.
2. Will the report ever carry `BIZ_PA` / `RENTAL_END` again?
3. Sample external insurance documents and driver emails (requested in INS-1; fallback in INS-4).
4. Approved insurer list and the policy-holder matching rule (driver vs company).
5. Exact cover-letter extension formula.

## 8. Effort
About 93 SP across 11 tickets. If capacity is short, drop the optional IMAP mailbox in INS-4 first.

## 9. Assumptions, limitations and simulated components (for the interim presentation)
| Type | Item | Impact / how it is handled |
|---|---|---|
| Simulated | FMS (report, insurance records, update) | Fake SQL database behind an adapter. Writes need officer approval. |
| Simulated | DR mailbox and the department ↔ driver email and reminder exchange | Sim inbox/outbox (optionally a fake IMAP account). |
| Simulated | Moobicast SMS | Sim outbox and replies. |
| Synthetic | Insurance documents, driver emails, expanded report data | Generated from the samples or screenshots; ground-truth labels allow accuracy measurement. |
| Assumption | Documents are genuine once the driver acknowledges them (I5) | Authenticity checks stay officer-owned. |
| Assumption | Scope of blank-insurance vehicles (I13), approved insurers, cover-letter formula | Kept as config; to be confirmed by CDG. |
| Limitation | Accuracy and time savings are measured on synthetic data | Results show feasibility, not production performance. Validate again on real samples once received. |
| Limitation | No live FMS, mailbox or SMS integration | Production needs the CDG IT connectors; only the adapters change. |
