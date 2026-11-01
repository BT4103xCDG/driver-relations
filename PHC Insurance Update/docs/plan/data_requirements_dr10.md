# DR-10 data requirements and sample request to CDG's Data Team (INS-1)

Purpose: consolidate every data field the PHC insurance automation needs, say where it comes from, and ask CDG for representative samples. Action item from the 23 Oct 2026 supervisor consultation. The academic supervisor is following up with CDG directly, so send them a copy.

**Status of this document:** the sheet is complete and the request is written (§5), but **it has not been sent**. The team sends it, then fills in the request log (§6).

## 1. FMS: PHC insurance expiry report (inbound, emailed by FMS)

| Field | Description | Source | Example | Mandatory | Status |
|---|---|---|---|---|---|
| `DRV_NM` | Driver full name (upper case) | FMS drivers | `CHUA LAY KEONG` | Yes | Received (50-row sample) |
| `DRV_IC_N` | IC number, masked to prefix + 3 digits | FMS drivers | `S801XXXXX` | Yes (weak signal only) | Received |
| `VEH_REGN` | Vehicle registration number = case key | FMS vehicles | `SMH3292H` | Yes | Received |
| `MOBILE1_N` | Mobile number for SMS | FMS drivers | `84163774` | Yes | Received |
| `EMAIL` | Driver email; may be blank | FMS drivers | `bratchua@gmail.com` | No | Received |
| `INS_EFFECTIVE` | Start date of current insurance | FMS insurance | `2025-04-06` | Yes (needed for gap-in-cover check) | Received, **synthesised by the team** (expiry minus 12 or 18 months) |
| `INS_EXPIRY` | End date of current insurance | FMS insurance | `2026-04-06` | Yes | Received |

Delivery format: fixed-width text table in the email body (sender `report@ctpl.com.sg`, subject "PHC Rental INS Expire alert report"). Please also confirm the schedule (daily?) and the window (how far ahead does it list?).

## 2. FMS: insurance record fields that officers update (outbound, written by us after approval)

| Field | Description | Example | Mandatory | Status |
|---|---|---|---|---|
| `INS_EFFECTIVE` / `INS_EXPIRY` | New period from the certificate | `2026-10-23` / `2027-10-22` | Yes | Fields known; **no API** (constraint), simulated by a fake SQL database |
| Insurer | Insurer name | `ETIQA` | Yes | Requested: sample FMS screen |
| Policy number | From the certificate | `5118053101-05` | Yes | Requested |
| Policy holder | Name on the certificate | `YATTNRIDE` | Yes | Requested |
| Attachment | The certificate PDF/image | `SFB2552D_2027-04-17.pdf` | Yes | Requested: how FMS stores attachments |
| Remarks | Free-text note | | No | Requested |

## 3. Onboarding insurance record (cross-check source, I4)

| Field | Description | Mandatory | Status |
|---|---|---|---|
| `VEH_REGN` | Vehicle | Yes | Requested |
| Policy holder | Holder recorded at onboarding | Yes | Requested |
| Insurer, policy number | At onboarding | No | Requested |
| Driver identity | Link to the driver record | Yes | Requested |
| Onboarding date | | No | Requested |

## 4. Fields checked on external insurance documents (I3)

| Field | Where it appears | Validation |
|---|---|---|
| Policy holder | "Policyholder" / "Insured Name" / "Name of Policyholder" | Matches driver, onboarding holder, or named driver; company holders allowed |
| Named / primary driver | "Primary Driver", "Named Driver" | Used when the holder is a company |
| Insurer | Letterhead | On the approved insurer list |
| Certificate / policy / cover note number | "Certificate Number", "Policy number", "Cover Note No." | Format per insurer |
| Vehicle registration | "Vehicle number", "Registration No.", "Index mark and Registration Number" | Equals the FMS vehicle; checksum letter |
| Effective date, expiry date | "Period of Insurance", "Effective/Expiry Date" | No gap with current cover; not expired; still valid at least 30 days |
| Use of vehicle | "Vehicle use", "Limitations as to Use" | Private-hire use not excluded |
| Document type | Title | Certificate of Insurance vs Motor Cover Note (30-day validity) |

## 5. Samples requested (redacted if needed)

| # | Item | Why | Status | Fallback if not received |
|---|---|---|---|---|
| 1 | Certificates of insurance from the main insurers used by PHV drivers (at least 3 per insurer) | Build and test extraction templates | **Partially received:** the team has 1 real Income certificate and 1 real Etiqa cover note, and a "Mock PHC Insurance Test Pack" of 9 files | Generate from the screenshots (done: 4 layouts, `synth/layouts.py`) |
| 2 | Cover notes / cover letters | Interim-cover rule (30 days) | 1 real Etiqa cover note received | As above |
| 3 | Invalid examples: expired, wrong vehicle, missing date, altered, blurry, password-protected PDF | Test rejection paths | Test pack has expired, wrong vehicle, missing date, conflicting date, coverage gap, blurry. Encrypted PDF not received | Generated (~1% encrypted) |
| 4 | Driver submission emails (subject lines, bodies, attachments) | Tune matching of replies to cases | Not received | Generated (`synth/email_gen.py`) |
| 5 | Onboarding insurance records | Cross-check source | Not received | Synthetic onboarding records |
| 6 | Approved insurer list | V5 rule | Not received | Placeholder list in `ref.approved_insurers` |
| 7 | Sample FMS insurance screen / update procedure | Fields to write | Not received | Fake FMS from the report schema |
| 8 | Meaning of `BIZ_PA` codes and which vehicles are in scope | Scope rule | Column removed from the new report; question still open | `chase_no_insurance` switch (see data profile) |

### Draft message to CDG's Data Team
> Hi team, for the DR-10 PHC insurance automation we need the fields in the attached sheet (§1-§4) and these samples (§5), redacted as you see fit. The highest-value items are (1) certificates from the main PHV insurers, (3) examples of invalid and password-protected documents, (5) onboarding insurance records and (6) the approved insurer list. We are building against synthetic data until real samples arrive. Could you confirm (a) the report schedule and how far ahead it lists, (b) whether INS_EFFECTIVE, insurer and policy number can be added to the report, and (c) how FMS stores insurance attachments? Thank you.

## 6. Request log

| Date sent | Sent by | To | Items | Status | Follow-up date | Notes |
|---|---|---|---|---|---|---|
| _(not sent yet)_ | | CDG Data Team (cc: academic supervisor) | §1-§5 | **Ready to send** | | Review this table every week |

## 7. Fallback summary
Everything above has a synthetic fallback, so no ticket is blocked. When real samples arrive: update the document templates in `synth/layouts.py`, the insurer patterns in `config/ref/policy_patterns.csv`, and re-run the held-out evaluation (INS-11) on the real files.
