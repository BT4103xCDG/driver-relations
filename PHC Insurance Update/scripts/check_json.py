"""Run the five checks on ONE extraction JSON and see what each check reads and why it passes or fails. No database, no LLM.

    python "Shared/PHC Insurance Update/scripts/check_json.py" doc.json --vehicle SMH3292H --fms-expiry 2026-10-31 --date 2026-10-25
    python ... check_json.py - --vehicle SMH3292H ...        # JSON on stdin
The JSON is the `extraction_json` column of dr10.extractions (see docs/documentation/validation_checks.md for an example).
--fms-expiry is the insurance expiry FMS holds for the vehicle (omit it for a vehicle with no insurance on record).
"""
import argparse
import sys

from _common import PROJECT   # noqa: F401  (puts src and Common on the path)

import pandas as pd                                           # noqa: E402

from dr10.validate_insurance.main import check_json           # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("json_file", help="path of the extraction JSON, or - for stdin")
ap.add_argument("--vehicle", required=True, help="the vehicle of the case the document is checked against")
ap.add_argument("--fms-expiry", default=None, help="insurance expiry FMS holds for that vehicle, YYYY-MM-DD")
ap.add_argument("--date", default="2026-10-25", help="run date YYYY-MM-DD")
ap.add_argument("--driver", default=None)
args = ap.parse_args()

text = sys.stdin.read() if args.json_file == "-" else open(args.json_file).read()
table, decision = check_json(text, args.vehicle, args.fms_expiry, args.date, args.driver)
with pd.option_context("display.max_colwidth", 70, "display.width", 250):
    print(table.to_string(index=False))
print(f"\nROUTE: {decision.route}   reasons: {', '.join(decision.reasons) or '-'}   hard failed: {decision.hard_failed}   soft failed: {decision.soft_failed}")
print("SUMMARY (without the LLM):", decision.summary)
if decision.proposal:
    print("PROPOSAL if an officer approves:", {k: v for k, v in decision.proposal.items() if v is not None})
