"""Officer review screen backed by the shared local decision service."""
import pandas as pd
import streamlit as st


def render_officer_review(cases, *, on_decision=None):
    st.subheader('Officer review')
    st.caption('Selected FMS worklist only. Simulated evidence is re-evaluated using the shared rules. '
               'Approval updates the simulated FMS and closes the renewal case. Rejection records a reason without changing FMS.')
    ready=[case for case in cases if case['ready']]
    blocked=[case for case in cases if not case['ready']]
    st.write(f'**{len(ready)} ready for officer review · {len(blocked)} blocked or routed elsewhere**')
    if blocked:
        with st.expander('Why other cases are not ready'):
            st.dataframe(pd.DataFrame([{k:case[k] for k in ['Driver','Entity','Combined result','Reason']} for case in blocked]),
                         hide_index=True,width='stretch')
    if not ready:
        st.info('No cases are ready in this worklist. Try a wider expiry window, or inspect the combined evaluation.')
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
        {'Check':'Combined result','Finding':case['Combined result']},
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
    officer = st.text_input('Officer name',key=f'review_officer_{driver_id}')
    note = st.text_area('Review notes',key=f'review_notes_{driver_id}')
    approve,reject=st.columns(2)
    with approve:
        approved=st.button('Approve and update simulated FMS',key='approve_review',
            disabled=not (on_decision and evidence_confirmed and medical_confirmed and officer.strip() and note.strip()))
    with reject:
        rejected=st.button('Reject proposed update',key='reject_review',
            disabled=not (on_decision and officer.strip() and note.strip()))
    if approved or rejected:
        on_decision(case, 'APPROVE' if approved else 'REJECT', officer, note, evidence_confirmed, medical_confirmed)
    st.caption('Approval is an explicit PoC decision. A medical confirmation is a simulated officer assertion, not validation of a medical record. '
               'Repeated submissions do not repeat a completed update.')
