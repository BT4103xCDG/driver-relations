"""Presentation only for the saved-history insights dashboard. Cards, charts and expiry periods are the shared ones in
Common/ (cdg_common.ui, cdg_common.buckets), so DR-13's and DR-10's dashboards look and compare the same."""
from datetime import date

import pandas as pd
import streamlit as st

from cdg_common import ui
from cdg_common.buckets import LABEL_ORDER, bucket_series

from .insights import counts
from .labels import outcome

ENQUIRY = {'RESPONSE_RECEIVED': 'Response received', 'NO_RECORD': 'No record', 'MISSING_DOB': 'No date of birth in FMS',
           'MISSING_IDENTIFIER': 'No NRIC in FMS', 'PORTAL_UNAVAILABLE': 'Portal unavailable', 'PORTAL_BLOCKED': 'Portal needs a human step',
           'INVALID_LOOKUP_INPUT': 'Lookup details unusable'}


def plain(values):
    """FMS codes in plain words: HIRER -> Hirer, PENDING_EXIT -> Pending exit."""
    return values.astype('string').str.replace('_', ' ').str.capitalize()


def flag_label(flag: str) -> str:
    return 'Medical review' if flag == 'MEDICAL_REQUIRED' else outcome(flag) if flag.isupper() else flag


def readable_time(value) -> str:
    stamp = pd.to_datetime(str(value)[:19], errors='coerce')
    if pd.isna(stamp):
        return str(value)
    return stamp.strftime('%d %b %Y %H:%M') if len(str(value)) > 10 else stamp.strftime('%d %b %Y')

# The same wording and tones as DR-10's dashboard (dr10/app/dashboard.py), so the expiry charts read the same.
BUCKET_LABELS = {'EXPIRED': 'Expired', '0-1': '0–1 days', '2-7': '2–7 days', '8-14': '8–14 days', '15-30': '15–30 days',
                 '31-60': '31–60 days', '>60': 'Over 60 days'}
BUCKET_TONES = {'EXPIRED': 'critical', '0-1': 'warning', '2-7': 'warning', '>60': 'neutral'}


def overview_frames(cases: pd.DataFrame, today: date):
    opened = cases.loc[cases['lifecycle'] == 'OPEN'].copy()
    opened['Status'] = opened['current_outcome'].map(outcome)          # same wording as the other tabs
    statuses = counts(opened,'Status','Cases')
    statuses['tone'] = statuses['Status'].map({outcome('PENDING_RENEWAL'):'warning',
                                               outcome('READY_FOR_OFFICER_REVIEW'):'good'}).fillna('critical')
    buckets = bucket_series(opened['cycle_expiry'], today)['bucket'].value_counts()   # the shared periods (cdg_common.buckets)
    expiry = pd.DataFrame({'Period':[BUCKET_LABELS[b] for b in LABEL_ORDER],'Cases':[int(buckets.get(b,0)) for b in LABEL_ORDER],
                           'tone':[BUCKET_TONES.get(b,'info') for b in LABEL_ORDER]})
    return opened,statuses,expiry


def returns_by_route(returns: pd.DataFrame) -> pd.DataFrame:
    from .vehicle_returns import OVERDUE, P6, P7, P8
    routes = [P6, P7, P8, OVERDUE]
    tones = {P6: 'critical', P7: 'warning', P8: 'info', OVERDUE: 'critical'}
    return pd.DataFrame({'Route': routes, 'Cases': [int((returns['Route'] == route).sum()) for route in routes],
                         'tone': [tones[route] for route in routes]})


def render_returns(data: dict):
    """P6, P7, P8: vehicles that came back, or went to another hirer / relief driver."""
    from .vehicle_returns import OUTCOMES
    returns = data['returns']
    st.markdown('### Vehicle returns')
    left, right = st.columns([1, 1], gap='large')
    with left, st.container(border=True):
        st.markdown('**Returns recorded**')
        a, b = st.columns(2)
        a.metric('Returned to depot', int((returns['Outcome'] == OUTCOMES['VEHICLE_RETURNED']).sum()))
        b.metric('Handed over', int((returns['Outcome'] == OUTCOMES['HANDED_OVER']).sum()),
                 help='Handed to another hirer or relief driver')
        a, b = st.columns(2)
        a.metric('Still due', data['returns_due'], help='Open cases with a vehicle return due today or earlier')
        b.metric('Of which overdue', data['returns_overdue'], help='The licence has already expired')
        st.caption('Recorded in Outstanding cases. Still due uses the same rule as Outstanding cases.')
    with right, st.container(border=True):
        st.markdown('**By route**')
        st.caption('Recorded returns: P6 invalid licence, P7 non-renewal, P8 age exit, or overdue')
        if returns.empty:
            st.info('No vehicle returns recorded yet.')
        else:
            st.altair_chart(ui.bar_chart(returns_by_route(returns), 'Route', horizontal=True), width='stretch')


