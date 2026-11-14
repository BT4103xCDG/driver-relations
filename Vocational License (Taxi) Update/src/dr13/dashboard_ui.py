"""Presentation only for the saved-history insights dashboard."""
from datetime import date
from html import escape

import altair as alt
import pandas as pd
import streamlit as st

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

BLUE, GREEN, AMBER, RED = '#3859a8', '#13856c', '#c28616', '#c65558'


def overview_frames(cases: pd.DataFrame, today: date):
    opened = cases.loc[cases['lifecycle'] == 'OPEN'].copy()
    opened['Status'] = opened['current_outcome'].map(outcome)          # same wording as the other tabs
    statuses = counts(opened,'Status','Cases')
    statuses['Colour'] = statuses['Status'].map({outcome('PENDING_RENEWAL'):AMBER,
                                                 outcome('READY_FOR_OFFICER_REVIEW'):GREEN}).fillna(RED)
    periods = ['Past expiry','Today–7 days','8–14 days','15–30 days','31–60 days','Later']
    days = (pd.to_datetime(opened['cycle_expiry'])-pd.Timestamp(today)).dt.days
    buckets = pd.cut(days,[-float('inf'),-1,7,14,30,60,float('inf')],labels=periods)
    expiry = pd.DataFrame({'Period':periods,'Cases':[int((buckets==period).sum()) for period in periods],
                           'Colour':[RED,AMBER,BLUE,BLUE,BLUE,'#a4b2c8']})
    return opened,statuses,expiry


def _cards(items):
    cards=''.join(f'''<div class="dr13-card" style="border-top:3px solid {colour}">
        <div class="dr13-label">{escape(label)}</div><div class="dr13-number">{number:,}</div>
        <div class="dr13-note">{escape(note)}</div></div>''' for label,number,note,colour in items)
    st.html('''<style>
    .dr13-cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin:20px 0 24px}
    .dr13-card{background:#f7f9fc;border:1px solid #e4e9f0;border-radius:12px;padding:20px 22px}
    .dr13-label{font-size:13px;font-weight:600;color:#52627a}.dr13-number{font-size:38px;line-height:1.25;font-weight:700;color:#1d304c;margin:8px 0}
    .dr13-note{font-size:12px;color:#64748b}.dr13-eyebrow{font-size:11px;letter-spacing:1.7px;color:#637795;font-weight:700}
    .dr13-title{font-size:30px;line-height:1.3;color:#1d304c;font-weight:700;margin:6px 0}
    .dr13-subtitle{font-size:13px;color:#64748b}.dr13-badge{display:inline-block;background:#edf2fc;color:#3859a8;padding:5px 9px;border-radius:6px;font-size:10px;font-weight:700;letter-spacing:.6px;margin-right:8px}
    @media(max-width:850px){.dr13-cards{grid-template-columns:repeat(2,minmax(0,1fr))}}
    </style><div class="dr13-cards">'''+cards+'</div>')


def _bar(frame, category, *, sort, horizontal=False):
    base=alt.Chart(frame)
    color=alt.Color('Colour:N',scale=None,legend=None)
    if horizontal:
        bars=base.mark_bar(cornerRadiusEnd=5,size=18).encode(
            y=alt.Y(f'{category}:N',sort=sort,axis=alt.Axis(title=None,labelLimit=190,ticks=False,domain=False)),
            x=alt.X('Cases:Q',axis=alt.Axis(title=None,tickMinStep=1,gridColor='#eef1f6')),color=color,
            tooltip=[category,'Cases'])
        text=bars.mark_text(align='left',dx=6,color='#34445b',fontSize=12).encode(text='Cases:Q',color=alt.value('#34445b'))
    else:
        bars=base.mark_bar(cornerRadiusTopLeft=5,cornerRadiusTopRight=5,size=34).encode(
            x=alt.X(f'{category}:N',sort=sort,axis=alt.Axis(title=None,labelAngle=0,labelLimit=100,ticks=False,domain=False)),
            y=alt.Y('Cases:Q',axis=alt.Axis(title=None,tickMinStep=1,gridColor='#eef1f6')),color=color,
            tooltip=[category,'Cases'])
        text=bars.mark_text(dy=-9,color='#34445b',fontSize=12).encode(text='Cases:Q',color=alt.value('#34445b'))
    return (bars+text).properties(height=280).configure_view(stroke=None).configure_axis(labelColor='#64748b',labelFontSize=11)


def returns_by_route(returns: pd.DataFrame) -> pd.DataFrame:
    from .vehicle_returns import OVERDUE, P6, P7, P8
    routes = [P6, P7, P8, OVERDUE]
    colours = {P6: RED, P7: AMBER, P8: BLUE, OVERDUE: RED}
    return pd.DataFrame({'Route': routes, 'Cases': [int((returns['Route'] == route).sum()) for route in routes],
                         'Colour': [colours[route] for route in routes]})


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
            st.altair_chart(_bar(returns_by_route(returns), 'Route', sort=None, horizontal=True), width='stretch')


def render_insights(data: dict, today: date, entities):
    cases=data['cases']
    st.html('<div class="dr13-eyebrow">DR-13 / OPERATIONS OVERVIEW</div>'
            '<div class="dr13-title">Licence renewal insights</div>'
            '<div class="dr13-subtitle"><span class="dr13-badge">SYNTHETIC POC</span>'
            +escape(' · '.join(entities))+' · Saved history across all expiry windows</div>')
    if cases.empty:
        st.info('Run a worklist to start collecting dashboard data for these entities.')
        return
    opened,statuses,expiry=overview_frames(cases,today)
    pending=int((opened['current_outcome']=='PENDING_RENEWAL').sum())
    ready=int((opened['current_outcome']=='READY_FOR_OFFICER_REVIEW').sum())
    attention=len(opened)-pending-ready
    _cards([('Open cases',len(opened),'Saved renewal cycles',BLUE),
            (outcome('PENDING_RENEWAL'),pending,'Renewal still outstanding',AMBER),
            (outcome('READY_FOR_OFFICER_REVIEW'),ready,'Awaiting officer approval',GREEN),
            ('Needs attention',attention,'Exceptions and blocked checks',RED)])
    left,right=st.columns([1,1],gap='large')
    with left,st.container(border=True):
        st.markdown('**Where cases stand**')
        st.caption('Latest saved result for each open renewal cycle')
        if statuses.empty:
            st.info('No open cases.')
        else:
            st.altair_chart(_bar(statuses,'Status',sort='-x',horizontal=True),width='stretch')
    with right,st.container(border=True):
        st.markdown('**Expiry pressure**')
        st.caption(f'Open cycles relative to {today:%d %b %Y} · FMS expiry dates')
        st.altair_chart(_bar(expiry,'Period',sort=expiry['Period'].tolist()),width='stretch')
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
