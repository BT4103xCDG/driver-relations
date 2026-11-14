"""Reusable read-only activity steps for Streamlit and the standalone DR-13 notebooks."""
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from cdg_common.config import Config
from .clients import create_fms_client
from .fms_setup import ENTITIES
from .evaluation import evaluate_vl
from .portal_parser import parse_onemotoring_response
from . import portal_workflow
from cdg_common.buckets import days_to_expiry
from cdg_common.dates import parse_any


def prepare_fms_worklist(project_root: Path, run_date: date, days_ahead: int = 7,
                         entities=ENTITIES, *, data_root: Path | None = None):
    """Read FMS, select inclusive expiry window, sort and isolate missing dates."""
    if days_ahead < 0 or not entities:
        raise ValueError("Choose at least one entity and a non-negative expiry window.")
    from .runtime import resolve_data_root
    client = create_fms_client(data_root if data_root is not None else resolve_data_root(project_root))
    try:
        # One consistent FMS snapshot for every entity and expiry filter.
        records = client.list_drivers()
        from .sim_fms import normalise_entity
        selected_entities = {normalise_entity(value) for value in entities}
        records = records.loc[records["Entity"].astype("string").str.strip().str.upper()
                              .isin(selected_entities)].copy().reset_index(drop=True)
        expiry = records["VL_Expiry_Date"].map(parse_any)
        end_date = run_date + timedelta(days=days_ahead)
        in_window = expiry.map(lambda value: value is not None and run_date <= value <= end_date)
        # Drivers whose licence has already expired stay on the worklist while their renewal case is still open,
        # so the portals keep being checked for a late renewal instead of the case going quiet.
        overdue = _overdue_open(records, expiry, run_date, data_root)
        worklist = records.loc[in_window | overdue].copy()
    except KeyError as error:
        raise RuntimeError("Run Setup Simulated FMS.py first to create the local FMS tables.") from error
    worklist["DAYS_TO_EXPIRY"] = worklist["VL_Expiry_Date"].map(lambda value: days_to_expiry(value, run_date))
    worklist = worklist.sort_values(["DAYS_TO_EXPIRY", "Entity", "Name"], kind="stable")
    missing = records.loc[records["VL_Expiry_Date"].map(parse_any).isna()].copy()
    return records, worklist, missing


def _overdue_open(records: pd.DataFrame, expiry: pd.Series, run_date: date, data_root: Path | None) -> pd.Series:
    """Past-expiry drivers with an OPEN case for that same FMS expiry, i.e. drivers the workflow was already chasing.
    FMS drivers who expired long ago and were never part of this workflow are not pulled in."""
    none = pd.Series(False, index=records.index)
    if data_root is None:
        return none
    from .case_history import read_history
    cases, _ = read_history(Path(data_root) / "analytics" / "case_history.sqlite3")
    if cases.empty:
        return none
    open_cycles = set(zip(cases.loc[cases["lifecycle"] == "OPEN", "driver_id"], cases.loc[cases["lifecycle"] == "OPEN", "cycle_expiry"]))
    return pd.Series([value is not None and value < run_date and (driver_id, value.isoformat()) in open_cycles
                      for driver_id, value in zip(records["driver_id"], expiry)], index=records.index)


def retrieve_worklist(project_root: Path, run_date: date, days_ahead: int = 7,
                      entities=ENTITIES) -> pd.DataFrame:
    return prepare_fms_worklist(project_root, run_date, days_ahead, entities)[1]


def verify_worklist(worklist: pd.DataFrame, run_date: date, *, scenario_database: Path | None = None) -> list[dict]:
    """Return retrieval outcomes, raw HTML and parsed fields without evaluating."""
    if scenario_database is None:
        responses = portal_workflow.run_mock_enquiries(worklist, run_date)
    else:
        from .clients import create_onemotoring_demo_client
        from .demo_progression import scenario_settings, selected_scenario
        settings = scenario_settings(scenario_database)
        def factory(driver, day):
            return create_onemotoring_demo_client(driver, day, scenario=selected_scenario(driver, settings))
        responses = portal_workflow.run_mock_enquiries(worklist, run_date, client_factory=factory)
        driver_map = {driver['driver_id']: driver for driver in worklist.to_dict('records')}
        for row in responses:
            if row['html']:
                row['demo_scenario'] = selected_scenario(driver_map[row['driver_id']], settings)
    return [dict(row, parsed=parse_onemotoring_response(row["html"]) if row["html"] else None)
            for row in responses]


