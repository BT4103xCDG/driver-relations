"""COMMAND 3, WEEKLY: chase unanswered rejections, build the officer call list, watch cover notes about to lapse.

    python "Shared/PHC Insurance Update/scripts/run_weekly.py" [--root .data] [--date 2026-10-26]
"""
from _common import context, parse, show

args = parse(__doc__)
from dr10 import pipeline                                     # noqa: E402

show(pipeline.run_weekly(context(args)))
