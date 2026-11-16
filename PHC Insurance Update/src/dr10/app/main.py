"""DR-10 officer review app (Databricks App / Streamlit). Run with:  streamlit run main.py

Configuration through environment variables: CDG_DATA_ROOT (simulated world), CDG_RUN_DATE, CDG_OFFICER (default officer id).
The app is a thin shell: all behaviour lives in dr10.app.service so it can be tested without a browser.
"""
from __future__ import annotations

import os
import sys
from datetime import timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

_HERE = Path(__file__).resolve()
for candidate in (_HERE.parents[2], _HERE.parents[4] / "Common"):          # .../src and .../Shared/Common when run from a checkout
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from cdg_common import ui                                                    # noqa: E402
from cdg_common.buckets import DISPLAY_NAME, LABEL_ORDER                     # noqa: E402
from dr10.app import dashboard, reporting                                   # noqa: E402
from dr10.app.service import QUEUE_STATES, ReviewService                    # noqa: E402
from dr10.actions.main import APPROVABLE, ActionError                    # noqa: E402
from cdg_common.config import Config                                         # noqa: E402
from cdg_common.env import on_databricks                                      # noqa: E402
from dr10.context import build_context                                      # noqa: E402
from dr10.ingestion import reminders                                        # noqa: E402
from dr10.paths import CONFIG_FILE                                           # noqa: E402

ICON = {"PASS": "✅", "FAIL": "❌", "SKIPPED": "➖"}


def _day(iso) -> str:
    try:
        return pd.Timestamp(iso).strftime("%d %b %Y")
    except (TypeError, ValueError):
        return str(iso)


def approved_message(result: dict) -> str:
    """The approve action's result, as a sentence for the officer."""
    text = "Approved.  \n"
    period = f"{_day(result['start'])} to {_day(result['end'])}"
    if result["interim"]:
        text += (f"FMS updated with the cover note for {result['case_id']}, valid {period}. "
                "The case stays open until the driver sends the certificate of insurance.")
    else:
        text += f"FMS updated for {result['case_id']}: insured {period}. The case is closed."
    text += (" The driver was emailed a confirmation." if result["notified"].get("email")
             else " The driver has no email on record, so no confirmation was sent: call them if needed.")
    if result.get("reassociated"):
        text += " The vehicle is associated with the driver again in FMS."
    if result["corrections"]:
        text += f" {result['corrections']} edited field(s) saved as corrections."
    return text


def deassociated_message(result: dict) -> str:
    """The de-associate action's result, as a sentence for the officer."""
    text = f"De-associated {result['deassociated']} vehicle(s) from FMS."
    if result["logged_in"]:
        text += f" {result['logged_in']} driver(s) are still logged into the Driver App: added to the call list."
    if result["failed"]:
        text += f" {len(result['failed'])} refused: not due for removal."
    return text


def routed_message(counts: dict) -> str:
    """route_pending's counts, as a sentence."""
    if not counts.get("routed"):
        return "No document was waiting to be checked."
    parts = [f"{counts[key]} {label}" for key, label in (("AUTO_VERIFIED", "auto verified"), ("NEEDS_REVIEW", "need review"),
             ("RESUBMISSION_REQUESTED", "sent back to the driver"), ("UNMATCHED", "still unmatched")) if counts.get(key)]
    return f"{counts['routed']} document(s) checked: " + ", ".join(parts) + "."

CFG = Config.load(extra_dirs=[CONFIG_FILE])                                  # the app section of config.yml: title, layout, default officer, defaults
st.set_page_config(page_title=CFG.get("app.page_title", "DR-10 PHC insurance review"), layout=CFG.get("app.layout", "wide"))


