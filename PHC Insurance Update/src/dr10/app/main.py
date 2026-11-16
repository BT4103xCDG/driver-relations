"""DR-10 officer review app (Databricks App / Streamlit). Run with:  streamlit run main.py

Configuration through environment variables: CDG_DATA_ROOT (simulated world), CDG_OFFICER (default officer id), and CDG_RUN_DATE only for
demos and tests (without it the app works as of today).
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
from dr10.app.service import VIEWS, ReviewService, filter_cases, trace_fields  # noqa: E402
from dr10.actions.main import APPROVABLE, ActionError                    # noqa: E402
from cdg_common.config import Config                                         # noqa: E402
from cdg_common.env import on_databricks                                      # noqa: E402
from dr10.context import build_context                                      # noqa: E402
from dr10.ingestion import reminders                                        # noqa: E402
from dr10.paths import CONFIG_FILE                                           # noqa: E402

ICON = {"PASS": "✅", "FAIL": "❌", "SKIPPED": "➖"}
#: column names of the dashboard's SQL tiles, as officers read them (anything not listed: underscores become spaces)
COLUMN_WORDS = {"VEH_REGN": "Vehicle", "DRV_NM": "Driver", "INS_EXPIRY": "Cover ends", "days_to_expiry": "Days left on cover", "status": "Status",
                "straight_through_pct": "Auto-verified %", "auto_verified": "Auto-verified", "avg_days": "Average days to FMS update",
                "within_5_days": "Within 5 days", "within_5_days_pct": "Within 5 days %", "snapshot_date": "Day", "open_cases": "Open cases",
                "bucket": "Days to expiry", "cases": "Cases", "case_id": "Case"}


def readable(frame: pd.DataFrame) -> pd.DataFrame:
    """A table with column names an officer understands, and stages in words."""
    out = frame.rename(columns=lambda c: COLUMN_WORDS.get(c, str(c).replace("_", " ").capitalize() if "_" in str(c) or str(c).islower() else c))
    if "Status" in out:
        out = out.assign(Status=out["Status"].map(lambda s: dashboard.status_label(s) if isinstance(s, str) else s))
    return out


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
        vehicle = st.text_input("Vehicle number", value=draft["vehicle"], key=f"reminder_vehicle_{draft['draft_id']}")
        expiry = st.text_input("Cover ends", value=draft["expiry"], key=f"reminder_expiry_{draft['draft_id']}")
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


def resend_form(case_id: str, k: str) -> None:
    """The email asking the driver to resend, ready to send or edit (shown inside the case, so it also works in the case window)."""
    draft = st.session_state[f"resend_{case_id}"]
    with st.container(border=True):
        st.markdown("**Ask the driver to resend** · reasons: " + "; ".join(REASON_LABEL.get(r, r) for r in draft["reasons"]))
        st.caption("This email goes to the driver. Send it as it is, or edit it first. The case then waits for a new document.")
        if not draft["to"]:
            st.warning("FMS has no usable email for this driver. Type one in, or add the case to the call list instead.")
        with st.form(f"{k}_resend_form"):
            to = st.text_input("To", value=draft["to"])
            subject = st.text_input("Subject", value=draft["subject"])
            body = st.text_area("Message", value=draft["body"], height=260)
            note = st.text_input("Note for the case history (optional)")
            send, cancel = st.columns(2)
            sent = send.form_submit_button("Send to driver", type="primary")
            dropped = cancel.form_submit_button("Cancel")
        if dropped:
            st.session_state.pop(f"resend_{case_id}", None)
            done("Not sent.")
        if sent:
            st.session_state.pop(f"resend_{case_id}", None)
            try:
                result = svc.request_resubmission(case_id, draft["reasons"], note, {"to": to, "subject": subject, "body": body})
                done("Email sent: the case now waits for a new document." if result["notified"].get("email")
                     else "Case sent back, but no email went out: there is no valid address.")
            except ActionError as err:
                done("Error: " + str(err))


def done(message: str) -> None:
    """Show `message` as a short notice after the page reloads (an action also closes the case window, and every list is updated)."""
    st.session_state["toast"] = message
    st.rerun()


@st.cache_resource
def get_context(root: str | None, run_date: str | None, generation: int = 0):     # generation: a new number when the demo swaps the data folder
    ctx = build_context(root=root, run_date=run_date)
    if on_databricks() or os.environ.get("DATABRICKS_WAREHOUSE_ID"):     # the mock FMS is a local SQLite file: rebuild it for this app instance (instant if it exists)
        from dr10.synthesise_mock_data.main import load_mock_fms
        load_mock_fms(ctx)                       # only the FMS records: the cases come from the jobs, never from the app
    return ctx


# The data folder and date: from the demo's sidebar when it set them for this session (Live or Simulation), else the environment
ROOT = st.session_state.get("cdg_root") or os.environ.get("CDG_DATA_ROOT")
RUN_DATE = st.session_state.get("cdg_run_date") or os.environ.get("CDG_RUN_DATE")
ctx = get_context(ROOT, RUN_DATE, st.session_state.get("cdg_generation", 0))
officer_id = st.sidebar.text_input("Officer id", os.environ.get("CDG_OFFICER", CFG.get("app.default_officer", "officer.demo")), key="officer")
READ_ONLY = st.session_state.get("cdg_read_only", os.environ.get("CDG_READ_ONLY") == "1")   # a past day is shown: look, don't change
svc = ReviewService(ctx, officer_id, read_only=READ_ONLY)
if READ_ONLY:
    st.info(f"You are viewing {ctx.run_date.day} {ctx.run_date:%b %Y}, a past day. Everything is shown as it was that day, and nothing can be "
            "changed. Go to today to act on cases.", icon=":material/history:")
if "toast" in st.session_state:                                               # the result of the last action, after the reload
    st.toast(st.session_state.pop("toast"))
for note in svc.health():                                                    # waiting documents, paused model, approvals to finish
    st.warning(note)
st.sidebar.caption(f"{st.session_state.get('cdg_date_label') or ('Simulation date' if RUN_DATE else 'Today in Singapore')}: "
                   f"{ctx.run_date.day} {ctx.run_date:%b %Y}")

STATUS_OF = svc.statuses()                                                   # every case once per page: the lists below filter it
everything = svc.cases("All", known=STATUS_OF)
LABEL = {row.Case: f"{row.Vehicle} · {row.Driver or 'driver unknown'}" for row in everything.itertuples()}
STATUS = dict(zip(everything["Case"], everything["Status"]))
REASON_LABEL = {code: entry.get("label") or code for code, entry in ctx.config.reasons().items()}
TO_DO = ~everything["Next action"].str.startswith(("None", "Wait"))
DONE = svc.done_today()                                                       # cases an officer acted on (or marked done) today
for title, count in (("In progress", (everything["List"] == "In progress").sum()), ("Expired", (everything["List"] == "Expired").sum()),
                     ("Closed", (everything["List"] == "Closed").sum()), ("Need an officer now", (TO_DO & (everything["List"] != "Replaced")).sum()),
                     ("Done today", len(DONE))):
    st.sidebar.metric(title, int(count))


def refresh_bar(key: str, also=None) -> None:
    """A Refresh button and the time the page last read the data (another officer or the daily run may have changed it since)."""
    button, when = st.columns([1, 6], vertical_alignment="center")
    if button.button("Refresh", key=f"refresh_{key}", icon=":material/refresh:"):
        svc.refresh()
        if also:
            also()
        st.rerun()
    when.caption(f"Last updated {pd.Timestamp.now():%H:%M:%S}")


def case_list(name: str, key: str) -> str | None:
    """One list (In progress, Expired, Closed or All) with a status filter and a search box. Click a row to open the case below; returns its id."""
    rows = filter_cases(everything, name)
    c1, c2 = st.columns([2, 3])
    picked = c1.multiselect("Status", sorted(rows["Status"].unique()), key=f"{key}_status")
    text = c2.text_input("Search vehicle, driver or case", key=f"{key}_text") or None
    rows = filter_cases(rows, name, text, picked)
    table = rows.assign(**{"Done today": rows["Case"].map(lambda c: "✓" if c in DONE else "")})
    table = table[["Done today", *[c for c in table.columns if c not in ("Done today", "List")]]]
    st.caption(f"{len(rows)} case(s). Click a row to open the case in a window.")
    event = st.dataframe(table, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row", key=f"{key}_table")
    chosen = event.selection.rows if event is not None else []
    return rows.iloc[chosen[0]]["Case"] if chosen and chosen[0] < len(rows) else None


def open_case(case_id: str, where: str) -> None:
    """Everything about one case and every action on it. `where` keeps its widgets apart when two lists show cases at the same time."""
    d = svc.detail(case_id)
    now = STATUS_OF[case_id]
    k = f"{where}_{case_id}"
    with st.container(border=True):
        top, mark = st.columns([5, 1], vertical_alignment="center")
        top.subheader(f"{d.case['subject_key']} · {d.report_row['DRV_NM']}")
        if case_id in DONE:
            mark.success("Done today", icon=":material/check:")
        elif mark.button("Mark done for today", key=f"{k}_done", disabled=READ_ONLY, help="For your own tracking: it shows a tick on the lists until tomorrow."):
            svc.mark_done(case_id)
            done("Marked done for today.")
        left, right = st.columns([1, 1])
        with left:
            png = svc.preview(case_id)
            if png:
                st.image(png, caption=d.case["attrs"].get("doc_key", ""), width="stretch")
            else:
                st.warning("No document on file for this case.")
        with right:
            tone = {"Expired": "red", "Closed": "green"}.get(now.list, "blue")
            st.markdown(f":{tone}-badge[{now.list}] :gray-badge[{now.status}]  \n**Next: {now.next_action}**")
            fms_expiry = d.fms_policy and d.fms_policy.get("INS_EXPIRY")
            st.caption(f"Insurance: {now.insurance} · FMS shows {_day(fms_expiry) if fms_expiry else 'nothing on record'} (changes when a renewal is approved)"
                       + (f" · New cover from document ends {_day(d.case['attrs'].get('proposed_end'))}" if d.case["attrs"].get("proposed_end") else ""))
            for line in now.also:
                st.caption(f"Also: {line}")
            notes = svc.remarks(case_id)
            if notes:
                st.caption(f"Latest remark ({notes[0]['who']}, {notes[0]['when']}): {notes[0]['text']}")
            if now.on_call_list and now.list != "Expired":
                with st.container(border=True):
                    st.markdown("**Record the call**")
                    outcomes = ctx.config.get("wording.call_outcomes", {}) or {}
                    o1, o2 = st.columns([2, 3])
                    outcome = o1.selectbox("Outcome", list(outcomes), format_func=lambda o: outcomes[o]["label"], key=f"{k}_call_outcome")
                    call_note = o2.text_input("Note (optional)", key=f"{k}_call_note")
                    if st.button("Record call", key=f"{k}_record_call", disabled=READ_ONLY):
                        try:
                            result = svc.record_call(case_id, outcome, call_note)
                        except ActionError as err:
                            st.error("Error: " + str(err))
                        else:
                            done("Call recorded. " + ("The case is off the call list." if result["off_call_list"] else "The case stays on the call list."))
            assignment = d.case["attrs"].get("fms_assignment")
            if now.removable and assignment == "DUE":
                st.warning("The insurance has run out and no renewal is approved: remove the vehicle from the driver in FMS."
                           + (" A renewal is waiting for a decision: decide it first." if now.stage_code in ("AUTO_VERIFIED", "NEEDS_REVIEW") else ""))
                if st.button("Remove from FMS", key=f"{k}_deassociate", disabled=READ_ONLY):
                    done(deassociated_message(svc.bulk_deassociate([case_id])))
            elif assignment == "PENDING_LOGOUT":
                st.warning("The driver is still logged into the Driver App, so FMS cannot remove the vehicle yet. Call the driver and ask them to log out.")
                if st.button("Driver has logged out", key=f"{k}_logged_out", disabled=READ_ONLY):
                    if svc.driver_logged_out(case_id) == "DEASSOCIATED":
                        done("Vehicle removed from the driver in FMS.")
                    else:
                        st.error("Error: FMS still shows the driver logged in. The vehicle is not removed yet.")
            if d.reading:
                r = d.reading
                st.caption(f"Read by {r['engine']} (OCR confidence {r['ocr_conf']:.0%}) · classified {r['doc_type']}" + (f" · flags: {', '.join(r['flags'])}" if r['flags'] else "")
                           + (f" · {r['note']}" if r['note'] else ""))
            h1, h2, h3 = st.columns(3)
            h1.metric("Problems that send it back", d.hard_failed)
            h2.metric("Problems for an officer", d.soft_failed)
            h3.metric("Checks passed", int((d.rules["status"] == "PASS").sum()) if not d.rules.empty else 0)
            if d.summary and (d.hard_failed or d.soft_failed):
                st.error(d.summary)
            elif d.summary:
                st.success(d.summary)
            edits = {}
            for f in d.fields:
                seen = {True: "matches the OCR text", False: "**not in the OCR text: check the image**", None: "not read"}[f.grounded]
                st.markdown(f"**{f.label}** · {seen}")
                if f.editable_key:
                    new = st.text_input(f.label, value="" if f.value is None else str(f.value), key=f"{k}_edit_{f.editable_key}", label_visibility="collapsed")
                    if new != ("" if f.value is None else str(f.value)):
                        edits[f.editable_key] = new or None
                else:
                    st.code(str(f.value))
            if not d.rules.empty:
                st.markdown("**Checks, in order**")
                checks = d.rules.assign(status=d.rules["status"].map(ICON), reason=d.rules["reason"].map(lambda c: REASON_LABEL.get(c, "") if c else ""),
                                        severity=d.rules["severity"].map({"hard": "Sent back to driver", "soft": "Sent to an officer"}).fillna(""))
                st.dataframe(checks.rename(columns={"rule_id": "#", "name": "Check", "status": "Result", "severity": "If it fails",
                                                    "reason": "Problem", "detail": "Details"}), hide_index=True, width="stretch")
            a, b, c = st.columns(3)
            approvable = d.case["status"] in APPROVABLE
            if a.button("Approve" if not edits else "Edit & approve", key=f"{k}_approve", type="primary", disabled=not approvable or READ_ONLY,
                        help=None if approvable else "Only a case with a document that passed the checks or needs review can be approved."):
                try:
                    result = svc.approve(case_id, edits or None)
                except ActionError as err:
                    st.error("Error: " + str(err).replace("\n", "  \n"))
                else:
                    done(approved_message(result).replace("  \n", " "))
            hard = [code for code, entry in ctx.config.reasons().items() if entry["severity"] == "hard"]
            picked = b.multiselect("Why the driver must resend", hard, format_func=lambda c: REASON_LABEL.get(c, c), key=f"{k}_resub_reasons")
            if b.button("Ask driver to resend…", key=f"{k}_resubmit", disabled=not picked or READ_ONLY):
                st.session_state[f"resend_{case_id}"] = {"reasons": picked, **svc.resubmission_draft(case_id, picked)}
            if c.button("Add to call list", key=f"{k}_escalate", disabled=now.on_call_list or now.list in ("Closed", "Replaced", "Expired") or READ_ONLY):
                svc.escalate(case_id)
                done("Added to the call list.")
        if f"resend_{case_id}" in st.session_state:
            resend_form(case_id, k)
        with st.expander("Remarks" + (f" ({len(notes)})" if notes else ""), expanded=False):
            for note in notes:
                st.markdown(f"**{note['who']}** · {note['when']}  \n{note['text']}")
            remark = st.text_area("Add a remark", key=f"{k}_remark", placeholder="Anything worth knowing about this case (kept in its history)")
            if st.button("Save remark", key=f"{k}_save_remark", disabled=READ_ONLY or not remark.strip()):
                svc.add_remark(case_id, remark)
                done("Remark saved.")
        if d.reading:
            st.markdown("**How the document was read**")
            st.caption("Left: the text OCR read from the document, which is all the AI saw. Right: the AI's answer exactly as it came back. "
                       "The table compares each field with the OCR text, so a mismatch shows whether OCR misread the document or the AI did.")
            ocr_col, llm_col = st.columns(2)
            with ocr_col:
                st.markdown("OCR text")
                st.code(d.reading.get("markdown") or "The OCR text is not available for this document.", language=None, height=360)
            with llm_col:
                st.markdown("AI's answer")
                if d.reading.get("llm_answer"):
                    st.json(d.reading["llm_answer"], expanded=True)
                else:
                    st.info("Not stored for this document (it was read before the answer was kept), or the AI did not answer.")
            st.dataframe(trace_fields(d.fields, d.reading.get("markdown")), hide_index=True, width="stretch")
        st.markdown("**History** (newest first)")
        st.dataframe(svc.history(case_id), hide_index=True, width="stretch")


@st.dialog("Case", width="large")
def case_window(case_id: str) -> None:
    open_case(case_id, "window")


def show_case(case_id: str | None, key: str) -> None:
    """Open the case window when a row is clicked (once per click: closing the window does not reopen it on the next reload)."""
    if case_id and st.session_state.get(f"{key}_shown") != case_id:
        st.session_state[f"{key}_shown"] = case_id
        case_window(case_id)
    elif not case_id:
        st.session_state.pop(f"{key}_shown", None)


tab_queue, tab_case, tab_reminders, tab_dash, tab_unmatched = st.tabs(["Today's work", "Case review", "Reminders", "Dashboard", "Unmatched mail"])

# ------------------------------------------------------------------------------------------------------------------------------ today's work
with tab_queue:
    refresh_bar("queue")
    if "queue_feedback" in st.session_state:                       # set by a bulk action just before the page reloaded
        st.success(st.session_state.pop("queue_feedback"))
    counts = everything["List"].value_counts()
    in_progress, expired, closed = st.tabs([f"In progress ({counts.get('In progress', 0)})", f"Expired ({counts.get('Expired', 0)})",
                                            f"Closed ({counts.get('Closed', 0)})"])
    with in_progress:
        st.caption("Insurance still running and not renewed yet. A case opens when the vehicle reaches FMS's 60-day expiry list; "
                   "cases with something to do come first, then the soonest expiry.")
        chosen_case = case_list("In progress", "inprog")
        show_case(chosen_case, "inprog")
        ready = [c["case_id"] for c in ctx.casebook().all() if c["status"] == "AUTO_VERIFIED" and not c["attrs"].get("interim")]
        st.markdown(f"**{len(ready)} renewal(s) passed every check** and can be approved together (cover notes are approved one at a time).")
        chosen = st.multiselect("Renewals to approve", ready, default=ready, format_func=lambda c: LABEL.get(c, c), key="bulk_ids")
        if st.button(f"Approve {len(chosen)} renewal(s)", key="bulk_approve", disabled=not chosen or READ_ONLY):
            result = svc.bulk_approve(chosen)
            st.session_state["queue_feedback"] = f"Approved {result['approved']} renewal(s)" + (f"; {len(result['failed'])} refused" if result["failed"] else "")
            st.rerun()
    with expired:
        st.caption("Insurance has run out (or there is none on record) and no renewal has been approved. The driver has been called by now: "
                   "remove the vehicle from FMS, unless a renewal was waiting for an officer when the insurance ran out (decide that first).")
        chosen_case = case_list("Expired", "expired")
        show_case(chosen_case, "expired")
        removable = [cid for cid, now in STATUS_OF.items() if now.removable]
        st.markdown(f"**{len(removable)} vehicle(s)** can be removed from FMS. Choose them yourself: nothing is selected for you.")
        chosen_due = st.multiselect("Vehicles to remove from FMS", removable, format_func=lambda c: f"{LABEL.get(c, c)} · {STATUS.get(c, '')}",
                                    key="deassoc_ids")
        if st.button(f"Remove {len(chosen_due)} vehicle(s) from FMS", key="bulk_deassociate", disabled=not chosen_due or READ_ONLY):
            st.session_state["queue_feedback"] = deassociated_message(svc.bulk_deassociate(chosen_due))
            st.rerun()
    with closed:
        st.caption("Resolved: Renewed (approved, FMS updated) or Removed from FMS (expired, taken off the driver).")
        chosen_case = case_list("Closed", "closed")
        show_case(chosen_case, "closed")

# --------------------------------------------------------------------------------------------------------------------------- case review
with tab_case:
    refresh_bar("case")
    if "case_feedback" in st.session_state:                        # set by the resend window just before the page reloaded
        message, kind = st.session_state.pop("case_feedback")
        (st.success if kind == "success" else st.error)(message)
    view = st.radio("Show", VIEWS, index=VIEWS.index("All"), horizontal=True, key="case_view")
    st.caption("Every case is here, including closed and replaced ones.")
    chosen_case = case_list(view, "review")
    if st.session_state.get("case_review_pick") in STATUS_OF:            # opened by name (tests and links) rather than by a click
        open_case(st.session_state["case_review_pick"], "review")
    else:
        show_case(chosen_case, "review")

# ---------------------------------------------------------------------------------------------------------------------------------- unmatched
with tab_unmatched:
    refresh_bar("unmatched")
    un = svc.unmatched()
    st.dataframe(un.assign(received_ts=un["received_ts"].map(lambda t: f"{pd.Timestamp(t):%d %b %Y, %H:%M}" if t else "")).rename(columns={"received_ts": "Received", "from_addr": "From", "subject": "Subject", "filename": "File",
                                    "body_snippet": "Message"}).drop(columns="doc_key"), hide_index=True, width="stretch")
    if un.empty:
        st.info("No unmatched mail: every driver email was matched to a case.")
    else:
        files = dict(zip(un["doc_key"], un["filename"].fillna("No attachment") + " from " + un["from_addr"].fillna("unknown sender")))
        doc = st.selectbox("Email", un["doc_key"].tolist(), format_func=lambda k: files.get(k, k), key="un_doc")
        row = un.set_index("doc_key").loc[doc]
        with st.container(border=True):
            st.markdown(f"**{row['subject'] or '(no subject)'}** · from {row['from_addr']}")
            st.caption(row["body_snippet"] or "")
            if not isinstance(row["filename"], str):
                st.info("No attachment. Linking files this email in the case's history as a note; the case's status does not change.")
            elif row["vehicle_read"]:
                st.info(f"Vehicle number read from the document: **{row['vehicle_read']}**. "
                        + ("It has an open case, chosen below." if row["suggested_case"] else "No case is open for it yet: open one below."))
            else:
                st.info("No vehicle number could be read from the document. Choose the case yourself, or dismiss the email.")
        open_ids = everything.loc[everything["List"].isin(["In progress", "Expired"]), "Case"].tolist()
        left, right = st.columns(2)
        with left:
            st.markdown("**Link to a case**")
            target = st.selectbox("Belongs to case", open_ids, format_func=lambda c: f"{LABEL.get(c, c)} · {c}", key=f"un_case_{doc}",
                                  index=open_ids.index(row["suggested_case"]) if row["suggested_case"] in open_ids else 0)
            if st.button("Link and process", key="un_link", disabled=READ_ONLY):
                result = svc.link_unmatched(doc, target)
                done(f"Linked to {LABEL.get(target, target)}. " + ("Filed in the case's history as a note." if result.get("note") else routed_message(result)))
            if row["vehicle_read"] and not row["suggested_case"]:
                if st.button(f"Open a case for {row['vehicle_read']} and process", key="un_open", disabled=READ_ONLY):
                    try:
                        result = svc.open_case_for_unmatched(doc)
                    except ActionError as err:
                        st.error("Error: " + str(err))
                    else:
                        done(f"Opened {result['case_id']}. " + routed_message(result))
        with right:
            st.markdown("**Or dismiss it**")
            why = st.selectbox("Reason", ["Not about insurance", "Spam or advertising", "Duplicate of an email already handled", "Other"], key="un_why")
            if st.button("Dismiss", key="un_dismiss", disabled=READ_ONLY):
                svc.dismiss_unmatched(doc, why)
                done(f"Dismissed: {why.lower()}.")

# --------------------------------------------------------------------------------------------------------------------------------- dashboard
with tab_dash:
    refresh_bar("dashboard", also=lambda: reporting.refresh(ctx))
    tables = {name: ctx.store.read(table, default=pd.DataFrame()) for name, table in dashboard.TABLES.items()}
    view = dashboard.overview(tables, ctx.run_date.isoformat())
    ui.page_header("DR-10 / OPERATIONS OVERVIEW", "Insurance renewal overview", f"Private-hire car insurance · as of {ctx.run_date.day} {ctx.run_date:%b %Y}")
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
            st.dataframe(readable(grouped), hide_index=True, width="stretch")
    with st.expander("All dashboard figures as tables"):
        for tile in dashboard.TILES:
            if tile.name == "open_by_bucket":                  # shown grouped and sorted above
                continue
            st.markdown(f"**{tile.title}**")
            try:
                result = dashboard.run_pandas(tile, tables, ctx.run_date.isoformat())
            except Exception as err:                       # noqa: BLE001  (a tile whose table is not built yet must not break the page)
                st.info(f"not available yet: {type(err).__name__}")
                continue
            st.dataframe(readable(result), hide_index=True, width="stretch")
    with st.expander("Data scope"):
        st.write("Synthetic data only: these are not findings about real CDG drivers. Figures cover the cases the pipeline has opened, "
                 "as of the run date. The SLA counts days from the first document received to the FMS update.")
        if not tables["gold"].empty:
            summary = tables["gold"][["case_id", "VEH_REGN", "status", "INS_EXPIRY", "days_to_expiry", "bucket"]]
            st.download_button("Download case summary", summary.to_csv(index=False), "dr10_case_summary.csv", "text/csv", key="dash_download")

# ------------------------------------------------------------------------------------------------------------------------------ reminders
with tab_reminders:
    refresh_bar("reminders")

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
        disabled=READ_ONLY,
    )
    st.caption("When on, reminders due 30, 14 and 7 days before expiry are sent automatically. Drafts with missing details wait here for an officer.")

    if "reminder_feedback" in st.session_state:
        message, outcome = st.session_state.pop("reminder_feedback")
        (st.success if outcome == "success" else st.warning)(message)

    today_iso = ctx.run_date.isoformat()
    drafts = [draft for draft in svc.reminder_drafts()                  # past expiry: the reminder is taken as sent (the case is on Expired)
              if not (draft.get("expiry") and str(draft["expiry"])[:10] < today_iso)]
    groups = [
        (f"{offset} days before expiry", lambda draft, n=offset: draft["kind"] == "scheduled" and draft.get("offset_days") == n)
        for offset in dashboard.REMINDER_OFFSETS
    ]

    def render_reminder_draft(draft):
        with st.container(border=True):
            st.markdown(f"**{draft['driver_name'] or 'Name not identified'}** · {draft['vehicle'] or 'Vehicle not identified'}")
            st.caption(f"To: {draft['email_to'] or 'Email not identified'} · Cover ends: {_day(draft['expiry']) if draft['expiry'] else 'Not identified'}")
            if reminders.is_pending_rollover(draft, ctx.run_date):
                st.caption(f"Waiting since {_day(draft['created_at'])} (not sent on the day it was due)")
            if draft["issues"]:
                st.warning("Issue: " + ", ".join(draft["issues"]))
            elif not draft["can_send"]:
                st.warning("This case is no longer eligible for a reminder.")
            edit_col, send_col = st.columns(2)
            if edit_col.button("Review / edit message", key=f"review_reminder_{draft['draft_id']}", disabled=READ_ONLY):
                st.session_state["edit_reminder"] = draft
                st.session_state["open_reminder_dialog"] = True
            if send_col.button("Send", key=f"send_reminder_{draft['draft_id']}", disabled=bool(draft["issues"]) or READ_ONLY):
                try:
                    svc.send_reminder(draft["draft_id"])
                except ValueError as err:
                    st.error(str(err))
                else:
                    st.session_state["reminder_feedback"] = ("Reminder sent.", "success")
                    st.rerun()

    def render_send_all_button(label, key, group_drafts):
        eligible = [draft for draft in group_drafts if draft["can_send"]]
        if not st.button(label, key=key, disabled=not eligible or READ_ONLY):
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

    render_send_all_button("Send all", "send_all_reminders", drafts)

    st.subheader("Sent reminders")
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
        sent = sent.assign(**{"Sent at": sent["Sent at"].map(_day), "Expiry": sent["Expiry"].map(_day),
                              "Reminder": sent["Reminder"].map(lambda r: f"{r[2:]} days before expiry" if str(r).startswith("D-") else r)})
        st.dataframe(sent.rename(columns={"Sent at": "Sent", "Email": "Sent to", "Expiry": "Cover ends"})[
            ["Sent", "Driver", "Vehicle", "Sent to", "Cover ends", "Reminder"]], hide_index=True, width="stretch")

if st.session_state.pop("open_reminder_dialog", False):
    _edit_reminder_dialog()

