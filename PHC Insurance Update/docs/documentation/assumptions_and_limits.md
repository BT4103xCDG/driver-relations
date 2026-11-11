# Assumptions and known limitations

## Assumptions
- No API for FMS or the mailbox: both are simulated through adapters; the FMS report is a call to the mock API. Data is synthetic except the 9 CDG test-pack documents.
- Manual baseline is 2 officers x 8 h for 300-500 cases a day. Officer time: 45 s full review, 4 s bulk approval, 5 min per phone call (all configurable).
- Calls and SMS are manual. The system only creates the reminder to call (status ESCALATED, next action CALL).
- Day 0: a vehicle is de-associated only by an officer (one or in bulk), once its insurance and any cover note on file have expired; a vehicle with no insurance on record is not offered for removal. An approved renewal that is still valid associates the vehicle with the same driver again (our assumption: CDG to confirm). The mock Driver App changes only when the officer records that the driver logged out.

## Measured
- The 9 test documents with the real LLM (Databricks Llama 3.3 70B): every vehicle and expiry read correctly; the one failure is OCR garbling the plate on the Income scan, which `eval/main.py` names as an OCR error and check R5 sends to an officer.

## Limitations
- Synthetic results are an estimate, not production evidence; 20 documents is a small sample and real documents will be messier.
- One LLM reads every document; a confident wrong answer is caught only by checks R2-R5. Only five checks remain: holder, insurer, policy-number, gap, period and private-hire problems no longer stop a document.
- One model endpoint, no fallback: if Databricks is down or over budget, documents wait for an officer and are read again on the next run. The endpoint may be billed.
- Text typed in an email body is not read; an officer handles those replies.
- Spark store and cluster run tested only via the local parquet store and DuckDB.
