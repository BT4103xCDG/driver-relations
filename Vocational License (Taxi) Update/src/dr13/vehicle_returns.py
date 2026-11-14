"""Vehicle returns: when a car has to come back (P6, P7, P8 in the As-Is), and recording that it did.

When a return is due, from the case's latest result:
  P6  invalid driving licence, or TDVL suspended / revoked   immediately
  P7  still not renewed (or not eligible) at the exit deadline   the RECOVERY offset in config.yml before expiry (D-1);
                                                                on a weekend or Singapore public holiday, the working
                                                                day before it (a Sunday or Monday expiry returns Friday)
  P8  age exit                                                 the last driving day: the earlier of the licence
                                                                expiry and the 75th birthday (the agreed day is a PoC stand-in)
  Overdue  the licence expired with no renewal                 already past
A case found renewed (ready for officer review) or needing a manual check has no return.

Recording a return (PoC scope: the return, resignation, refund and towing records are still TBC Q4; FMS is not changed):
  ops.cases / ops.case_events (shared with DR-10): a "dr13_vehicle_return" case, opened as RETURN_REQUIRED and moved to
      VEHICLE_RETURNED or HANDED_OVER, with the officer, date, route and note, as the audit trail.
  analytics/case_history.sqlite3: the renewal case is CLOSED, so it leaves Outstanding cases and the portal checks stop.
The audit is written first. If the closure is then interrupted, recording the same return again completes it.
"""
from datetime import date, timedelta
import hashlib
from typing import NamedTuple

from cdg_common.cases import CaseBook, StateMachine
from cdg_common.dates import default_holidays, is_working_day, parse_any
from .runtime import SingaporeClock, local_table_store
from .storage_access import connect_database

WORKFLOW = "dr13_vehicle_return"
OUTCOMES = {"VEHICLE_RETURNED": "Returned to depot", "HANDED_OVER": "Handed to another hirer / relief driver"}
MACHINE = StateMachine("RETURN_REQUIRED", {"RETURN_REQUIRED": set(OUTCOMES)}, terminal=set(OUTCOMES))

P6, P7, P8, OVERDUE = "P6 invalid licence", "P7 non-renewal", "P8 age exit", "Overdue: licence expired"
ROUTES = {"DL_INVALID": P6, "VL_INVALID": P6, "PENDING_RENEWAL": P7, "NOT_ELIGIBLE_RENEWAL": P7,
          "AGE_LIMIT_EXIT": P8, "EXPIRED_NOT_RENEWED": OVERDUE}
ACTIONS = {P6: "Licence invalid: arrange the vehicle return immediately.",
           P7: "Exit deadline reached: arrange the vehicle return, or hand over to another hirer / relief driver.",
           P8: "Last driving day reached: arrange the vehicle return, or hand over to another hirer / relief driver.",
           OVERDUE: "Urgent: tell the driver to stop driving and arrange the vehicle return today."}


class ReturnDue(NamedTuple):
    route: str
    due: date


def exit_deadline_days(config) -> int:
    if config is None:
        return 1
    steps = config.reminder_steps('dr13', config.get('dr13.reminder_profile') or 'default')
    return next((int(step['offset_days']) for step in steps if step['step'] == 'RECOVERY'), 1)


def exit_deadline(expiry: date, config=None) -> date:
    """The P7 return date: D-1, moved back to the last working day when it falls on a weekend or public holiday.

    Public holidays come from config (sg_public_holidays) when loaded, else the shared reference list."""
    due = expiry - timedelta(days=exit_deadline_days(config))
    holidays = (config.holidays() if config is not None else set()) or default_holidays()
    while not is_working_day(due, holidays):
        due -= timedelta(days=1)
    return due


def _birthday(dob: date, age: int) -> date:
    try:
        return dob.replace(year=dob.year + age)
    except ValueError:                                    # born on 29 February
        return date(dob.year + age, 2, 28)


def return_due(outcome: str, expiry, dob, run_date: date, config=None) -> ReturnDue | None:
    """The route and the date from which the vehicle has to come back, or None when no return is planned."""
    route = ROUTES.get(outcome)
    expiry, dob = parse_any(expiry), parse_any(dob)
    if route is None or expiry is None:
        return None
    if route == P6:
        return ReturnDue(route, run_date)
    if route == OVERDUE:
        return ReturnDue(route, expiry)
    if route == P7:
        return ReturnDue(route, exit_deadline(expiry, config))
    exit_age = int(config.threshold('dr13_exit_age', 75)) if config is not None else 75
    return ReturnDue(route, min(expiry, _birthday(dob, exit_age)) if dob else expiry)


def record_vehicle_return(data_root, case_id: str, returned_on, run_date: date, *, officer: str,
                          outcome: str = "VEHICLE_RETURNED", note: str = "", config=None) -> dict:
    officer, note = officer.strip(), note.strip()
    if not officer or officer.casefold() in {"system", "bot"}:
        raise ValueError("Enter the officer name")
    if outcome not in OUTCOMES:
        raise ValueError("Choose returned to depot, or handed to another hirer / relief driver")
    returned = parse_any(returned_on)
    if returned is None or returned > run_date:
        raise ValueError("The return date cannot be after today")
    database = data_root / "analytics" / "case_history.sqlite3"
    with connect_database(database) as history:
        row = history.execute("SELECT driver_id, cycle_expiry, current_outcome, lifecycle FROM cases WHERE case_id=?",
                              (case_id,)).fetchone()
    if row is None:
        raise ValueError("Renewal case not found")
    driver_id, cycle_expiry, current, lifecycle = row
    book = CaseBook(local_table_store(data_root), WORKFLOW, MACHINE, SingaporeClock())
    audit_id = "DR13-RET-" + hashlib.sha256(case_id.encode()).hexdigest()[:24]
    already = book.get(audit_id)
    if already is not None and already["status"] in OUTCOMES:
        if lifecycle == "OPEN":                                   # finish a closure that was interrupted
            _close(database, case_id)
        return {"status": "ALREADY_RECORDED", "audit_case_id": audit_id}
    if lifecycle != "OPEN":
        raise ValueError("This renewal case is already closed")
    from .clients import create_fms_client
    drivers = create_fms_client(data_root).list_drivers()
    match = drivers.loc[drivers["driver_id"] == driver_id]
    dob = match.iloc[0]["DOB"] if len(match) == 1 else None
    due = return_due(current, cycle_expiry, dob, run_date, config)
    if due is None:
        raise ValueError("No vehicle return is planned for this case")
    if due.due > run_date:
        raise ValueError(f"The return is not due until {due.due:%d %b %Y}")
    book.open_case(audit_id, driver_id, actor=officer, renewal_case_id=case_id, cycle_expiry=cycle_expiry, route=due.route)
    book.transition(audit_id, outcome, actor=officer, reason=note or OUTCOMES[outcome], event_type=outcome,
                    idem_key=f"returned:{audit_id}", returned_on=returned.isoformat(), assigned_officer=officer)
    book.flush()
    _close(database, case_id)
    return {"status": outcome, "audit_case_id": audit_id, "route": due.route}


def _close(database, case_id: str):
    with connect_database(database) as history:
        history.execute("UPDATE cases SET lifecycle='CLOSED' WHERE case_id=?", (case_id,))
