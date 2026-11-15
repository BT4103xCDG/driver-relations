"""Officer review: approve or reject a renewal found on OneMotoring. Backed by the shared local decision service."""
import pandas as pd
import streamlit as st

from .labels import outcome


def render_officer_review(cases, *, on_decision=None):
    ready=[case for case in cases if case['ready']]
    blocked=[case for case in cases if not case['ready']]
    st.subheader(f'Renewals to approve ({len(ready)})')
    st.caption('Drivers whose renewed licence was found on OneMotoring, with a valid driving licence. '
               'Approving updates the licence expiry in FMS and closes the case. Rejecting keeps FMS unchanged.')
    if blocked:
        with st.expander(f'Not ready to approve ({len(blocked)})'):
            st.caption('These drivers are handled elsewhere, for example reminders, calls or a vehicle return in Outstanding cases.')
            st.dataframe(pd.DataFrame([{'Driver':case['Driver'],'Entity':case['Entity'],'Result':outcome(case['Combined result']),
                                        'Why':case['Reason']} for case in blocked]),hide_index=True,width='stretch')
    if not ready:
        st.info('Nothing to approve in this worklist. Try a longer "Expiring within" period in the sidebar.')
        return

    by_id={case['driver_id']:case for case in ready}
    driver_id=st.selectbox('Case to review',list(by_id),key='officer_review_driver',
                          format_func=lambda key:f"{by_id[key]['Driver']} ({by_id[key]['Entity']})")
    case=by_id[driver_id]
    st.write('**Proposed expiry change**')
    old,new=st.columns(2)
    old.metric('Currently recorded in FMS',case['old_expiry'].strftime('%d %b %Y'))
    new.metric('Reported by OneMotoring',case['new_expiry'].strftime('%d %b %Y'))
    st.dataframe(pd.DataFrame([
        {'Check':'TDVL status','Finding':case['vl_status']},
        {'Check':'Renewal eligibility','Finding':case['eligibility']},
        {'Check':'Driving licence status','Finding':case['dl_status']},
        {'Check':'Driving licence classes','Finding':', '.join(case['classes'])},
        {'Check':'Combined result','Finding':outcome(case['Combined result'])},
    ]),hide_index=True,width='stretch')
    st.caption(case['Reason'])
    left,right=st.columns(2)
    with left,st.expander('OneMotoring evidence',expanded=True):
        st.html(case['onemotoring_html'])
    with right,st.expander('Traffic Police evidence',expanded=True):
        st.html(case['tpp_html'])
    st.write('**Officer review checklist**')
    medical_confirmed = not case['medical_required']
    if case['medical_required']:
        st.warning('Medical review flag: check the applicable requirements. The PoC has no medical record and cannot determine whether an examination is overdue.')
        medical_confirmed = st.checkbox('I have reviewed the simulated medical requirements for this case',key=f'medical_review_{driver_id}')
    evidence_confirmed = st.checkbox('I have compared the old and new expiry dates and inspected both portal responses',key=f'evidence_review_{driver_id}')
    officer = st.text_input('Officer name',key='review_officer')
    note = st.text_area('Review notes',key=f'review_notes_{driver_id}')
    approve,reject=st.columns(2)
    with approve:
        approved=st.button('Approve and update simulated FMS',key='approve_review',
            disabled=not (on_decision and evidence_confirmed and medical_confirmed and officer.strip() and note.strip()))
    with reject:
        rejected=st.button('Reject proposed update',key='reject_review',
            disabled=not (on_decision and officer.strip() and note.strip()))
    if not (evidence_confirmed and medical_confirmed and officer.strip() and note.strip()):
        st.caption('Approve needs the checklist ticked, an officer name and review notes. Reject needs an officer name and review notes.')
    if approved or rejected:
        on_decision(case, 'APPROVE' if approved else 'REJECT', officer, note, evidence_confirmed, medical_confirmed)


def render_decision_history(decisions: pd.DataFrame, names: dict):
    """Past approvals and rejections, newest first, in officer wording."""
    from .labels import DECISIONS
    with st.expander(f'Decision history ({len(decisions)})'):
        if decisions.empty:
            st.caption('No decisions recorded yet.')
            return
        shown=decisions.sort_values('recorded_at',ascending=False)
        st.dataframe(pd.DataFrame({'Driver':shown['driver_id'].map(names).fillna(shown['driver_id']),
            'Decision':shown['status'].map(DECISIONS).fillna(shown['status']),
            'Old expiry':shown['old_expiry'],'New expiry':shown['new_expiry'],'Officer':shown['officer'],
            'Notes':shown['note'],'Recorded at':shown['recorded_at'].str[:16].str.replace('T',' ')}),
            hide_index=True,width='stretch')
