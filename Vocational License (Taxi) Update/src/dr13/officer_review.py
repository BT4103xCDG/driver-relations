"""Read-only preparation of officer review evidence; never approves or writes FMS."""
import pandas as pd
from cdg_common.dates import parse_any
from .evaluation import age_on


def medical_required(driver, config):
    """Follows age at FMS expiry, because possible renewals carry no evaluation flags."""
    dob,expiry=parse_any(driver.get('DOB')),parse_any(driver.get('VL_Expiry_Date'))
    return bool(dob and expiry and expiry>=dob and age_on(dob,expiry)>=int(config.threshold('dr13_medical_age')))


def build_review_cases(worklist, responses, tpp_responses, run_date, config):
    from .activity_steps import evaluate_combined_worklist
    combined = evaluate_combined_worklist(worklist, responses, tpp_responses, run_date, config)
    if combined.empty:
        return []
    drivers = worklist.set_index('driver_id').to_dict('index')
    om = {row['driver_id']:row for row in responses}
    tp = {row['driver_id']:row for row in tpp_responses}
    cases=[]
    for evaluation in combined.to_dict('records'):
        key=evaluation['driver_id']
        portal=om[key]['parsed']
        tdvl=[] if portal is None else [item for item in portal.licences
            if 'TDVL' in item.licence_type.upper() or 'TAXI DRIVER' in item.licence_type.upper()]
        licence=tdvl[0] if len(tdvl)==1 else None
        cases.append({**evaluation,'old_expiry':parse_any(drivers[key]['VL_Expiry_Date']),
            'new_expiry':licence.expiry_date if licence else None,
            'vl_status':licence.status if licence else 'Unknown',
            'dl_status':tp[key]['parsed'].status if tp[key]['parsed'] else 'Unknown',
            'classes':tp[key]['parsed'].classes if tp[key]['parsed'] else (),
            'eligibility':portal.eligibility if portal else 'Unknown',
            'medical_required':medical_required(drivers[key],config),
            'ready':evaluation['Combined result']=='READY_FOR_OFFICER_REVIEW',
            'onemotoring_html':om[key]['html'], 'tpp_html':tp[key]['html']})
    return cases