@st.dialog("Edit reminder draft")
def _edit_reminder_dialog():
    draft = st.session_state["edit_reminder"]
    st.caption("Edit the recipient and driver details as needed, and update the subject or message.")
    with st.form(f"edit_reminder_{draft['draft_id']}"):
        email = st.text_input("To", value=draft["email_to"], key=f"reminder_to_{draft['draft_id']}")
        name = st.text_input("Driver name", value=draft["driver_name"], key=f"reminder_name_{draft['draft_id']}")
        vehicle = st.text_input("VEH_REGN", value=draft["vehicle"], key=f"reminder_vehicle_{draft['draft_id']}")
        expiry = st.text_input("Insurance expiry date", value=draft["expiry"], key=f"reminder_expiry_{draft['draft_id']}")
        subject = st.text_input("Subject", value=draft["subject"], key=f"reminder_subject_{draft['draft_id']}")
        body = st.text_area("Message", value=draft["body"], height=260, key=f"reminder_body_{draft['draft_id']}")
        submitted = st.form_submit_button("Save changes", type="primary")
    if submitted:
        updated = svc.update_reminder_draft(draft["draft_id"], {
            "email_to": email, "driver_name": name, "vehicle": vehicle,
            "expiry": expiry, "subject": subject, "body": body,
        })
        if updated["issues"]:
            st.session_state["reminder_feedback"] = (
                "Changes saved, but these issues still need attention.", "warning")
        else:
            st.session_state["reminder_feedback"] = ("Reminder draft updated.", "success")
        st.session_state.pop("edit_reminder", None)
        st.rerun()


@st.cache_resource
def get_context(root: str | None, run_date: str | None):
    ctx = build_context(root=root, run_date=run_date)
    if on_databricks() or os.environ.get("DATABRICKS_WAREHOUSE_ID"):     # the mock FMS is a local SQLite file: rebuild it for this app instance (instant if it exists)
        from dr10.synthesise_mock_data.main import load_mock_fms
        load_mock_fms(ctx)                       # only the FMS records: the cases come from the jobs, never from the app
    return ctx


ctx = get_context(os.environ.get("CDG_DATA_ROOT"), os.environ.get("CDG_RUN_DATE"))
officer_id = st.sidebar.text_input("Officer id", os.environ.get("CDG_OFFICER", CFG.get("app.default_officer", "officer.demo")), key="officer")
svc = ReviewService(ctx, officer_id)
for note in svc.health():                                                    # waiting documents, paused model, approvals to finish
    st.warning(note)
st.sidebar.caption(f"Run date {ctx.run_date}")
counts = svc.counts()
for status in QUEUE_STATES:
    st.sidebar.metric(status.replace("_", " ").title(), counts.get(status, 0))
if st.sidebar.button("Refresh reporting tables", key="refresh"):
    reporting.refresh(ctx)
    st.sidebar.success("Page Refreshed")

tab_queue, tab_case, tab_reminders, tab_dash, tab_unmatched = st.tabs(["Queue", "Case review", "Reminders", "Dashboard", "Unmatched mail"])

# ------------------------------------------------------------------------------------------------------------------------------ queue
with tab_queue:
    if "queue_feedback" in st.session_state:                       # set by a bulk action just before the page reloaded
        st.success(st.session_state.pop("queue_feedback"))
    c1, c2, c3, c4 = st.columns(4)
    statuses = c1.multiselect("Status", list(QUEUE_STATES), default=[s for s in QUEUE_STATES if s not in CFG.get("app.queue_hidden_by_default", [])], key="f_status",
                              format_func=dashboard.status_label)
    bucket = c2.selectbox(DISPLAY_NAME, ["", *LABEL_ORDER], key="f_bucket") or None
    reason = c3.selectbox("Reason", [""] + sorted(ctx.config.reasons()), key="f_reason") or None
    text = c4.text_input("Vehicle or driver", key="f_text") or None
    queue = svc.queue(statuses, bucket, None, reason, text)
    st.dataframe(queue.assign(status=queue["status"].map(dashboard.status_label)), hide_index=True, width="stretch")
    auto_ids = queue.loc[queue["status"] == "AUTO_VERIFIED", "case_id"].tolist()
    st.markdown(f"**{len(auto_ids)} auto-verified cases** can be approved together.")
    chosen = st.multiselect("Cases to bulk-approve", auto_ids, default=auto_ids, key="bulk_ids")
    if st.button(f"Bulk approve {len(chosen)} cases", key="bulk_approve", disabled=not chosen):
        result = svc.bulk_approve(chosen)
        st.session_state["queue_feedback"] = f"Approved {result['approved']} cases" + (f"; {len(result['failed'])} refused" if result["failed"] else "")
        st.rerun()
    every = svc.queue(list(QUEUE_STATES))                          # due vehicles in every status, whatever the filters above show
    due_ids = every.loc[every["FMS"] == "due for removal", "case_id"].tolist()
    st.markdown(f"**{len(due_ids)} vehicles** have expired insurance and no cover note: they can be removed from FMS together.")
    chosen_due = st.multiselect("Vehicles to de-associate from FMS", due_ids, default=due_ids, key="deassoc_ids")
    if st.button(f"Bulk de-associate {len(chosen_due)} vehicles", key="bulk_deassociate", disabled=not chosen_due):
        st.session_state["queue_feedback"] = deassociated_message(svc.bulk_deassociate(chosen_due))
        st.rerun()