def verification_table(responses: list[dict]) -> pd.DataFrame:
    rows = []
    for row in responses:
        parsed = row["parsed"]
        for licence in (parsed.licences if parsed and parsed.licences else [None]):
            rows.append({"Driver": row["Name"], "Entity": row["Entity"],
                         "Enquiry outcome": row["enquiry_status"],
                         "Licence type": licence.licence_type if licence else None,
                         "Licence status": licence.status if licence else None,
                         "Portal expiry": licence.expiry_date if licence else None,
                         "Eligibility": parsed.eligibility if parsed else "Unknown",
                         "Information date": parsed.information_date if parsed else None,
                         "Parser issues": "; ".join(parsed.issues) if parsed else "No response"})
    return pd.DataFrame(rows)


def renewal_requirements_table(responses: list[dict], worklist: pd.DataFrame) -> pd.DataFrame:
    """Portal statements beside the FMS expiry, for display only."""
    def shown(value):
        return "Unknown" if value is None else "Yes" if value else "No"
    def shown_date(value):
        return f"{value:%d %b %Y}" if value else ""
    fms_expiry = worklist.set_index("driver_id")["VL_Expiry_Date"].map(parse_any).to_dict()
    rows = []
    for row in responses:
        parsed = row["parsed"]
        eligibility = parsed.eligibility if parsed else "Unknown"
        due = parsed.due_for_renewal if parsed else None
        tdvl = [] if parsed is None else [licence for licence in parsed.licences
            if "TDVL" in licence.licence_type.upper() or "TAXI DRIVER" in licence.licence_type.upper()]
        def completed(value):
            return shown(value) if due else ""  # Only applies to a driver who is due for renewal.
        rows.append({"Enquiry Date": shown_date(parsed.information_date if parsed else None),
                     "LTA_Expiry_Date": shown_date(tdvl[0].expiry_date if len(tdvl) == 1 else None),
                     "FMS_Expiry_Date": shown_date(fms_expiry.get(row["driver_id"])),
                     "is_Due_For_Renewal": shown(due),
                     "is_Eligible_For_Renewal": {"Eligible": "Yes", "Not eligible": "No"}.get(eligibility, "Unknown"),
                     "Medical_Check_Completed": completed(parsed.medical_check_completed if parsed else None),
                     "Assessment_of_Fitness_to_Drive_Completed": completed(parsed.fitness_assessment_completed if parsed else None),
                     "MediSave_Completed": completed(parsed.medisave_completed if parsed else None),
                     "Refresher Course_Completed": completed(parsed.refresher_course_completed if parsed else None)})
    return pd.DataFrame(rows)


def evaluate_worklist(worklist: pd.DataFrame, responses: list[dict], run_date: date,
                      config: Config) -> pd.DataFrame:
    drivers = {row["driver_id"]: row for row in worklist.to_dict("records")}
    response_ids = [row["driver_id"] for row in responses]
    if not worklist["driver_id"].is_unique or len(set(response_ids)) != len(response_ids) or set(response_ids) != set(drivers):
        raise ValueError("Each selected driver must have exactly one enquiry result.")
    rows = []
    for row in responses:
        driver = drivers[row["driver_id"]]
        result = evaluate_vl(driver, row["parsed"], run_date, enquiry_status=row["enquiry_status"],
                             medical_age=int(config.threshold("dr13_medical_age")),
                             exit_age=int(config.threshold("dr13_exit_age")))
        rows.append({"driver_id": row["driver_id"], "Driver": row["Name"], "Entity": row["Entity"],
                     "FMS expiry": driver["VL_Expiry_Date"], "Age today": result.age_today,
                     "Age at FMS expiry": result.age_at_expiry, "Result": result.outcome,
                     "Flags": ", ".join(result.flags), "Reason": result.reason,
                     "Next action": result.next_action})
    return pd.DataFrame(rows)


def check_tpp_worklist(worklist: pd.DataFrame, run_date: date, client_factory=None) -> list[dict]:
    """One TPP result per shared worklist driver; retrieval separate from parsing.

    queried_on is our enquiry date, not a portal information date (none was supplied).
    Missing identity and per-driver failures remain visible. No approval or FMS writes.
    """
    from cdg_common.adapters import PortalUnavailable, PortalBlocked
    from .clients import create_tpp_demo_client
    from .tpp_parser import parse_tpp_response
    if not worklist["driver_id"].is_unique:
        raise ValueError("The TPP worklist contains duplicate driver IDs")
    factory = client_factory or create_tpp_demo_client
    results = []
    for driver in worklist.to_dict("records"):
        row = {"driver_id": driver["driver_id"], "Name": driver["Name"], "Entity": driver["Entity"],
               "enquiry_status": "", "html": None, "parsed": None, "queried_on": run_date}
        dob = parse_any(driver.get("DOB"))
        identifier = driver.get("NRIC")
        if dob is None:
            row["enquiry_status"] = "MISSING_DOB"
        elif identifier is None or pd.isna(identifier) or not str(identifier).strip():
            row["enquiry_status"] = "MISSING_IDENTIFIER"
        else:
            try:
                response = factory(driver, run_date).lookup_dl(str(identifier), dob.isoformat())
                if response is None:
                    row["enquiry_status"] = "NO_RECORD"
                else:
                    row["html"] = response["html"]
                    row["parsed"] = parse_tpp_response(response["html"])
                    row["enquiry_status"] = "RESPONSE_RECEIVED"
            except PortalBlocked:
                row["enquiry_status"] = "PORTAL_BLOCKED"
            except PortalUnavailable:
                row["enquiry_status"] = "PORTAL_UNAVAILABLE"
        results.append(row)
    return results


