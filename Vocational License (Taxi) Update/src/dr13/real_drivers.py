"""Optional Real Drivers file: merged into the simulated FMS at setup, never committed.

Put Data/real_drivers.csv in the activity folder (Data/ is git-ignored) with these columns:

    Name, NRIC, DOB                 required; DOB as YYYY-MM-DD or DD/MM/YYYY
    Driver_Type                     optional; HIRER (default) or RELIEF
    VL_Expiry_Date                  optional; FMS expiry as YYYY-MM-DD
    MOBILE1_N, EMAIL                optional

Every other FMS field is filled in here. Without VL_Expiry_Date, the drivers'
expiries are spread one per day from 3 days after the run date, so the first
five fall inside the app's 7-day window whenever setup is run.
"""
from datetime import date, datetime, timedelta
import hashlib
import io
from pathlib import Path

import pandas as pd

from cdg_common import nric
from .fms_input import read_snapshot_csv

REAL_DRIVERS_FILE = Path("Data") / "real_drivers.csv"
FIRST_EXPIRY_OFFSET_DAYS = 3


def real_drivers_path(activity_folder: Path) -> Path:
    return Path(activity_folder) / REAL_DRIVERS_FILE


def _parse_dob(value: str, row: int) -> date:
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"real_drivers.csv row {row}: DOB {text!r} is not YYYY-MM-DD or DD/MM/YYYY")


def _check_status(days_to_expiry: int) -> str:
    """Stored FMS check status, consistent with the synthetic rows' meaning."""
    for limit, status in ((0, "EXPIRES_TODAY"), (7, "URGENT_7D"), (14, "REMINDER_14D"),
                          (21, "REMINDER_21D"), (30, "REMINDER_30D")):
        if days_to_expiry <= limit:
            return status
    return "MATCHED"


def _mobile(identifier: str) -> str:
    """A stable placeholder number, so contact details are not flagged as missing."""
    digest = int(hashlib.sha256(f"dr13-real-driver-mobile|{identifier}".encode()).hexdigest(), 16)
    return f"{8 + digest % 2}{digest % 10_000_000:07d}"


def real_driver_rows(path: Path, run_date: date, columns: list[str]) -> pd.DataFrame:
    """Read the Real Drivers file and return full FMS report rows with these columns."""
    from .fms_setup import REAL_DRIVERS_ENTITY
    source = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    source.columns = [c.strip() for c in source.columns]
    missing = sorted({"Name", "NRIC", "DOB"} - set(source.columns))
    if missing:
        raise ValueError(f"real_drivers.csv is missing columns: {', '.join(missing)}")
    checked_on = run_date - timedelta(days=1)
    rows, seen = [], set()
    for position, item in enumerate(source.to_dict("records")):
        line = position + 2  # Header is line 1.
        identifier = nric.normalize(item["NRIC"])
        if not nric.is_valid(identifier):
            raise ValueError(f"real_drivers.csv row {line}: NRIC {item['NRIC']!r} fails the checksum")
        if identifier in seen:
            raise ValueError(f"real_drivers.csv row {line}: NRIC {identifier} appears twice")
        seen.add(identifier)
        name = item["Name"].strip()
        if not name:
            raise ValueError(f"real_drivers.csv row {line}: Name is blank")
        dob = _parse_dob(item["DOB"], line)
        given_expiry = (item.get("VL_Expiry_Date") or "").strip()
        expiry = (date.fromisoformat(given_expiry) if given_expiry
                  else run_date + timedelta(days=FIRST_EXPIRY_OFFSET_DAYS + position))
        relief = (item.get("Driver_Type") or "").strip().upper() == "RELIEF"
        age = checked_on.year - dob.year - ((checked_on.month, checked_on.day) < (dob.month, dob.day))
        issue = expiry.replace(year=expiry.year - 3) if (expiry.month, expiry.day) != (2, 29) \
            else date(expiry.year - 3, 2, 28)
        rows.append({
            "Entity": REAL_DRIVERS_ENTITY, "VL_ISSUE_D": issue.isoformat(),
            "VL_Expiry_Date": expiry.isoformat(), "VL_Expiry_Date_LTA": expiry.isoformat(),
            "NRIC": identifier, "Name": name,
            "Driver_Type": "RELIEF" if relief else "HIRER", "RENTAL_TYPE_C": "RELIEF_SHIFT" if relief else "DAILY",
            "Status": "ACTIVE", "DOB": dob.isoformat(), "AGE": str(age),
            "HOME_PHONE_N": "", "MOBILE1_N": (item.get("MOBILE1_N") or "").strip() or _mobile(identifier),
            "MOBILE2_N": "", "EMAIL": (item.get("EMAIL") or "").strip(), "Resign_Code": "",
            "VL_ENQUIRY_DT_LTA": f"{checked_on.isoformat()} 10:00:00", "VL_TYPE_LTA": "TDVL",
            "VL_STATUS_LTA": "VALID", "UPDATE_STATUS_FMS": "NOT_REQUIRED", "UPDATE_DT_FMS": "",
            "VLCHECK_STATUS": _check_status((expiry - checked_on).days), "EXCEPTION": "",
        })
    frame = pd.DataFrame(rows, columns=columns)
    # Parse exactly as the main CSV is parsed, so both seed identical column types.
    buffer = io.StringIO()
    frame.to_csv(buffer, index=False)
    buffer.seek(0)
    return read_snapshot_csv(buffer)


def add_real_drivers(snapshot: pd.DataFrame, path: Path | None, run_date: date) -> pd.DataFrame:
    """Append Real Drivers after the snapshot rows; unchanged when the file is absent."""
    if path is None or not Path(path).is_file():
        return snapshot
    extra = real_driver_rows(path, run_date, list(snapshot.columns))
    clash = set(extra["NRIC"]) & set(snapshot["NRIC"].dropna().map(nric.normalize))
    if clash:
        raise ValueError(f"real_drivers.csv repeats {len(clash)} NRIC(s) already in the FMS report")
    combined = pd.concat([snapshot, extra], ignore_index=True)
    for column in snapshot.columns:  # Keep the main report's types, e.g. AGE with blanks stays float.
        if combined[column].dtype != snapshot[column].dtype:
            combined[column] = combined[column].astype(snapshot[column].dtype)
    return combined