# --------------------------------------------------------------------------------------------------------------------------- case review
with tab_case:
    case_choice = st.selectbox("Open a case", [""] + queue["case_id"].tolist(), key="case_choice")
    case_id = case_choice or ""
    if not case_id:
        st.info("Choose a case from the Queue page's filtered cases.")
    else:
        d = svc.detail(case_id)
        left, right = st.columns([1, 1])
        with left:
            png = svc.preview(case_id)
            if png:
                st.image(png, caption=d.case["attrs"].get("doc_key", ""), width="stretch")
            else:
                st.warning("No document on file for this case.")
        with right:
            st.subheader(f"{d.case['subject_key']} · {d.report_row['DRV_NM']}")
            st.caption(f"{d.case['status']} · {d.case['bucket']} days to expiry · insurance expiry this case is for: {d.case['expiry_date']} · "
                       f"FMS insurance expiry now: {d.fms_policy and d.fms_policy.get('INS_EXPIRY')} (moves on when a renewal is approved)")
            assignment = d.case["attrs"].get("fms_assignment")
            if assignment == "DUE":
                st.warning("Insurance expired and there is no cover note: the vehicle is due to be de-associated from the driver in FMS.")
                if st.button("De-associate from FMS", key=f"deassociate_{case_id}"):
                    st.success(deassociated_message(svc.bulk_deassociate([case_id])))
            elif assignment == "DEASSOCIATED":
                st.info(f"Insurance expired: the vehicle was de-associated from the driver in FMS on {_day(d.case['attrs'].get('deassociated_at'))}. "
                        "Approving a valid renewal associates it again.")
            elif assignment == "HELD":
                st.info(f"Insurance expired, but the driver sent a cover note valid until {_day(d.case['attrs'].get('cover_until'))}, "
                        "so FMS keeps the vehicle with the driver until then.")
            elif assignment == "PENDING_LOGOUT":
                st.warning("Insurance expired, but the driver is still logged into the Driver App, so FMS cannot de-associate the vehicle yet. "
                           "Call the driver and ask them to log out.")
                if st.button("Driver has logged out", key=f"logged_out_{case_id}"):
                    if svc.driver_logged_out(case_id) == "DEASSOCIATED":
                        st.success("Vehicle de-associated from the driver in FMS.")
                    else:
                        st.error("Error: FMS still shows the driver logged in. The vehicle is not de-associated yet.")
            if d.reading:
                r = d.reading
                st.caption(f"Read by {r['engine']} (OCR confidence {r['ocr_conf']:.0%}) · classified {r['doc_type']}" + (f" · flags: {', '.join(r['flags'])}" if r['flags'] else "")
                           + (f" · {r['note']}" if r['note'] else ""))
            h1, h2, h3 = st.columns(3)
            h1.metric("Hard checks failed", d.hard_failed)
            h2.metric("Soft checks failed", d.soft_failed)
            h3.metric("Checks passed", int((d.rules["status"] == "PASS").sum()) if not d.rules.empty else 0)
            if d.summary and (d.hard_failed or d.soft_failed):
                st.error(d.summary)
            elif d.summary:
                st.success(d.summary)
            edits = {}
            for f in d.fields:
                seen = {True: "found in the document", False: "NOT found literally in the document", None: "not extracted"}[f.grounded]
                st.markdown(f"**{f.label}** · {seen}")
                if f.editable_key:
                    new = st.text_input(f.label, value="" if f.value is None else str(f.value), key=f"edit_{case_id}_{f.editable_key}", label_visibility="collapsed")
                    if new != ("" if f.value is None else str(f.value)):
                        edits[f.editable_key] = new or None
                else:
                    st.code(str(f.value))
            if d.reading.get("markdown"):
                with st.expander("What the OCR read (the markdown the LLM was shown)"):
                    st.code(d.reading["markdown"], language="markdown")
            if not d.rules.empty:
                st.markdown("**Checks, in order**")
                st.dataframe(d.rules.assign(status=d.rules["status"].map(ICON), reason=d.rules["reason"].fillna("")).rename(
                    columns={"rule_id": "#", "name": "check", "status": "result", "detail": "why"}), hide_index=True, width="stretch")
            a, b, c = st.columns(3)
            approvable = d.case["status"] in APPROVABLE
            if a.button("Approve" if not edits else "Edit & approve", key="approve", type="primary", disabled=not approvable,
                        help=None if approvable else "Only a case with a document that is auto-verified or needs review can be approved."):
                try:
                    st.success(approved_message(svc.approve(case_id, edits or None)))
                except ActionError as err:
                    st.error("Error: " + str(err).replace("\n", "  \n"))
            hard = [code for code, entry in ctx.config.reasons().items() if entry["severity"] == "hard"]
            picked = b.multiselect("Reasons for resubmission", hard, key="resub_reasons")
            if b.button("Request resubmission", key="resubmit", disabled=not picked):
                try:
                    svc.request_resubmission(case_id, picked)
                    st.success("Driver has been asked for a new document")
                except ActionError as err:
                    st.error("Error: " + str(err).replace("\n", "  \n"))
            if c.button("Escalate to call list", key="escalate"):
                svc.escalate(case_id)
                st.success("Added to the call list")
        st.markdown("**History**")
        st.dataframe(d.history, hide_index=True, width="stretch")

