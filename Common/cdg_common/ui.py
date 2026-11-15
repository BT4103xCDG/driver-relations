"""Shared look for the officer apps (DR-10 and DR-13), so the same kind of screen looks and reads the same in both.

Styled after DR-13's Insights page. Streamlit and Altair are imported inside the functions: pipelines import cdg_common without them.

    page_header(eyebrow, title, subtitle)     the small caps line, the title and a SYNTHETIC POC badge
    kpi_cards([(label, number, note, tone)])  a row of up to four cards; tone is one of TONES
    bar_chart(frame, category, tone_column)   horizontal or vertical bars, one colour per row from its tone, value labels at the bar end
    line_chart(frame, x, y)                   one series over time, with a hover tooltip

Colours carry status, never series identity, and every coloured mark also has a text label. The four tones were checked with the
dataviz validator (light surface): adjacent pairs are distinguishable for colour-blind and full-colour readers.
"""
from __future__ import annotations

from html import escape
from typing import Iterable

import pandas as pd

TONES = {"info": "#3859a8", "good": "#13856c", "warning": "#c28616", "critical": "#b54a52", "neutral": "#a4b2c8"}
INK, MUTED, GRID = "#1d304c", "#64748b", "#eef1f6"

_CSS = """<style>
.cdg-cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin:16px 0 24px}
.cdg-card{background:#f7f9fc;border:1px solid #e4e9f0;border-radius:12px;padding:18px 20px}
.cdg-label{font-size:13px;font-weight:600;color:#52627a}.cdg-number{font-size:36px;line-height:1.25;font-weight:700;color:#1d304c;margin:6px 0}
.cdg-note{font-size:12px;color:#64748b}.cdg-eyebrow{font-size:11px;letter-spacing:1.7px;color:#637795;font-weight:700}
.cdg-title{font-size:28px;line-height:1.3;color:#1d304c;font-weight:700;margin:6px 0}
.cdg-subtitle{font-size:13px;color:#64748b}.cdg-badge{display:inline-block;background:#edf2fc;color:#3859a8;padding:5px 9px;border-radius:6px;
font-size:10px;font-weight:700;letter-spacing:.6px;margin-right:8px}
@media(max-width:850px){.cdg-cards{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>"""


def page_header(eyebrow: str, title: str, subtitle: str = "", badge: str = "SYNTHETIC POC") -> None:
    import streamlit as st
    st.html(_CSS + f'<div class="cdg-eyebrow">{escape(eyebrow)}</div><div class="cdg-title">{escape(title)}</div>'
            f'<div class="cdg-subtitle">{f"<span class=cdg-badge>{escape(badge)}</span>" if badge else ""}{escape(subtitle)}</div>')


def kpi_cards(items: Iterable[tuple[str, int | float | str, str, str]]) -> None:
    """items: (label, number, note, tone). The tone colours the card's top edge only; the number stays in ink."""
    import streamlit as st
    cards = "".join(
        f'<div class="cdg-card" style="border-top:3px solid {TONES.get(tone, TONES["info"])}"><div class="cdg-label">{escape(label)}</div>'
        f'<div class="cdg-number">{number:,}</div><div class="cdg-note">{escape(note)}</div></div>' if isinstance(number, (int, float)) else
        f'<div class="cdg-card" style="border-top:3px solid {TONES.get(tone, TONES["info"])}"><div class="cdg-label">{escape(label)}</div>'
        f'<div class="cdg-number">{escape(str(number))}</div><div class="cdg-note">{escape(note)}</div></div>'
        for label, number, note, tone in items)
    st.html(_CSS + f'<div class="cdg-cards">{cards}</div>')


def bar_chart(frame: pd.DataFrame, category: str, value: str = "Cases", tone: str = "tone", horizontal: bool = False,
              sort: list[str] | str | None = None, height: int = 280):
    """An Altair bar chart: one bar per row, coloured by its tone, with the value written at the end of the bar."""
    import altair as alt
    data = frame.assign(_colour=frame[tone].map(TONES).fillna(TONES["info"]))
    base = alt.Chart(data)
    colour = alt.Color("_colour:N", scale=None, legend=None)
    tooltip = [alt.Tooltip(f"{category}:N"), alt.Tooltip(f"{value}:Q")]
    axis_cat = alt.Axis(title=None, labelLimit=200, ticks=False, domain=False, labelAngle=0)
    axis_val = alt.Axis(title=None, tickMinStep=1, gridColor=GRID)
    if horizontal:
        bars = base.mark_bar(cornerRadiusEnd=4, size=18).encode(y=alt.Y(f"{category}:N", sort=sort, axis=axis_cat),
                                                                 x=alt.X(f"{value}:Q", axis=axis_val), color=colour, tooltip=tooltip)
        text = bars.mark_text(align="left", dx=6, fontSize=12).encode(text=f"{value}:Q", color=alt.value(INK))
    else:
        bars = base.mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4, size=34).encode(x=alt.X(f"{category}:N", sort=sort, axis=axis_cat),
                                                                                           y=alt.Y(f"{value}:Q", axis=axis_val), color=colour, tooltip=tooltip)
        text = bars.mark_text(dy=-9, fontSize=12).encode(text=f"{value}:Q", color=alt.value(INK))
    return (bars + text).properties(height=height).configure_view(stroke=None).configure_axis(labelColor=MUTED, labelFontSize=11)


def line_chart(frame: pd.DataFrame, x: str, y: str, height: int = 220):
    """One series over time: a 2px line, a point on hover with its value, a recessive grid."""
    import altair as alt
    hover = alt.selection_point(fields=[x], nearest=True, on="pointerover", empty=False)
    days = max(1, len(frame))
    ticks = {"interval": "day", "step": max(1, round(days / 10))}                  # one label per day (or every few days), never twice; dates are UTC
                                                                                      # so a viewer in any time zone sees the same day
    base = alt.Chart(frame).encode(x=alt.X(f"utcyearmonthdate({x}):T", axis=alt.Axis(title=None, gridColor=GRID, format="%d %b", tickCount=ticks)),
                                   y=alt.Y(f"{y}:Q", axis=alt.Axis(title=None, tickMinStep=1, gridColor=GRID)))
    line = base.mark_line(strokeWidth=2, color=TONES["info"])
    points = base.mark_point(size=70, filled=True, color=TONES["info"]).encode(
        opacity=alt.condition(hover, alt.value(1), alt.value(0)),
        tooltip=[alt.Tooltip(f"utcyearmonthdate({x}):T", title="Day", format="%d %b %Y"), alt.Tooltip(f"{y}:Q")]).add_params(hover)
    return (line + points).properties(height=height).configure_view(stroke=None).configure_axis(labelColor=MUTED, labelFontSize=11)
