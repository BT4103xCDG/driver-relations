"""THE SCHEDULED PIPELINE (not the demo): setup (skipped when done) -> daily -> weekly (Mondays). This is what the cron / Databricks job runs.

    python "Shared/PHC Insurance Update/scripts/run_pipeline.py" [--weekly always|never|monday] [--root .data] [--date YYYY-MM-DD]
"""
from _common import context, llm_status, parse, show

args = parse(__doc__, ("--weekly", dict(choices=["monday", "always", "never"], default="monday")))
from dr10 import pipeline                                     # noqa: E402

ctx = context(args)
llm_status(ctx)
show(pipeline.run_all(ctx, weekly={"monday": None, "always": True, "never": False}[args.weekly]))
