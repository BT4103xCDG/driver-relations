"""The Emails page: every email between the department and the drivers, filterable and clickable (logic in dr10_sim/emails.py).

    filters           dates, direction, type, outcome, search, attachments only, manual review only
    All emails        one row per email with its date and time: click a row to open it
    Conversations     one row per case: click a row to open the whole thread
    opened email      the email, its attachments (preview, download, the five checks) and the whole conversation of its case, in date order
"""
import os
from pathlib import Path

import pandas as pd
import streamlit as st

from dr10.context import build_context
from dr10_sim import emails

ARROW = {emails.OUT: "🏢 → 🚗", emails.IN: "🚗 → 🏢"}

st.set_page_config(page_title="DR-10 emails", layout="wide")
st.title("Email exchange")
ctx = build_context(root=st.session_state.get("cdg_root") or os.environ["CDG_DATA_ROOT"],
                    run_date=st.session_state.get("cdg_run_date") or os.environ.get("CDG_RUN_DATE"))
mail = emails.exchange(ctx)
if mail.empty:
    st.info("No emails yet.")
    st.stop()
statuses = {c["case_id"]: c["status"] for c in ctx.casebook().all()}
convs = emails.conversations(mail, statuses)

m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("Emails to drivers", int((mail["direction"] == emails.OUT).sum()))
m2.metric("Emails from drivers", int((mail["direction"] == emails.IN).sum()))
m3.metric("Conversations", len(convs))
m4.metric("Awaiting a driver reply", int(convs["awaiting driver"].sum()))
m5.metric("Need manual review", int(mail["needs_review"].sum()))
st.caption("Incoming mail appears once the daily run has read it (the next simulated day).")
with st.expander("Emails per day"):
    st.bar_chart(emails.daily_volume(mail))

# ---- filters --------------------------------------------------------------------------------------------------------------------------------
with st.container(border=True):
    first, last = pd.Timestamp(mail["day"].min()).date(), pd.Timestamp(mail["day"].max()).date()
    f1, f2, f3, f4 = st.columns([2, 2, 3, 3])
    dates = f1.date_input("Dates", (first, last), min_value=first, max_value=last, key="mf_dates")
    directions = f2.multiselect("Direction", [emails.OUT, emails.IN], key="mf_dir")
    kinds = f3.multiselect("Type", sorted(mail["kind"].unique()), key="mf_kind")
    outcomes = f4.multiselect("Outcome (driver documents)", sorted(mail["outcome"].dropna().str.split(" ").str[0].unique()), key="mf_out")
    g1, g2, g3 = st.columns([4, 2, 2])
    text = g1.text_input("Search vehicle, case, address or subject", key="mf_text")
    with_att = g2.toggle("With attachment", key="mf_att")
    review = g3.toggle("Needs manual review", key="mf_review")
start, end = (dates + (None,))[:2] if isinstance(dates, tuple) else (dates, None)
shown = emails.filter_emails(mail, start, end, directions, kinds, outcomes, text, with_att, review)


# ---- the opened email ----------------------------------------------------------------------------------------------------------------------
def attachment_panel(att: dict, key: str) -> None:
    outcome = att["outcome"] + (f" · {att['reason']}" if att.get("reason") else "")
    st.markdown(f"📎 **{att['filename']}** → `{outcome}`")
    if att.get("summary"):
        st.caption(att["summary"])
    path = att.get("file_uri")
    if path and Path(path).exists():
        st.download_button("Download the original file", Path(path).read_bytes(), file_name=att["filename"], mime=att.get("mime") or None,
                           key=f"dl_{key}")
        png = emails.preview_file(path)
        if png:
            st.image(png)
        else:
            st.warning("No preview (the file is locked or unreadable): download it to look.")
    else:
        st.caption("Not stored (a duplicate, a signature image or noise).")
    checks = emails.checks_for(ctx, att["doc_key"])
    if not checks.empty:
        st.dataframe(checks.assign(status=checks["status"].map({"PASS": "✅", "FAIL": "❌", "SKIPPED": "➖"})), hide_index=True, width="stretch")


def message(row, selected: bool) -> None:
    out = row["direction"] == emails.OUT
    with st.chat_message("assistant" if out else "user", avatar="🏢" if out else "🚗"):
        st.markdown(f"{'**▶ opened** · ' if selected else ''}`{row['day']} {row['time']}` · {ARROW[row['direction']]} · *{row['kind']}*  \n"
                    f"**{row['subject']}**  \n{row['address']}")
        st.text(row["body"])
        for n, att in enumerate(row["attachments"]):
            with st.expander(f"📎 {att['filename']} → {att['outcome']}" + (f" ({att['reason']})" if att.get("reason") else ""), expanded=False):
                attachment_panel(att, f"t_{row['email_id']}_{n}")


def open_email(row) -> None:
    case = row["case_id"]
    left, right = st.columns([3, 2], gap="large")
    with left:
        status = statuses.get(case, "no case")
        st.subheader(f"Conversation · {case or 'not matched to a case'}")
        todo = ("  \n⚠️ Not matched to a case: link it on Officer review → Unmatched mail." if not case else
                "  \n⚠️ Needs manual review: open the case on Officer review → Today's work.") if row["needs_review"] else ""
        st.caption(f"Case status: **{status}** · driver {row['address']}{todo}")
        thread = mail[mail["case_id"] == case] if case else mail[mail["email_id"] == row["email_id"]]
        for _, r in thread.iterrows():
            message(r, r["email_id"] == row["email_id"])
    with right:
        st.subheader("Attachments of the opened email")
        if not row["attachments"]:
            st.caption("This email has no attachment.")
        for n, att in enumerate(row["attachments"]):
            with st.container(border=True):
                attachment_panel(att, f"s_{row['email_id']}_{n}")


# ---- the two lists -------------------------------------------------------------------------------------------------------------------------
tab_all, tab_conv = st.tabs([f"All emails ({len(shown)})", "Conversations"])
with tab_all:
    table = shown.assign(direction=shown["direction"].map(ARROW), review=shown["needs_review"].map({True: "⚠️", False: ""}))[
        ["day", "time", "direction", "vehicle", "kind", "subject", "attachment", "outcome", "review"]]
    st.caption("Click a row to open the email and its conversation.")
    picked = st.dataframe(table.rename(columns={"day": "date"}), hide_index=True, width="stretch", height=360, on_select="rerun",
                          selection_mode="single-row", key="mail_table")
    if picked.selection.rows:
        open_email(shown.iloc[picked.selection.rows[0]])
with tab_conv:
    cases = convs[convs["case_id"].isin(shown["case_id"])]
    st.caption("Click a row to open the conversation.")
    picked_case = st.dataframe(cases, hide_index=True, width="stretch", height=360, on_select="rerun", selection_mode="single-row", key="conv_table")
    if picked_case.selection.rows:
        case = cases.iloc[picked_case.selection.rows[0]]["case_id"]
        open_email(mail[mail["case_id"] == case].iloc[-1])
