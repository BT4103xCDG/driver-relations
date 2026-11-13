"""DR-10 officer review app (Databricks App / Streamlit). Run with:  streamlit run main.py

Configuration through environment variables: CDG_DATA_ROOT (simulated world), CDG_RUN_DATE, CDG_OFFICER (default officer id).
The app is a thin shell: all behaviour lives in dr10.app.service so it can be tested without a browser.
"""
from __future__ import annotations

import os
import sys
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
from dr10.actions.main import ActionError                                # noqa: E402
from cdg_common.config import Config                                         # noqa: E402
from cdg_common.env import on_databricks                                      # noqa: E402
from dr10.context import build_context                                      # noqa: E402
from dr10.paths import CONFIG_FILE                                           # noqa: E402

ICON = {"PASS": "✅", "FAIL": "❌", "SKIPPED": "➖"}

CFG = Config.load(extra_dirs=[CONFIG_FILE])                                  # the app section of config.yml: title, layout, default officer, defaults
st.set_page_config(page_title=CFG.get("app.page_title", "DR-10 PHC insurance review"), layout=CFG.get("app.layout", "wide"))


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
    st.sidebar.success(reporting.refresh(ctx))

tab_queue, tab_case, tab_unmatched, tab_dash = st.tabs(["Queue", "Case review", "Unmatched mail", "Dashboard"])

# ------------------------------------------------------------------------------------------------------------------------------ queue
with tab_queue:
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
        st.success(f"Approved {result['approved']} cases" + (f"; {len(result['failed'])} refused" if result["failed"] else ""))
    case_choice = st.selectbox("Open a case", [""] + queue["case_id"].tolist(), key="case_choice")

# --------------------------------------------------------------------------------------------------------------------------- case review
with tab_case:
    case_id = st.session_state.get("case_choice") or ""
    if not case_id:
        st.info("Pick a case in the Queue tab.")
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
            st.caption(f"{d.case['status']} · {d.case['bucket']} days to expiry · expires {d.case['expiry_date']} · FMS currently {d.fms_policy and d.fms_policy.get('INS_EXPIRY')}")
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
                    new = st.text_input(f.label, value="" if f.value is None else str(f.value), key=f"edit_{f.editable_key}", label_visibility="collapsed")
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
            if a.button("Approve" if not edits else "Edit & approve", key="approve", type="primary"):
                try:
                    st.success(f"FMS updated: {svc.approve(case_id, edits or None)}")
                except ActionError as err:
                    st.error(str(err))
            hard = [code for code, entry in ctx.config.reasons().items() if entry["severity"] == "hard"]
            picked = b.multiselect("Reasons for resubmission", hard, key="resub_reasons")
            if b.button("Request resubmission", key="resubmit", disabled=not picked):
                try:
                    svc.request_resubmission(case_id, picked)
                    st.success("Driver has been asked for a new document")
                except ActionError as err:
                    st.error(str(err))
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
            st.success(svc.link_unmatched(doc, target))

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
    for column, (label, number) in zip(st.columns(4), view["followups"].items()):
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
