"""COMMAND 2, DAILY: query the FMS API -> cases -> email reminders / call list -> check the pending cases (OCR -> LLM -> 5 checks -> route).

    python "Shared/PHC Insurance Update/scripts/run_daily.py" [--root .data] [--date 2026-10-25]
LLM: the Databricks model (`databricks auth login`).
"""
from _common import context, llm_status, parse, show

args = parse(__doc__)
from dr10 import pipeline                                     # noqa: E402

ctx = context(args)
llm_status(ctx)
show(pipeline.run_daily(ctx))
print("LLM endpoint that answered:", ctx.llm.providers[0].endpoint if getattr(ctx.llm, "last_provider", None) else None)
