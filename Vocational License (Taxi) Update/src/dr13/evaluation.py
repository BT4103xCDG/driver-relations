"""Read-only DR-13 decisions from FMS identity/dates and parsed portal statements."""
from dataclasses import dataclass
from datetime import date

from cdg_common.dates import parse_any
from .portal_parser import ParsedResponse


@dataclass(frozen=True)
class Evaluation:
    outcome: str
    reason: str
    next_action: str
    flags: tuple[str, ...]
    age_today: int | None
    age_at_expiry: int | None


def age_on(dob: date, when: date) -> int:
    return when.year - dob.year - ((when.month, when.day) < (dob.month, dob.day))


def evaluate_vl(driver: dict, response: ParsedResponse | None, run_date: date,
                *, enquiry_status: str = "RESPONSE_RECEIVED", medical_age: int = 65,
                exit_age: int = 75) -> Evaluation:
    """Evaluate the selected worklist only; never mutate records or authorise writes.

    Age at expiry uses the FMS expiry that selected this case, not the simulated
    portal's proposed later date. Also guard drivers already at the age limit.
    Independent flags preserve invalid/ineligible findings when age takes priority.
    """
    dob = parse_any(driver.get("DOB"))
    expiry = parse_any(driver.get("VL_Expiry_Date"))
    dob_valid = dob is not None and dob <= run_date
    current_age = age_on(dob, run_date) if dob_valid else None
    expiry_age = age_on(dob, expiry) if dob_valid and expiry is not None and expiry >= dob else None
    flags = []
    if expiry_age is not None and expiry_age >= medical_age:
        flags.append("MEDICAL_REQUIRED")
    if (current_age is not None and current_age >= exit_age) or (expiry_age is not None and expiry_age >= exit_age):
        flags.append("AGE_LIMIT_EXIT")
    tdvl = [] if response is None else [licence for licence in response.licences
        if "TDVL" in licence.licence_type.upper() or "TAXI DRIVER" in licence.licence_type.upper()]
    if any(licence.status.casefold() in {"expired", "suspended", "revoked"} for licence in tdvl):
        flags.append("VL_INVALID")
    if response is not None and response.eligibility == "Not eligible":
        flags.append("NOT_ELIGIBLE_RENEWAL")
    # Outstanding renewal requirements are flags only; they do not change the outcome.
    if response is not None:
        flags.extend(label for label, completed in (
            ("Medical Check", response.medical_check_completed),
            ("Assessment of Fitness to Drive", response.fitness_assessment_completed),
            ("MediSave", response.medisave_completed),
            ("Refresher Course", response.refresher_course_completed)) if completed is False)

    def result(outcome, reason, action):
        return Evaluation(outcome, reason, action, tuple(flags), current_age, expiry_age)

    # As-Is: a driver whose licence has expired must not drive, and the vehicle is returned urgently (P7).
    # This comes before every other result. Only a renewal found on OneMotoring (a valid TDVL with a later
    # expiry than FMS) keeps the driver on the renewal route, so a driver whose FMS record is merely
    # out of date is sent to officer review instead of losing the car.
    renewed = expiry is not None and any(licence.status.casefold() == "valid" and licence.expiry_date is not None
                                         and licence.expiry_date > expiry for licence in tdvl)
    if expiry is not None and expiry < run_date and not renewed:
        flags.append("EXPIRED_NOT_RENEWED")
        return result("EXPIRED_NOT_RENEWED",
                      f"TDVL expired on {expiry:%d %b %Y} and OneMotoring shows no renewal. The driver must not drive.",
                      "Urgent: tell the driver to stop driving and arrange the vehicle return today.")
    # An invalid licence means the vehicle comes back immediately, so it outranks an age exit,
    # whose return is only due on the last driving day.
    if "VL_INVALID" in flags:
        return result("VL_INVALID", "Portal reports the TDVL as expired, suspended or revoked.",
                      "Escalate to officer for immediate review.")
    if "AGE_LIMIT_EXIT" in flags:
        return result("AGE_LIMIT_EXIT", f"Driver is {exit_age} or older today or at the FMS expiry date.",
                      "Suppress renewal reminders; officer to review last driving day and exit arrangements.")
    if "NOT_ELIGIBLE_RENEWAL" in flags:
        return result("NOT_ELIGIBLE_RENEWAL", "Portal explicitly states the driver is not eligible for renewal.",
                      "Suppress renewal reminders; refer to officer for review.")
    if not dob_valid or expiry_age is None:
        return result("MANUAL_REVIEW", "DOB or FMS expiry is missing or inconsistent; age cannot be checked.",
                      "Correct the FMS inputs before a renewal decision.")
    if enquiry_status != "RESPONSE_RECEIVED" or response is None:
        return result("MANUAL_REVIEW", f"No usable portal response ({enquiry_status}).",
                      "Resolve the enquiry problem and recheck.")
    if response.issues or len(tdvl) != 1 or response.information_date != run_date:
        return result("MANUAL_REVIEW", "Response is incomplete, ambiguous, or not dated today.",
                      "Officer to inspect the response and obtain a current, complete result.")
    licence = tdvl[0]
    if licence.status.casefold() != "valid" or licence.expiry_date is None:
        return result("MANUAL_REVIEW", "TDVL status or expiry could not be used.", "Officer to verify the licence result.")
    if licence.expiry_date < run_date:
        return result("MANUAL_REVIEW", "Portal says Valid but its expiry date is in the past.", "Officer to resolve the conflicting result.")
    if licence.expiry_date > expiry:
        # A possible renewal carries no flags; officer review still applies its own medical check.
        return Evaluation("POSSIBLE_RENEWAL", "Portal says Valid and its expiry is later than FMS.",
                          "Queue the separate driving licence check and officer approval before any FMS update.",
                          (), current_age, expiry_age)
    if licence.expiry_date == expiry:
        return result("PENDING_RENEWAL", "Portal says Valid with the same expiry recorded in FMS.",
                      "Keep on the renewal worklist; apply the reminder schedule in a later step.")
    return result("MANUAL_REVIEW", "Portal expiry is earlier than the FMS expiry.",
                  "Officer to reconcile the two expiry dates.")
