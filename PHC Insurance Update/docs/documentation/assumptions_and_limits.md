# Assumptions and known limitations

## Assumptions
- No API for FMS or the mailbox: both are simulated through adapters; the FMS report is a call to the mock API. Data is synthetic except the 9 CDG test-pack documents.
- Manual baseline is 2 officers x 8 h for 300-500 cases a day. Officer time: 45 s full review, 4 s bulk approval, 5 min per phone call (all configurable).
- Calls and SMS are manual. The system only creates the reminder to call (status ESCALATED, next action CALL).
- Day 0: a vehicle is de-associated only by an officer (one or in bulk), once its insurance and any cover note on file have expired; a vehicle with no insurance on record is offered for removal too (it cannot be driven). An approved renewal that is still valid associates the vehicle with the same driver again (our assumption: CDG to confirm). The mock Driver App changes only when the officer records that the driver logged out.

## Measured
- The 9 test documents with the real LLM (Databricks Llama 3.3 70B): every vehicle and expiry read correctly; the one failure is OCR garbling the plate on the Income scan, which `eval/main.py` names as an OCR error and check R5 sends to an officer.

## Limitations
- Synthetic results are an estimate, not production evidence; 20 documents is a small sample and real documents will be messier.
- One LLM reads every document; a confident wrong answer is caught only by the checks. Holder, gap, private-hire, reused-policy and conflicting-date problems send a document to an officer (R6-R11); the approved insurer, the policy-number format and the period length are not checked.
- One model endpoint, no fallback: if Databricks is down or over budget, documents wait for an officer and are read again on the next run. The endpoint may be billed.
- Text typed in an email body is not read; an officer handles those replies.
- Spark store and cluster run tested only via the local parquet store and DuckDB.
- OCR results depend on the OCR library version: `rapidocr-onnxruntime` is pinned to 1.2.3, because 1.4.x reads the Income scan's plate differently.

## Not done yet (future work)
- **Unmatched mail:** the sender gets no reply, unmatched mail older than a few days is not flagged, junk cannot be dismissed, and the case picker has no search by vehicle or driver.
- **Reminder drafts:** editing the name, vehicle or expiry does not change the message text; an edited "To" address is not written back to FMS; two officers pressing Send at the same moment can both send it; the reminder days are also fixed in code (`REMINDER_OFFSETS`), not only in `config.yml`.
- **Refused reminders:** an address the mail server keeps refusing is tried, and logged, on every run; it does not move to the call list after repeated failures.
- **Approved insurer list:** CDG has not sent it, so no check compares the insurer against it.
- **Databricks:** the daily run with the live LLM and the review app were verified on Databricks (2026-11-16); the scheduled job (`dr10_main_pipeline`) has not been run as a schedule.
