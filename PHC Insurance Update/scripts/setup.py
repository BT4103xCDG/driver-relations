"""COMMAND 1, SETUP: load the mock FMS records (mock_data/fms/*.csv) and the nine test documents (as driver emails) once.

    python "Shared/PHC Insurance Update/scripts/setup.py" [--reset] [--root .data] [--date 2026-10-25]
"""
from _common import context, parse, show

args = parse(__doc__, ("--reset", dict(action="store_true", help="reload the FMS records even if the database already has some")))
from dr10 import pipeline                                     # noqa: E402

show(pipeline.setup(context(args), reset=args.reset))
