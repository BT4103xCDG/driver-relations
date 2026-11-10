"""DL-3: inspect all fields of the CDG-specified FMS report using synthetic rows."""
from pathlib import Path

import pandas as pd

from cdg_common import dates, nric

DRIVER_COLUMNS = [
    "Entity", "VL_ISSUE_D", "VL_Expiry_Date", "NRIC", "Name", "Driver_Type",
    "RENTAL_TYPE_C", "Status", "DOB", "AGE", "HOME_PHONE_N", "MOBILE1_N",
    "MOBILE2_N", "EMAIL", "Resign_Code",
]
VERIFICATION_HISTORY_COLUMNS = ["NRIC", "VL_Expiry_Date_LTA", "VL_ENQUIRY_DT_LTA", "VL_TYPE_LTA", "VL_STATUS_LTA"]
PROCESSING_HISTORY_COLUMNS = ["NRIC", "UPDATE_STATUS_FMS", "UPDATE_DT_FMS", "VLCHECK_STATUS", "EXCEPTION"]
DATE_COLUMNS = ["VL_ISSUE_D", "VL_Expiry_Date", "VL_Expiry_Date_LTA", "DOB"]
TIMESTAMP_COLUMNS = ["VL_ENQUIRY_DT_LTA", "UPDATE_DT_FMS"]
TEXT_COLUMNS = ["NRIC", "HOME_PHONE_N", "MOBILE1_N", "MOBILE2_N", "EMAIL"]


def seed_source(activity_folder: Path) -> Path:
    """CDG's report when it is present locally (Data/ is not committed), else the committed synthetic CSV."""
    report = activity_folder / "Data" / "CDG_VL_Report_500.xlsx"
    return report if report.is_file() else activity_folder / "mock_data" / "fms" / "vl_report.csv"


def read_snapshot_csv(source) -> pd.DataFrame:
    """Parse dates as read_excel does, so CSV and Excel sources seed identical column types."""
    return pd.read_csv(source, dtype={column: "string" for column in TEXT_COLUMNS},
                       parse_dates=DATE_COLUMNS + TIMESTAMP_COLUMNS)


def read_snapshot(path: Path) -> pd.DataFrame:
    """Read only. Source values and row order are retained, including intentional defects."""
    text = {column: "string" for column in TEXT_COLUMNS}
    if Path(path).suffix.lower() == ".csv":
        frame = read_snapshot_csv(path)
    else:
        frame = pd.read_excel(path, sheet_name="Report_Data", engine="openpyxl", dtype=text)
    required = set(DRIVER_COLUMNS + VERIFICATION_HISTORY_COLUMNS + PROCESSING_HISTORY_COLUMNS)
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"FMS snapshot is missing expected columns: {', '.join(missing)}")
    extra = sorted(set(frame.columns) - required)
    if extra:
        raise ValueError(f"Classify new source columns before loading them: {', '.join(extra)}")
    return frame


