# Email-exchange simulation: assumptions, limitations, simulated parts

Scope: `simulation/` (the scenario runner, simulated drivers and officers, generated documents, the demo app pages). The pipeline in `src/dr10`
has its own list in `docs/documentation/assumptions_and_limits.md`; this file is written to be merged into it.

## Simulated parts

| Part | What stands in for it | How it behaves |
|---|---|---|
| Drivers | `dr10_sim/drivers.py` | Read the department's emails and reply by profile: prompt 45%, late 20%, cover note first 10%, sloppy (wrong document first) 15%, silent 10%. 10% of replies have no `[DR10-...]` token. A driver chased a week after sending re-sends. |
| Insurance documents | `dr10_sim/documents.py` | One certificate or cover note per reply, for the driver's own vehicle and FMS dates. 35% are phone photos, half of those rough (blurred, low resolution, tilted). Sloppy drivers send one fault first: expired, wrong vehicle, no expiry, not a renewal, locked PDF, unreadable, not insurance. |
| Officers | `dr10_sim/officers.py` | Once a day through the review app's own service: bulk-approve verified certificates, approve cover notes, review the rest using what the document really prints. Can be switched off. Phone calls are not simulated. |
| LLM (simulated runs only) | `dr10_sim/reader.py` | Returns what each document really prints, once the OCR text shows the vehicle number. OCR, grounding, the five checks and routing run for real. `--real-llm` uses the Databricks model. |
| Time | the pipeline's simulated clock | Each day: daily run 09:00, drivers 12:00, officers 16:00, weekly follow-up on Mondays 17:00. |

## Assumptions

| # | Assumption | Why / effect |
|---|---|---|
| S1 | Driver profile shares and reply delays are our estimates | No CDG data on response behaviour yet. They change volumes and turnaround, not the logic. |
| S2 | Generated documents use one layout per type, with the insurer, holder and dates from the mock FMS | Real certificates differ by insurer. Real layouts would make extraction harder. |
| S3 | Manual effort: 2 officers x 8 h for 300-500 cases a day (1.9-3.2 officer-minutes per case) | From the brief. |
| S4 | Officer review 45 s per case, bulk approval 4 s per case | The pipeline's `config.yml`, logged in `ops.run_metrics`. |
| S5 | A phone call from the call list takes 3 minutes | Ours: the pipeline does not time calls. Calls dominate the remaining officer time, so this number matters. |
| S6 | The mock fleet (311 vehicles, the pipeline's CSVs) is representative | It has many overdue and email-less vehicles, which push about 55% of cases onto the call list. |
| S7 | Every reply reaches the mailbox and nothing bounces | No delivery failures are simulated. |

## Limitations

| Limitation | Consequence |
|---|---|
| Routing accuracy on generated documents is circular | "Routed as expected" shows the checks agree with how the documents were built. Reading accuracy is measured only on the nine CDG test documents. |
| The stand-in LLM is a perfect reader | A real model makes plausible mistakes. Simulated straight-through rates are an upper bound. |
| Small volume: about 80 cases in 4 weeks | Per-case figures are scaled up to 300-500 cases a day; queues and capacity at real volume are not simulated. |
| Documents needing manual review are rare (0-2 per 4 weeks, depending on the seed) | Matches the brief's "about 1% need follow-up". The demo data uses seed 3, which has two. |
| Emails from drivers are shown only as their first 240 characters | That is what the pipeline stores. |
| Scenario state lives on local disk (`<root>/sim/scenario`) | On Databricks a new compute would lose it. The simulation is meant to run locally for now. |
| Mock driver emails use real domains (gmail.com etc.) | Harmless while the mailbox is simulated. They must be replaced with `example.com` before any real mail connector is used. |
