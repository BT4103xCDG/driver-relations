# Interim demo: run-book (outline; details to be filled in)

Two demos, clearly labelled: **the CDG test pack = real documents; the simulation = the process, on synthetic data.**

## Before the presentation
1. Build the backup scenario: `run_scenario.py --root .data_backup --start 2026-10-25 --days 28 --test-pack --seed 3`.
2. Build the live scenario's day one: `run_scenario.py --start 2026-10-25 --days 1 --test-pack --seed 3`.
3. Write the business-value report: `run_scenario.py --baseline`.
4. Start the app: `streamlit run "PHC Insurance Update/simulation/app/main.py"`, and check every page loads.
5. No live LLM calls on the day (quota rule): the stand-in reader is the default; any real-model readings are made beforehand.

## Running order (details TBD)
1. Real documents: the pipeline on the CDG test pack (setup, daily run, the case window for a rejection, a cover note, a review case).
2. The process: on Live, open Today's work, approve a renewal and review the Income scan from the case window, remove an expired vehicle from FMS, open an email thread (rejected, then accepted). Then switch to Simulation and press Next day a few times to show the process moving on.
3. Business value: the headline table from `baseline_report.md`, on a slide.
4. Assumptions and limitations (`assumptions_and_limits.md`).

## If something fails live
Switch the app to the backup: restart it with `CDG_DATA_ROOT=.data_backup`.