# ---------------------------------------------------------------------------------------------------------------------------------- unmatched
with tab_unmatched:
    un = svc.unmatched()
    st.dataframe(un, hide_index=True, width="stretch")
    if not un.empty:
        doc = st.selectbox("Document", un["doc_key"].tolist(), key="un_doc")
        target = st.selectbox("Belongs to case", svc.queue(["NEW", "REMINDED", "ESCALATED", "RESUBMISSION_REQUESTED", "INTERIM_COVER"])["case_id"].tolist(), key="un_case")
        if st.button("Link and process", key="un_link"):
            st.success(f"Linked {doc} to {target}. " + routed_message(svc.link_unmatched(doc, target)))

# --------------------------------------------------------------------------------------------------------------------------------- dashboard
with tab_dash:
    tables = {name: ctx.store.read(table, default=pd.DataFrame()) for name, table in dashboard.TABLES.items()}
    view = dashboard.overview(tables, ctx.run_date.isoformat())
    ui.page_header("DR-10 / OPERATIONS OVERVIEW", "Insurance renewal overview", f"Private-hire car insurance · run date {ctx.run_date:%d %b %Y}")
    ui.kpi_cards(view["cards"])
    left, right = st.columns(2, gap="large")
    with left, st.container(border=True):
        st.markdown("**Where cases stand**")
        st.caption("Open cases by status")
        if view["statuses"].empty:
            st.info("No open cases.")
        else:
            st.altair_chart(ui.bar_chart(view["statuses"], "Status", horizontal=True, sort="-x"), width="stretch")
    with right, st.container(border=True):
        st.markdown("**Expiry pressure**")
        st.caption(f"Open cases by days to insurance expiry, as of {ctx.run_date:%d %b %Y}")
        st.altair_chart(ui.bar_chart(view["expiry"], "Period", sort=view["expiry"]["Period"].tolist()), width="stretch")

    st.markdown("### Follow-up activity")
    for column, (label, number) in zip(st.columns(len(view["followups"])), view["followups"].items()):
        column.metric(label, number)
    st.markdown("### Performance")
    for column, (label, number) in zip(st.columns(3), view["performance"].items()):
        column.metric(label, number if number is not None else "–")
    with st.container(border=True):
        st.markdown("**Backlog: open cases per day**")
        if view["backlog"].empty:
            st.caption("Fills in as the daily run records each day.")
        else:
            st.altair_chart(ui.line_chart(view["backlog"], "snapshot_date", "open_cases"), width="stretch")

    with st.expander("Open cases by status and expiry (table)"):
        g1, g2 = st.columns(2)
        group_by = g1.radio("Group by", dashboard.GROUP_OPTIONS, index=dashboard.GROUP_OPTIONS.index(CFG.get("app.dashboard.default_group_by", DISPLAY_NAME)), horizontal=True, key="dash_group")
        sort_by = g2.radio("Sort by", dashboard.SORT_OPTIONS, index=dashboard.SORT_OPTIONS.index(CFG.get("app.dashboard.default_sort_by", DISPLAY_NAME)), horizontal=True, key="dash_sort")
        if tables["gold"].empty:
            st.info("No cases yet.")
        else:
            grouped = dashboard.open_cases_view(tables["gold"], group_by, sort_by)
            if "status" in grouped:
                grouped = grouped.assign(status=grouped["status"].map(dashboard.status_label))
            st.dataframe(grouped, hide_index=True, width="stretch")
    with st.expander("Every dashboard tile (each one is a SQL view, see dashboard.py)"):
        for tile in dashboard.TILES:
            if tile.name == "open_by_bucket":                  # shown grouped and sorted above
                continue
            st.markdown(f"**{tile.title}**")
            try:
                result = dashboard.run_pandas(tile, tables, ctx.run_date.isoformat())
            except Exception as err:                       # noqa: BLE001  (a tile whose table is not built yet must not break the page)
                st.info(f"not available yet: {type(err).__name__}")
                continue
            st.dataframe(result, hide_index=True, width="stretch")
    with st.expander("Data scope"):
        st.write("Synthetic data only: these are not findings about real CDG drivers. Figures cover the cases the pipeline has opened, "
                 "as of the run date. The SLA counts days from the first document received to the FMS update.")
        if not tables["gold"].empty:
            summary = tables["gold"][["case_id", "VEH_REGN", "status", "INS_EXPIRY", "days_to_expiry", "bucket"]]
            st.download_button("Download case summary", summary.to_csv(index=False), "dr10_case_summary.csv", "text/csv", key="dash_download")

