"""The email-exchange simulation: simulated drivers answer the department's emails, simulated officers work the queue, day after day.

    documents.py   a certificate of insurance / cover note for a vehicle, as a PDF or a phone photo, clean or with one injected fault
    drivers.py     the drivers: read what the department sent them, reply (or not) according to a seeded profile
    officers.py    the officers: bulk-approve verified cases, review the rest (can be switched off for a person in the app)
    reader.py      a stand-in for the LLM that knows what each generated document prints (no tokens spent on long runs)
    main.py        the runner: setup, then for each simulated day daily run -> drivers -> officers -> weekly (Mondays); and the report

It lives outside `src/` on purpose: `src/dr10` is the pipeline and holds no generators or simulations of people (tests/test_architecture.py);
this package drives the pipeline from outside, as the tests do. The pipeline itself is not changed: drivers only use `mailbox.deliver()`
and read `mailbox.outbox()`, officers only call `actions/`.
The generated documents drive the exchange; OCR / LLM accuracy is still reported on the nine CDG test-pack documents only.
State (driver profiles, scheduled replies, what each document prints) is kept in `<root>/sim/scenario/` so a run can continue day by day.
"""
