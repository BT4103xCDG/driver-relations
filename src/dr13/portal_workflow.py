"""Retrieve one mock response per worklist driver without evaluating or writing FMS."""
from datetime import date

import pandas as pd

from cdg_common.adapters import PortalUnavailable, PortalBlocked
from cdg_common.dates import parse_any
from .clients import create_onemotoring_demo_client, onemotoring_demo_scenario


def run_mock_enquiries(worklist: pd.DataFrame, run_date: date,
                       client_factory=create_onemotoring_demo_client) -> list[dict]:
    if not worklist["driver_id"].is_unique:
        raise ValueError("The enquiry worklist contains duplicate driver IDs")
    results = []
    for driver in worklist.to_dict("records"):
        row = {"driver_id": driver["driver_id"], "Name": driver["Name"], "Entity": driver["Entity"],
               "enquiry_status": "", "html": None, "demo_scenario": None}
        dob = parse_any(driver["DOB"])
        if dob is None:
            row["enquiry_status"] = "MISSING_DOB"
        elif pd.isna(driver["NRIC"]) or not str(driver["NRIC"]).strip():
            row["enquiry_status"] = "MISSING_IDENTIFIER"
        else:
            try:
                portal = client_factory(driver, run_date)
                row["html"] = portal.lookup(str(driver["NRIC"]), dob.isoformat())
                row["enquiry_status"] = "RESPONSE_RECEIVED"
                row["demo_scenario"] = onemotoring_demo_scenario(driver)
            except PortalBlocked:
                row["enquiry_status"] = "PORTAL_BLOCKED"
            except PortalUnavailable:
                row["enquiry_status"] = "PORTAL_UNAVAILABLE"
            except ValueError:
                row["enquiry_status"] = "INVALID_LOOKUP_INPUT"
        results.append(row)
    return results