# ------------------------------------------------------------------------------------------------------------------------------ reminders
with tab_reminders:
    def automatic_reminders_changed():
        enabled = st.session_state["automatic_reminders_toggle"]
        result = svc.set_automatic_reminders(enabled)
        if not enabled:
            st.session_state["reminder_feedback"] = ("Automatic reminders turned off.", "success")
            return
        if result is None:
            return
        message = (f"Sent {result['sent']} reminder(s); skipped {result['skipped_issues']} with issues "
                   f"and {result['skipped_ineligible']} no longer eligible.")
        outcome = "warning" if result["skipped_issues"] or result["failed"] else "success"
        if result["failed"]:
            message += " Failed: " + "; ".join(
                f"{draft_id}: {error}" for draft_id, error in result["failed"]
            )
        st.session_state["reminder_feedback"] = (message, outcome)

    st.toggle(
        "Automatically send out reminders",
        value=svc.automatic_reminders_enabled(),
        key="automatic_reminders_toggle",
        on_change=automatic_reminders_changed,
    )
    st.caption("When enabled, eligible D-30, D-14 and D-7 reminders are sent automatically. Drafts with issues stay pending for review.")

    if "reminder_feedback" in st.session_state:
        message, outcome = st.session_state.pop("reminder_feedback")
        (st.success if outcome == "success" else st.warning)(message)

    drafts = svc.reminder_drafts()
    groups = [
        (f"D-{offset} · {offset} days before expiry", lambda draft, n=offset:
         draft["kind"] == "scheduled" and draft.get("offset_days") == n
         and not reminders.is_pending_rollover(draft, ctx.run_date))
        for offset in dashboard.REMINDER_OFFSETS
    ]

    def render_reminder_draft(draft):
        with st.container(border=True):
            st.markdown(f"**{draft['driver_name'] or 'Name not identified'}** · {draft['vehicle'] or 'VEH_REGN not identified'}")
            st.caption(f"To: {draft['email_to'] or 'Email not identified'} · Expiry: {draft['expiry'] or 'Not identified'}")
            if reminders.is_pending_rollover(draft, ctx.run_date):
                st.caption(f"Pending since {_day(draft['created_at'])}")
            if draft["issues"]:
                st.warning("Issue: " + ", ".join(draft["issues"]))
            elif not draft["can_send"]:
                st.warning("This case is no longer eligible for a reminder.")
            edit_col, send_col = st.columns(2)
            if edit_col.button("Review / edit message", key=f"review_reminder_{draft['draft_id']}"):
                st.session_state["edit_reminder"] = draft
                st.session_state["open_reminder_dialog"] = True
            if send_col.button("Send", key=f"send_reminder_{draft['draft_id']}", disabled=bool(draft["issues"])):
                try:
                    svc.send_reminder(draft["draft_id"])
                except ValueError as err:
                    st.error(str(err))
                else:
                    st.session_state["reminder_feedback"] = ("Reminder sent.", "success")
                    st.rerun()

    def render_send_all_button(label, key, group_drafts):
        eligible = [draft for draft in group_drafts if draft["can_send"]]
        if not st.button(label, key=key, disabled=not eligible):
            return
        for state_key in ("open_reminder_dialog", "edit_reminder"):
            st.session_state.pop(state_key, None)
        result = svc.send_all_reminders({draft["draft_id"] for draft in group_drafts})
        if result["skipped_issues"]:
            message = "Changes saved, but these issues still need attention."
            if result["failed"]:
                message += " Failed: " + "; ".join(
                    f"{draft_id}: {error}" for draft_id, error in result["failed"]
                )
            st.session_state["reminder_feedback"] = (message, "warning")
        elif result["failed"]:
            message = f"Sent {result['sent']} reminder(s); skipped {result['skipped_issues']} with issues and "
            message += f"{result['skipped_ineligible']} no longer eligible. "
            message += "Failed: " + "; ".join(f"{draft_id}: {error}" for draft_id, error in result["failed"])
            st.session_state["reminder_feedback"] = (message, "warning")
        else:
            message = (f"Sent {result['sent']} reminder(s); skipped {result['skipped_issues']} with issues "
                       f"and {result['skipped_ineligible']} no longer eligible.")
            st.session_state["reminder_feedback"] = (message, "success")
        st.rerun()

    for title, matches in groups:
        st.subheader(title)
        group_drafts = [draft for draft in drafts if matches(draft)]
        if not group_drafts:
            st.info("No pending drafts.")
        for draft in group_drafts:
            render_reminder_draft(draft)

    regular_drafts = [draft for draft in drafts if not reminders.is_pending_rollover(draft, ctx.run_date)]
    render_send_all_button("Send all", "send_all_reminders", regular_drafts)

    pending_drafts = [draft for draft in drafts if reminders.is_pending_rollover(draft, ctx.run_date)]
    st.subheader("Pending · Rolled over reminders")
    if not pending_drafts:
        st.info("No pending reminders.")
    for draft in pending_drafts:
        render_reminder_draft(draft)
    render_send_all_button("Send all pending", "send_all_pending_reminders", pending_drafts)

    st.subheader("Log")
    period = st.radio(
        "Show reminders sent in the last",
        [7, 14, 30],
        format_func=lambda days: f"{days} days",
        horizontal=True,
        key="sent_reminders_period",
    )
    book = ctx.casebook()
    sent = dashboard.sent_reminders_in_range(
        book.events_frame(),
        book.to_frame(),
        (ctx.run_date - timedelta(days=period - 1)).isoformat(),
        ctx.run_date.isoformat(),
    )
    if sent.empty:
        st.info(f"No reminders were sent in the last {period} days.")
    else:
        sent = sent.rename(columns={
            "Driver": "Name",
            "Vehicle": "Vehicle registration number",
            "Expiry": "Insurance expiry date",
            "Reminder": "Reminder type",
        })
        st.dataframe(
            sent[[
                "Sent at", "Name", "Vehicle registration number", "Email",
                "Insurance expiry date", "Reminder type",
            ]],
            hide_index=True,
            width="stretch",
        )

if st.session_state.pop("open_reminder_dialog", False):
    _edit_reminder_dialog()
