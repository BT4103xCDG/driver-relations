"""First SMS planning and draft text only; no gateway, sending or write-back."""
from datetime import date, timedelta

import pandas as pd
from cdg_common.dates import parse_any


def build_reminder_preview(worklist: pd.DataFrame, combined: pd.DataFrame,
                           run_date: date, config) -> pd.DataFrame:
    if worklist.empty:
        return pd.DataFrame()
    if not worklist["driver_id"].is_unique or not combined["driver_id"].is_unique:
        raise ValueError("Duplicate reminder driver IDs")
    indexed = combined.set_index("driver_id").to_dict("index")
    if set(indexed) != set(worklist["driver_id"]):
        raise ValueError("Every driver needs a combined evaluation before reminder planning")
    steps = [step for step in config.reminder_steps("dr13", config.get("dr13.reminder_profile"))
             if step["step"] == "SMS_BULK_1"]
    offset = int(steps[0]["offset_days"]) if steps else None
    rows = []
    for driver in worklist.to_dict("records"):
        evaluation = indexed[driver["driver_id"]]
        expiry = parse_any(driver["VL_Expiry_Date"])
        eligible = evaluation["Combined result"] == "PENDING_RENEWAL"
        active = str(driver.get("Status", "")).strip().upper() == "ACTIVE"
        mobile = driver.get("MOBILE1_N")
        contact_ok = mobile is not None and not pd.isna(mobile) and bool(str(mobile).strip())
        planned_date = expiry - timedelta(days=offset) if expiry and offset is not None else None
        message = ""
        if not eligible:
            disposition, reason = "Excluded / officer review", evaluation["Reason"]
        elif not active:
            disposition, reason = "Officer review", "FMS engagement status is not ACTIVE."
        elif not contact_ok:
            disposition, reason = "Officer review", "No primary mobile number is available."
        elif planned_date is None:
            disposition, reason = "Officer review", "First SMS schedule is disabled or expiry is missing."
        else:
            disposition = "Reminder candidate"
            reason = "TDVL expiry is unchanged and combined checks indicate pending renewal."
            message = (f"Dear {driver['Name']}, your taxi vocational licence expires on {expiry:%d %b %Y}. "
                       "Please arrange renewal before expiry. If you have already renewed, please contact your Driver Relations officer.")
            if "MEDICAL_REQUIRED" in evaluation["Flags"]:
                message += " Please contact your officer to confirm any medical examination requirements."
        timing = ("Not scheduled" if planned_date is None else "Scheduled today" if planned_date == run_date
                  else "Future" if planned_date > run_date else "Schedule date passed; check message history")
        rows.append({"driver_id": driver["driver_id"], "Driver": driver["Name"], "Entity": driver["Entity"],
                     "Preview result": disposition, "Reason": reason, "FMS expiry": expiry,
                     "First SMS planned date": planned_date, "Schedule timing": timing,
                     "Message preview": message})
    return pd.DataFrame(rows)
