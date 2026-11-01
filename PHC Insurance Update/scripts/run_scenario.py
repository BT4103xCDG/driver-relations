"""SCENARIO: simulate the department <-> driver email exchange over many days (drivers reply, officers approve, follow-ups run).

    python "PHC Insurance Update/scripts/run_scenario.py" --start 2026-10-25 --days 28          # evaluation: four weeks in one go
    python "PHC Insurance Update/scripts/run_scenario.py" --start 2026-10-25 --days 1           # demo: day one ...
    python "PHC Insurance Update/scripts/run_scenario.py" --days 1                              # ... then one more day per command
    python "PHC Insurance Update/scripts/run_scenario.py" --report                              # the report only
    python "PHC Insurance Update/scripts/run_scenario.py" --baseline                            # business-value report -> <root>/reports

--start begins a FRESH scenario (it clears DR-10's data under --root). Data goes to ./.data_scenario so the normal demo data is untouched;
to watch it: streamlit run "PHC Insurance Update/simulation/app/main.py" (the officer app plus the Emails and Business value pages).
LLM: a stand-in that knows what each generated document prints (no tokens); --real-llm uses the Databricks model instead.
"""
import json
import sys

from _common import PROJECT, build_context, parse

args = parse(__doc__,
             ("--start", dict(default=None, help="first simulated day YYYY-MM-DD: starts a fresh scenario (omit to continue the last one)")),
             ("--days", dict(type=int, default=1, help="number of days to simulate")),
             ("--seed", dict(type=int, default=7, help="random seed: the same seed gives the same run")),
             ("--no-officers", dict(action="store_true", help="leave the queue to a person in the app")),
             ("--test-pack", dict(action="store_true", help="also put the nine CDG test documents in the mailbox on day one")),
             ("--real-llm", dict(action="store_true", help="use the Databricks model instead of the stand-in")),
             ("--report", dict(action="store_true", help="print the report of the current scenario and stop")),
             ("--baseline", dict(action="store_true", help="write the business-value report (markdown + CSVs) to <root>/reports and stop")))
if args.root.endswith("/.data"):
    args.root = str(PROJECT.parent / ".data_scenario")

sys.path.insert(0, str(PROJECT / "simulation"))                  # the simulation lives outside src/: it drives the pipeline, it is not part of it
from dr10_sim import baseline                                    # noqa: E402
from dr10_sim.main import new_scenario, report, run             # noqa: E402
from dr10_sim.reader import TruthReader                          # noqa: E402


def build():
    return build_context(root=args.root, run_date=args.start or "2026-01-01", llm=None if args.real_llm else TruthReader(args.root))


ctx = new_scenario(build, args.start, seed=args.seed, test_pack=args.test_pack) if args.start else build()
if args.report:
    print(json.dumps(report(ctx), indent=2))
    sys.exit()
if args.baseline:
    path = baseline.write_report(ctx, f"{args.root}/reports")
    print(path.read_text())
    print("written to", path.parent)
    sys.exit()


def progress(day: dict) -> None:
    print(day["day"], {k: v for k, v in day.items() if k != "day" and v})


result = run(ctx, args.days, officers=not args.no_officers, progress=progress)
print(json.dumps(result["report"], indent=2))
