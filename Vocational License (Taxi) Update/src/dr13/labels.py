"""Officer-facing wording for the codes the app works with. The codes stay in the data; screens show these labels."""

OUTCOMES = {
    'READY_FOR_OFFICER_REVIEW': 'Renewed: ready to approve',
    'PENDING_RENEWAL': 'Not renewed yet',
    'EXPIRED_NOT_RENEWED': 'Licence expired: return vehicle',
    'DL_INVALID': 'Driving licence invalid',
    'VL_INVALID': 'TDVL expired, suspended or revoked',
    'NOT_ELIGIBLE_RENEWAL': 'Not eligible to renew',
    'AGE_LIMIT_EXIT': 'Age exit (75)',
    'MANUAL_REVIEW': 'Manual review',
    'DL_MANUAL_REVIEW': 'Manual review: driving licence',
    'DL_CLASS_REVIEW_REQUIRED': 'Check licence class',
    'OFFICER_REJECTED': 'Rejected by officer',
    'POSSIBLE_RENEWAL': 'Renewal found',
}

DECISIONS = {'UPDATED': 'Approved: FMS updated', 'REJECTED': 'Rejected', 'PENDING': 'Approval not finished'}


def outcome(code) -> str:
    return OUTCOMES.get(code, code)