def snapshot_views(frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Complete FMS records and optional historical views; all fields originate in FMS.

    These views are not newly retrieved portal responses or independent truth labels.
    """
    return (frame.copy(), frame[VERIFICATION_HISTORY_COLUMNS].copy(),
            frame[PROCESSING_HISTORY_COLUMNS].copy())


def profile_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """Summarise types, nulls, categories and date ranges without exposing identity/contact values."""
    rows = []
    for column in frame.columns:
        values = frame[column]
        populated = values.dropna()
        if column in DRIVER_COLUMNS:
            role = "FMS driver/licence field"
        elif column in VERIFICATION_HISTORY_COLUMNS:
            role = "FMS-stored LTA check information"
        else:
            role = "FMS-stored processing status"
        distinct = int(populated.nunique())
        example_set = ""
        if column in DATE_COLUMNS:
            parsed = populated.map(dates.parse_any).dropna()
            example_set = f"{min(parsed).isoformat()} to {max(parsed).isoformat()}" if len(parsed) else "No parseable dates"
        elif column in TIMESTAMP_COLUMNS:
            parsed = pd.to_datetime(populated, errors="coerce").dropna()
            example_set = f"{parsed.min().isoformat()} to {parsed.max().isoformat()}" if len(parsed) else "No parseable timestamps"
        elif column not in {"NRIC", "Name", "HOME_PHONE_N", "MOBILE1_N", "MOBILE2_N", "EMAIL"} and distinct <= 20:
            example_set = ", ".join(sorted(str(v) for v in populated.unique()))
        rows.append({"field": column, "role": role, "pandas_type": str(values.dtype),
                     "populated": int(values.notna().sum()), "missing": int(values.isna().sum()),
                     "missing_pct": round(values.isna().mean() * 100, 1) if len(values) else 0,
                     "distinct": distinct, "range_or_categories": example_set})
    return pd.DataFrame(rows)


def quality_summary(frame: pd.DataFrame) -> dict[str, int]:
    """Report findings without deleting or altering any records."""
    identifiers = frame["NRIC"]
    nonempty_ids = identifiers.dropna().map(nric.normalize)
    dob = frame["DOB"].map(dates.parse_any)
    expiry = frame["VL_Expiry_Date"].map(dates.parse_any)
    return {
        "records": len(frame),
        "missing_nric": int(identifiers.isna().sum()),
        "duplicate_normalised_nric_rows": int(nonempty_ids.duplicated(keep=False).sum()),
        "invalid_nric_by_shared_checker": int(sum(not nric.is_valid(value) for value in nonempty_ids)),
        "missing_dob": int(frame["DOB"].isna().sum()),
        "unparseable_nonblank_dob": int((frame["DOB"].notna() & dob.isna()).sum()),
        "missing_fms_expiry": int(frame["VL_Expiry_Date"].isna().sum()),
        "unparseable_nonblank_fms_expiry": int((frame["VL_Expiry_Date"].notna() & expiry.isna()).sum()),
    }


def write_profile(frame: pd.DataFrame, path: Path) -> None:
    """Write the DL-3 profiling deliverable, containing aggregate information only."""
    profile = profile_columns(frame)
    quality = quality_summary(frame)
    lines = [
        "# DL-3: driver data profile", "",
        "**Source:** `Data/CDG_VL_Report_500.xlsx`, sheet `Report_Data`.",
        "**Provenance:** Team-created synthetic FMS snapshot, dated 23 October 2026 in its Guide.",
        "**Original input:** The separate `drivers.xlsx` mentioned in the plan is not available locally; it has not been profiled or decrypted.",
        "**Schema provenance:** The user confirmed that all 23 report fields were provided by CDG as the FMS report schema. The group generated the row values.",
        "**Scope:** This profiles the supplied 500-row development substitute, not a real FMS export.", "",
        "## Source quality", "", "| Check | Count |", "|---|---:|",
    ]
    lines.extend(f"| {key} | {value} |" for key, value in quality.items())
    lines += ["", "The NRIC finding uses the team's shared checker. It is not proof of an issued identity or independent validation of that checker.",
              "No records are dropped or corrected during profiling. Source AGE is a snapshot value, not age today.", "",
              "## Column classification and completeness", "",
              "| Field | Role | Loaded type | Populated | Missing | Missing % | Distinct | Range or categorical values |",
              "|---|---|---|---:|---:|---:|---:|---|"]
    for row in profile.itertuples(index=False):
        cells = [row.field, row.role, row.pandas_type, row.populated, row.missing,
                 row.missing_pct, row.distinct, row.range_or_categories]
        lines.append("| " + " | ".join(str(cell).replace("|", "\\|").replace("\n", " ") for cell in cells) + " |")
    lines += ["", "## Separated views", "",
              "- `fms_records`: the complete 23-column FMS report, including stored LTA and processing fields.",
              "- `verification_history`: an optional view of NRIC and the FMS-stored LTA check fields.",
              "- `processing_history`: an optional view of NRIC and FMS-stored workflow/update fields.",
              "- The two history views are subsets of the same FMS snapshot, not separate external sources or newly obtained responses.",
              "- A future mock OneMotoring response must be created separately. Stored FMS fields alone do not demonstrate a fresh enquiry or the expected result of rerunning our pipeline.",
              "", "## Assumptions and missing data", "",
              "- A current FMS expiry may already reflect an earlier simulated successful update. The original pre-update expiry cannot be recovered from this snapshot.",
              "- The LTA enquiry timestamp is an attempted-enquiry time in the source dictionary. It must not automatically be treated as the portal's correct-as-at date.",
              "- No renewal-eligibility message is supplied. Do not infer eligibility from VALID status alone.",
              "- Field names follow the CDG schema. The synthetic status values and scenario frequencies are team-created, not independently verified ground truth.",
              "- Vehicle relationships, NOK details, medical history and approval/audit history are not supplied. They have not been invented.",
              "- This workbook has 500 drivers. The plan's 2,000-driver expansion and scenario quotas remain unimplemented.",
              "- Fixed historical expiry dates remain fixed when the dynamic worklist date advances.",
              "", "## DL-3 progress", "",
              "Completed here: profile the complete FMS report and identify its stored driver, verification and processing fields.",
              "Still pending: original drivers.xlsx profiling if provided; reproducible expanded population; fake FMS tables, client, approval-gated writes and update logs.",
              "No Databricks tables are created and no data is uploaded by this profiling step.", ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