def tpp_table(responses: list[dict]) -> pd.DataFrame:
    return pd.DataFrame([{
        "Driver": row["Name"], "Entity": row["Entity"], "Enquiry outcome": row["enquiry_status"],
        "Driving licence status": row["parsed"].status if row["parsed"] else "Unknown",
        "Classes": ", ".join(row["parsed"].classes) if row["parsed"] else "Unknown",
        "Validity": row["parsed"].validity_text if row["parsed"] else "Unknown",
        "Parser issues": "; ".join(row["parsed"].issues) if row["parsed"] else "No response",
    } for row in responses])


def evaluate_combined_worklist(worklist: pd.DataFrame, responses: list[dict],
                               tpp_responses: list[dict], run_date: date, config: Config) -> pd.DataFrame:
    """Join both portal results strictly by driver_id, never by display name/order."""
    from .combined_evaluation import evaluate_combined
    drivers = {row["driver_id"]: row for row in worklist.to_dict("records")}
    if not worklist["driver_id"].is_unique:
        raise ValueError("Duplicate worklist driver IDs")
    indexes = []
    for batch in (responses, tpp_responses):
        index = {row["driver_id"]: row for row in batch}
        if len(index) != len(batch) or set(index) != set(drivers):
            raise ValueError("Each selected driver must have exactly one result from each portal.")
        indexes.append(index)
    accepted = config.get("dr13.accepted_dl_classes") or []
    if not isinstance(accepted, (list, tuple)):
        raise ValueError("Accepted driving licence classes must be a list.")
    rows = []
    for key, driver in drivers.items():
        om, tpp = indexes[0][key], indexes[1][key]
        vl = evaluate_vl(driver, om["parsed"], run_date, enquiry_status=om["enquiry_status"],
                         medical_age=int(config.threshold("dr13_medical_age")),
                         exit_age=int(config.threshold("dr13_exit_age")))
        result = evaluate_combined(vl, tpp["parsed"], run_date, enquiry_status=tpp["enquiry_status"],
                                   queried_on=tpp.get("queried_on"), accepted_classes=tuple(accepted))
        rows.append({"driver_id": key, "Driver": driver["Name"], "Entity": driver["Entity"],
                     "TDVL result": vl.outcome, "Driving licence result": result.dl_result,
                     "Combined result": result.outcome, "Reason": result.reason,
                     "Next action": result.next_action, "Flags": ", ".join(result.flags)})
    return pd.DataFrame(rows)


def reminder_preview(worklist: pd.DataFrame, combined: pd.DataFrame, run_date: date,
                     config: Config) -> pd.DataFrame:
    from .reminders import build_reminder_preview
    return build_reminder_preview(worklist, combined, run_date, config)


def send_simulated_reminders(worklist: pd.DataFrame, combined: pd.DataFrame, run_date: date,
                             config: Config, database: Path, *, demo_driver_id: str | None = None) -> dict:
    """Rebuild eligibility; send the first-SMS plans that are due (today or catch-up, before the call stage).

    Duplicate key binds driver + licence expiry + reminder step, so schedule or
    template edits cannot silently send another first reminder for the same cycle.
    """
    import json
    from .mock_moobicast import MockMoobicastGateway
    plans = reminder_preview(worklist, combined, run_date, config)
    if plans.empty:
        return {"due": 0, "new": 0, "already_recorded": 0}
    from .reminders import DUE_TIMINGS
    due = plans.loc[(plans["Preview result"] == "Reminder candidate") & plans["Schedule timing"].isin(DUE_TIMINGS)]
    if demo_driver_id is not None:
        due = plans.loc[(plans["Preview result"] == "Reminder candidate") &
                        (plans["driver_id"] == demo_driver_id)]
        if len(due) != 1:
            raise ValueError("Select an eligible reminder candidate for the demo send")
    drivers = worklist.set_index("driver_id").to_dict("index")
    gateway = MockMoobicastGateway(database, demo_override=demo_driver_id is not None)
    before = {message.sms_id for message in gateway.all_messages()}
    items = [(str(drivers[row["driver_id"]]["MOBILE1_N"]), row["Message preview"],
              json.dumps({"driver_id": row["driver_id"], "expiry": row["FMS expiry"].isoformat(),
                          "step": "SMS_BULK_1"}, sort_keys=True)) for row in due.to_dict("records")]
    ids = gateway.bulk_send(items)
    new = len(set(ids) - before)
    return {"due": len(due), "new": new, "already_recorded": len(due) - new}


