"""Combine TDVL and TPP findings without granting approval or writing FMS."""
from dataclasses import dataclass
from datetime import date

from .evaluation import Evaluation
from .tpp_parser import ParsedTppResponse


@dataclass(frozen=True)
class CombinedEvaluation:
    outcome: str
    reason: str
    next_action: str
    dl_result: str
    flags: tuple[str, ...]


def evaluate_combined(vl: Evaluation, tpp: ParsedTppResponse | None, run_date: date,
                      *, enquiry_status: str, queried_on: date | None,
                      accepted_classes: tuple[str, ...] = ()) -> CombinedEvaluation:
    """Class policy is explicit project config; no inference from a sample class.

    A valid status and lifetime wording never override suspension, age, unknown
    class policy or incomplete evidence. READY_FOR_OFFICER_REVIEW is not approval.
    """
    flags = list(vl.flags)
    status = tpp.status.strip().casefold() if tpp and tpp.status else ""
    if status in {"suspended", "revoked", "disqualified", "expired", "invalid"}:
        dl_result = "DL_INVALID"
        dl_reason = f"TPP reports the driving licence as {tpp.status}."
    elif enquiry_status != "RESPONSE_RECEIVED" or tpp is None or queried_on != run_date:
        dl_result = "DL_MANUAL_REVIEW"
        dl_reason = "No complete TPP response from today's enquiry."
    elif tpp.issues or status != "valid" or tpp.validity_kind not in {"dated", "lifetime_conditional"}:
        dl_result = "DL_MANUAL_REVIEW"
        dl_reason = "TPP status, classes or validity is incomplete or unclear."
    elif tpp.validity_kind == "dated" and (tpp.expiry_date is None or tpp.expiry_date < run_date):
        dl_result = "DL_MANUAL_REVIEW"
        dl_reason = "TPP says Valid but the driving licence expiry is missing or in the past."
    elif not accepted_classes:
        dl_result = "DL_CLASS_REVIEW_REQUIRED"
        dl_reason = "TPP reports Valid, but the project's accepted licence classes have not been confirmed."
    elif not {value.strip().upper() for value in tpp.classes} & {value.strip().upper() for value in accepted_classes}:
        dl_result = "DL_CLASS_REVIEW_REQUIRED"
        dl_reason = "The reported classes do not match the configured project class policy."
    else:
        dl_result = "DL_VALID"
        dl_reason = "TPP status, validity and configured class checks pass."
    if dl_result != "DL_VALID":
        flags.append(dl_result)
    if vl.outcome == "EXPIRED_NOT_RENEWED":
        # An expired licence means the vehicle comes back, whatever the driving licence check says.
        outcome, reason, action = vl.outcome, vl.reason + " " + dl_reason, vl.next_action
    elif dl_result == "DL_INVALID":
        # An invalid driving licence means the vehicle comes back immediately, so it outranks an age exit,
        # whose return is only due on the last driving day.
        outcome, reason, action = "DL_INVALID", dl_reason + " " + vl.reason, "Urgent officer review; block FMS renewal approval."
    elif vl.outcome == "AGE_LIMIT_EXIT":
        outcome, reason, action = vl.outcome, vl.reason + " " + dl_reason, vl.next_action
    elif vl.outcome in {"NOT_ELIGIBLE_RENEWAL", "VL_INVALID", "MANUAL_REVIEW"}:
        outcome, reason, action = vl.outcome, vl.reason + " " + dl_reason, vl.next_action
    elif dl_result != "DL_VALID":
        outcome, reason, action = dl_result, dl_reason, "Resolve the driving licence check before FMS renewal approval."
    elif vl.outcome == "POSSIBLE_RENEWAL":
        outcome = "READY_FOR_OFFICER_REVIEW"
        reason = vl.reason + " " + dl_reason
        action = "Officer to inspect evidence and medical requirements before approving any FMS change."
    else:
        outcome, reason, action = vl.outcome, vl.reason + " " + dl_reason, vl.next_action
    return CombinedEvaluation(outcome, reason, action, dl_result, tuple(flags))