def render_insights(data: dict, today: date, entities):
    cases=data['cases']
    ui.page_header('DR-13 / OPERATIONS OVERVIEW', 'Licence renewal insights',
                   ' · '.join(entities)+' · Saved history across all expiry windows')
    if cases.empty:
        st.info('Run a worklist to start collecting dashboard data for these entities.')
        return
    opened,statuses,expiry=overview_frames(cases,today)
    pending=int((opened['current_outcome']=='PENDING_RENEWAL').sum())
    ready=int((opened['current_outcome']=='READY_FOR_OFFICER_REVIEW').sum())
    attention=len(opened)-pending-ready
    ui.kpi_cards([('Open cases',len(opened),'Saved renewal cycles','info'),
                  (outcome('PENDING_RENEWAL'),pending,'Renewal still outstanding','warning'),
                  (outcome('READY_FOR_OFFICER_REVIEW'),ready,'Awaiting officer approval','good'),
                  ('Needs attention',attention,'Exceptions and blocked checks','critical')])
    left,right=st.columns([1,1],gap='large')
    with left,st.container(border=True):
        st.markdown('**Where cases stand**')
        st.caption('Latest saved result for each open renewal cycle')
        if statuses.empty:
            st.info('No open cases.')
        else:
            st.altair_chart(ui.bar_chart(statuses,'Status',sort='-x',horizontal=True),width='stretch')
    with right,st.container(border=True):
        st.markdown('**Expiry pressure**')
        st.caption(f'Open cycles by days to expiry on {today:%d %b %Y} · the same periods as DR-10')
        st.altair_chart(ui.bar_chart(expiry,'Period',sort=expiry['Period'].tolist()),width='stretch')
    st.markdown('### Follow-up activity')
    sms,followups=data['sms'],data['followups']
    scheduled=0 if sms.empty else int((sms['Send type']=='Scheduled simulation').sum())
    demo=0 if sms.empty else int((sms['Send type']=='Demo override').sum())
    left,right=st.columns([1,1],gap='large')
    with left,st.container(border=True):
        st.markdown('**Messages recorded**')
        st.metric('First SMS sent',scheduled)
        st.caption('Simulated Moobicast messages, sent automatically.'
                   +(f' {demo} earlier demo sends are not counted.' if demo else ''))
    with right,st.container(border=True):
        st.markdown('**Officer follow-ups**')
        a,b=st.columns(2)
        a.metric('Recorded entries',len(followups))
        b.metric('Renewal claims',0 if followups.empty else int((followups['outcome']=='Driver says renewed').sum()))
        st.caption('Entries can include repeated attempts. A renewal claim still requires verification.')
    render_returns(data)
    detected=int(cases['renewal_first_observed_on'].notna().sum())
    st.caption(f"{len(data['drivers'])} observed drivers · {len(cases)} saved renewal cycles · "
               f"{detected} cycles with an extended expiry detected · Latest check: {readable_time(cases['last_observed_on'].max())}")
    with st.expander('Driver profile and follow-up breakdown'):
        a,b,c=st.columns(3)
        a.dataframe(counts(data['drivers'],'Age band','Drivers'),hide_index=True,width='stretch')
        b.dataframe(counts(data['drivers'].assign(**{'Driver type':plain(data['drivers']['Driver type'])}),'Driver type','Drivers'),
                    hide_index=True,width='stretch')
        c.dataframe(counts(followups,'outcome','Entries'),hide_index=True,width='stretch')
    with st.expander('Exception flags and portal outcomes'):
        a,b,c=st.columns(3)
        exceptions=data['exceptions'].assign(Flag=data['exceptions']['Flag'].map(flag_label))
        a.dataframe(exceptions.groupby('Flag',as_index=False)['Cases'].sum().sort_values('Cases',ascending=False),hide_index=True,width='stretch')
        for column,place in (('OneMotoring outcome',b),('TPP outcome',c)):
            place.dataframe(counts(cases.assign(**{column:cases[column].map(ENQUIRY).fillna(cases[column])}),column,'Cycles'),
                            hide_index=True,width='stretch')
        st.caption('Flags can overlap. Medical flags indicate review, not a confirmed overdue examination.')
