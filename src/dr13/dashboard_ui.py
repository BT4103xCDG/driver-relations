"""Presentation only for the saved-history insights dashboard."""
from datetime import date
from html import escape

import altair as alt
import pandas as pd
import streamlit as st

from .insights import counts

BLUE, GREEN, AMBER, RED = '#3859a8', '#13856c', '#c28616', '#c65558'


def overview_frames(cases: pd.DataFrame, today: date):
    opened = cases.loc[cases['lifecycle'] == 'OPEN'].copy()
    labels = {'PENDING_RENEWAL':'Pending renewal', 'READY_FOR_OFFICER_REVIEW':'Ready for review',
              'AGE_LIMIT_EXIT':'Age-limit review', 'NOT_ELIGIBLE_RENEWAL':'Not eligible',
              'VL_INVALID':'Invalid TDVL', 'DL_INVALID':'Invalid driving licence',
              'DL_MANUAL_REVIEW':'Driving licence review', 'MANUAL_REVIEW':'Manual review',
              'DL_CLASS_REVIEW_REQUIRED':'Licence class review', 'OFFICER_REJECTED':'Officer rejected'}
    opened['Status'] = opened['current_outcome'].map(labels).fillna('Other review')
    statuses = counts(opened,'Status','Cases')
    statuses['Colour'] = statuses['Status'].map({'Pending renewal':AMBER,'Ready for review':GREEN}).fillna(RED)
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
            ('Pending renewal',pending,'Renewal still outstanding',AMBER),
            ('Ready for review',ready,'Awaiting officer review',GREEN),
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
        a,b=st.columns(2)
        a.metric('Scheduled simulation',scheduled)
        b.metric('Demo override',demo)
        st.caption('Both are simulated. Demo sends are kept separate from schedule adherence.')
    with right,st.container(border=True):
        st.markdown('**Officer follow-ups**')
        a,b=st.columns(2)
        a.metric('Recorded entries',len(followups))
        b.metric('Renewal claims',0 if followups.empty else int((followups['outcome']=='Driver says renewed').sum()))
        st.caption('Entries can include repeated attempts. A renewal claim still requires verification.')
    detected=int(cases['renewal_first_observed_on'].notna().sum())
    st.caption(f"{len(data['drivers'])} observed drivers · {len(cases)} saved renewal cycles · "
               f"{detected} cycles with an extended expiry detected · Latest saved check: {cases['last_observed_on'].max()}")
    with st.expander('Driver profile and follow-up breakdown'):
        a,b,c=st.columns(3)
        a.dataframe(counts(data['drivers'],'Age band','Drivers'),hide_index=True,width='stretch')
        b.dataframe(counts(data['drivers'],'Driver type','Drivers'),hide_index=True,width='stretch')
        c.dataframe(counts(followups,'outcome','Entries'),hide_index=True,width='stretch')
    with st.expander('Exception flags and portal outcomes'):
        a,b,c=st.columns(3)
        a.dataframe(data['exceptions'],hide_index=True,width='stretch')
        b.dataframe(counts(cases,'OneMotoring outcome','Cycles'),hide_index=True,width='stretch')
        c.dataframe(counts(cases,'TPP outcome','Cycles'),hide_index=True,width='stretch')
        st.caption('Flags can overlap. Medical flags indicate review, not a confirmed overdue examination.')
    with st.expander('Data scope and source records'):
        st.write('Synthetic observations only; these are not findings about actual CDG drivers. The dashboard covers saved cases, '
                 'not the complete source population. Latest results may need rechecking. Driver profiles count each driver once; '
                 'case figures count renewal cycles. Observed extended expiries do not establish renewal dates, approval, '
                 'or reminder effectiveness. Time saved and causal impact have not been measured.')
        summary=cases[['case_id','entity','cycle_expiry','current_outcome','first_observed_on','last_observed_on','renewal_first_observed_on']]
        st.dataframe(summary,hide_index=True,width='stretch')
        st.download_button('Download case summary',summary.to_csv(index=False),'dr13_case_summary.csv','text/csv',key='insights_download')