def run_automatic_steps(worklist: pd.DataFrame, combined: pd.DataFrame, run_date: date,
                        config: Config, data_root: Path) -> dict:
    """The steps that run without an officer, on every app run (a scheduled weekly job could call this too).

    Today: send every due first SMS (D-60, with catch-up). Safe to repeat: a driver gets the first SMS once per
    licence cycle. Officer steps (calls, relief / NOK contact, approvals, vehicle returns) are not run here."""
    if worklist.empty:
        return {"first_sms": {"due": 0, "new": 0, "already_recorded": 0}}
    return {"first_sms": send_simulated_reminders(worklist, combined, run_date, config,
                                                  data_root / "moobicast" / "messages.sqlite3")}


def simulated_message_history(database: Path, records: pd.DataFrame) -> pd.DataFrame:
    """Display saved outcomes across expiry-window filters, with masked numbers."""
    import json
    from .mock_moobicast import MockMoobicastGateway
    drivers = records.set_index("driver_id").to_dict("index")
    rows = []
    for message in MockMoobicastGateway(database).all_messages():
        metadata = json.loads(message.tag)
        driver = drivers.get(metadata["driver_id"])
        if driver is None:
            continue
        rows.append({"Driver": driver["Name"], "Entity": driver["Entity"],
                     "Licence expiry": metadata["expiry"], "Step": metadata["step"],
                     "Recipient": "****" + message.to[-4:], "Message": message.text,
                     "Simulated send time": message.sent_ts, "Outcome": message.status})
    return pd.DataFrame(rows)


def persist_workflow_history(database: Path, worklist: pd.DataFrame, responses: list[dict],
                             tpp_responses: list[dict], combined: pd.DataFrame,
                             run_date: date, config: Config) -> int:
    """Shared persistence entry point; separate analytics history, never FMS write-back."""
    from .case_history import save_observations
    policy = {"accepted_dl_classes": config.get("dr13.accepted_dl_classes"),
              "exit_age": config.threshold("dr13_exit_age"),
              "medical_age": config.threshold("dr13_medical_age")}
    return save_observations(database, worklist, responses, tpp_responses, combined, run_date, policy)


def followup_plan(worklist: pd.DataFrame, combined: pd.DataFrame, run_date: date,
                   config: Config) -> pd.DataFrame:
    from .followups import plan_followups
    return plan_followups(worklist, combined, run_date, config)


def record_followup_outcome(database: Path, worklist: pd.DataFrame, combined: pd.DataFrame,
                            run_date: date, config: Config, plan_id: str, officer: str,
                            outcome: str, note: str) -> bool:
    """Rebuild eligible plans before accepting an officer-entered outcome."""
    from .followup_history import record_outcome
    plans = followup_plan(worklist, combined, run_date, config)
    return record_outcome(database, plans, plan_id, run_date, officer, outcome, note)


def outstanding_worklist(data_root: Path, records: pd.DataFrame, run_date: date,
                          days_ahead: int = 7, entities=ENTITIES, config: Config | None = None) -> pd.DataFrame:
    from .outstanding import outstanding_cases
    return outstanding_cases(data_root, records, run_date, days_ahead, entities, config)


def insights_data(data_root: Path, entities=ENTITIES, run_date: date | None = None, config: Config | None = None) -> dict:
    from .insights import dashboard_data
    return dashboard_data(data_root, entities, run_date, config)


def officer_review_cases(worklist: pd.DataFrame, responses: list[dict], tpp_responses: list[dict],
                         run_date: date, config: Config) -> list[dict]:
    from .officer_review import build_review_cases
    return build_review_cases(worklist, responses, tpp_responses, run_date, config)


def saved_fms_record(data_root: Path, driver_id: str) -> tuple[dict, pd.DataFrame]:
    """Read back the current stored FMS record and its local update journal."""
    from .runtime import local_table_store
    from .fms_updates import UPDATE_LOG, LOG_COLUMNS
    from .fms_setup import read_fms_report
    store = local_table_store(data_root)
    report = read_fms_report(store)
    matching = report.loc[report['driver_id'] == driver_id]
    if len(matching) != 1:
        raise ValueError('Driver not found in the saved FMS')
    record = matching.iloc[0].to_dict()
    audit = store.read(UPDATE_LOG, default=pd.DataFrame(columns=LOG_COLUMNS))
    audit = audit.loc[audit['driver_id'] == driver_id].sort_values('attempted_at', ascending=False)
    return record, audit
