"""Streamlit worklist and automatic mock OneMotoring enquiries; no FMS writes."""
from datetime import datetime, timedelta
import os
import hashlib
import sqlite3
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HORIZON = 60                      # days ahead the app always checks (the D-60 first SMS)
VIEW_WINDOWS = [7, 14, HORIZON]   # sidebar periods: they filter what is shown, not what is checked
# cdg_common: from Common/ in the repository when it is there (local runs), otherwise from the copy that
# scripts/vendor_common.sh puts in src/ before a Databricks deploy of this folder. dr13 is always in src/.
sys.path[:0] = [str(PROJECT_ROOT / "Shared" / "Common"), str(PROJECT_ROOT / "Common"), str(Path(__file__).resolve().parent / "src")]

from dr13.activity_steps import prepare_fms_worklist, verify_worklist, renewal_requirements_table, evaluate_worklist, check_tpp_worklist, tpp_table, evaluate_combined_worklist, reminder_preview, send_simulated_reminders, run_automatic_steps, simulated_message_history, persist_workflow_history, followup_plan, record_followup_outcome, outstanding_worklist, insights_data, officer_review_cases, saved_fms_record
from dr13.officer_review_ui import render_officer_review
from dr13.officer_decisions import submit_decision, decision_history
from dr13.dashboard_ui import render_insights
from dr13.followup_history import OUTCOMES, read_followup_history, with_recorded_outcomes
from dr13.case_history import read_history
from dr13.demo_progression import SCENARIOS, scenario_settings, selected_scenario, set_demo_scenario
from dr13.rechecks import pending_rechecks, read_rechecks, recheck_claim
from dr13.labels import outcome as outcome_label
from cdg_common.config import Config
from dr13.runtime import build_runtime
from dr13.storage_access import remote_settings, backend_for_root

from dr13.performance import trace_page, traced_call
for _operation in ("prepare_fms_worklist", "saved_fms_record", "simulated_message_history",
                   "read_followup_history", "read_rechecks", "pending_rechecks", "decision_history",
                   "scenario_settings", "outstanding_worklist", "insights_data", "read_history",
                   "send_simulated_reminders", "record_followup_outcome", "recheck_claim",
                   "submit_decision", "set_demo_scenario"):
    globals()[_operation] = traced_call(_operation, globals()[_operation])

with trace_page() as interaction:
    st.set_page_config(page_title="DR-13 Licence Worklist", layout="wide")
    st.title("Taxi licence renewal workflow")
    st.caption("DR-13 proof of concept using synthetic FMS records.")

    try:
        runtime = build_runtime(PROJECT_ROOT)
    except ValueError as error:
        st.error(str(error))
        st.stop()
    today = runtime.run_date

    # Databricks App: work on local disk, mirror changes to Delta tables through the SQL warehouse in the background.
    @st.cache_resource
    def delta_state(root, catalog, schema):
        from dr13.delta_state import DeltaState, Warehouse
        from dr13.fms_input import seed_source
        from dr13.fms_setup import initialise_local_fms
        from dr13.real_drivers import real_drivers_path
        state = DeltaState(root, Warehouse.from_environment(runtime.config),
                           interval=float(runtime.config.get("databricks.mirror_interval_seconds", 5)))
        activity = Path(__file__).resolve().parent     # the DR-13 folder, also when it is deployed on its own
        state.outcome = state.restore_or_seed(lambda target: initialise_local_fms(
            seed_source(activity), target, real_drivers=real_drivers_path(activity), run_date=today))
        return state.start()

    app_state = None
    on_databricks_app = bool(os.environ.get("DATABRICKS_WAREHOUSE_ID") or os.environ.get("DATABRICKS_APP_NAME"))
    if os.environ.get("DATABRICKS_WAREHOUSE_ID") and not remote_settings():
        from dr13.delta_state import Warehouse
        target = Warehouse.from_environment(runtime.config)
        try:
            with st.spinner(f"Restoring saved DR-13 data from {target.namespace}..."):
                app_state = delta_state(str(runtime.root), target.catalog, target.schema)
        except Exception as error:
            st.error(f"Could not restore saved data from {target.namespace}: {error}")
            st.info("Nothing was seeded or overwritten. Check the app's warehouse and schema permissions, then reload.")
            st.stop()

    @st.cache_resource
    def warehouse_resource(settings_json):
        return backend_for_root()

    storage_connection = remote_settings()
    prepared_mode = bool(storage_connection and storage_connection.get("history_layout") == "tables")
    if storage_connection:
        import json
        warehouse_resource(json.dumps(storage_connection,sort_keys=True))
        st.caption(f"Storage: Databricks · {storage_connection['catalog']}.{storage_connection['schema']}")
        if prepared_mode:
            st.caption("Simulated FMS: local · Cases and results: Databricks · Verification results are prepared automatically when needed.")
            st.caption("Loaded results are cached for 5 minutes. Refresh worklist fetches changes made elsewhere; your saves invalidate affected data immediately.")
        else:
            st.caption("Loaded data is cached in memory for up to 5 minutes. Refresh worklist fetches current data; saves go directly to Databricks.")
    elif app_state:
        backup = f"last saved {app_state.last_backup[11:19]}" if app_state.last_backup else "no changes to save yet"
        st.caption(f"Storage: Databricks App disk · mirrored to Delta tables in {app_state.warehouse.namespace} "
                   f"every few seconds ({backup})")
        for warning in app_state.warnings:
            st.warning(warning)
        if app_state.superseded:
            st.error(app_state.last_error)
        elif app_state.last_error:
            st.warning(f"Latest Delta mirror failed and will be retried: {app_state.last_error}")
    else:
        st.caption("Storage: local files on this computer")

    with st.sidebar:
        st.header("Worklist settings")
        if runtime.simulated_date:
            st.write(f"Simulation date: **{today:%d %b %Y}**")
        else:
            st.write(f"Today in Singapore: **{today:%d %b %Y}**")
        entity = st.selectbox("Entity", ["All entities", "Comfort", "CityCab", "Real Drivers"], key="worklist_entity")
        if st.session_state.get("worklist_window") not in (None, *VIEW_WINDOWS):
            st.session_state.pop("worklist_window")       # e.g. the removed 30-day option
        window = st.selectbox("Expiring within", VIEW_WINDOWS, format_func=lambda n: f"Next {n} days", key="worklist_window")
        if st.button("Refresh worklist", key="refresh_worklist"):
            st.session_state.pop("onemotoring_batch", None)
            st.session_state.pop("tpp_batch", None)
            st.session_state.pop("saved_observation_context", None)
            if prepared_mode:
                st.session_state["workflow_needs_run"] = True
            if storage_connection:
                backend_for_root().clear_read_cache()

    end_date = today + timedelta(days=window)
    entities = ["Comfort", "CityCab", "Real Drivers"] if entity == "All entities" else [entity]
    # Optional local root override is useful for isolated app tests; default is the project's existing data.
    data_root = runtime.root
    scenario_database = data_root / "analytics" / "demo_scenarios.sqlite3"
    try:
        with st.spinner("Loading FMS records from Databricks..." if storage_connection and not prepared_mode else "Loading FMS records..."):
            # Processing always covers the full horizon; the sidebar period only filters what is shown.
            records, worklist, missing_expiry = prepare_fms_worklist(
                PROJECT_ROOT, today, HORIZON, entities, data_root=data_root)
    except (KeyError, RuntimeError, ValueError, OSError) as error:
        if storage_connection:
            st.error(f"Could not read Databricks FMS records: {error}")
            st.info("Check the terminal connection and warehouse status, then press Refresh worklist. Your saved data has not been replaced.")
            st.stop()
        st.error("The local FMS data is not ready or could not be read.")
        with st.expander("Setup instructions"):
            st.write("Create the local FMS tables from your project terminal, then refresh this page.")
            st.code('.venv/bin/python "Vocational License (Taxi) Update/Setup Simulated FMS.py"', language="bash")
            st.text(str(error))
        st.stop()

    view = worklist.loc[worklist["DAYS_TO_EXPIRY"] <= window] if not worklist.empty else worklist
    view_ids = set(view["driver_id"])

    def in_view(rows):
        """Rows (a DataFrame or a list of dicts) for drivers inside the sidebar period."""
        if isinstance(rows, pd.DataFrame):
            return rows.loc[rows["driver_id"].isin(view_ids)]
        return [row for row in rows if row["driver_id"] in view_ids]

    # Officer work first, then what the app checked, then records and reports (the To-Be view, laid out like DR-10).
    # Only the display order changes: the tab bodies below still run in workflow order, so the OneMotoring and
    # Traffic Police results exist before Officer review uses them.
    review_tab, outstanding_tab, moobicast_tab, fms_tab, onemotoring_tab, tpp_tab, insights_tab = st.tabs(["Officer review", "Outstanding cases", "Moobicast", "FMS", "OneMotoring", "Traffic Police", "Insights"], **({"on_change": "rerun", "key": "workflow_tab"} if storage_connection else {}))

    interaction.identify(tab=st.session_state.get("workflow_tab", "Officer review"),entity=entity,expiry_days=window)

    if not storage_connection or fms_tab.open:
        with fms_tab:
            def plain(values):
                """FMS codes in plain words: HIRER -> Hirer, PENDING_EXIT -> Pending exit."""
                return values.astype("string").str.replace("_", " ").str.capitalize()

            def readable_time(values):
                parsed = pd.to_datetime(values.astype("string").str[:19], errors="coerce")
                return parsed.dt.strftime("%d %b %Y %H:%M").fillna(values.astype("string"))

            st.subheader(f"Licences expiring in the next {window} days")
            st.caption(f"{today:%d %b} – {end_date:%d %b %Y}, from FMS. The app checks every driver expiring in the next "
                       f"{HORIZON} days; the sidebar period only changes this list.")
            overdue_count = int((view["DAYS_TO_EXPIRY"] < 0).sum()) if not view.empty else 0
            numbers = st.columns(4 if overdue_count else 3)
            numbers[0].metric("Drivers in FMS", len(records))
            numbers[1].metric("Expiring in this period", len(view) - overdue_count)
            numbers[2].metric("Missing expiry date", len(missing_expiry))
            if overdue_count:
                numbers[3].metric("Expired, case still open", overdue_count)

            labels = {"Name": "Driver", "Entity": "Entity", "Driver_Type": "Driver type", "Status": "FMS status",
                      "VL_Expiry_Date": "Licence expiry", "DAYS_TO_EXPIRY": "Days left"}
            if view.empty:
                st.info("No drivers have a licence expiry in this period. Try another entity or a longer period in the sidebar.")
            else:
                table = view[list(labels)].assign(Driver_Type=plain(view["Driver_Type"]), Status=plain(view["Status"]))
                st.dataframe(table.rename(columns=labels), hide_index=True, width="stretch",
                             column_config={"Licence expiry": st.column_config.DateColumn(format="DD MMM YYYY"),
                                            "Days left": st.column_config.NumberColumn(format="%d")})
                st.caption("Resigned or pending-exit drivers are listed but get no SMS or calls."
                           + (" Drivers with negative days left have an expired licence: unless OneMotoring shows a renewal, "
                              "the vehicle is returned urgently (Outstanding cases)." if overdue_count else ""))

            if not missing_expiry.empty:
                st.warning(f"**{len(missing_expiry)} drivers have no licence expiry in FMS, so the app cannot check them.** "
                           "Add the expiry in FMS.")
                with st.expander(f"Drivers with no licence expiry ({len(missing_expiry)})"):
                    st.dataframe(missing_expiry[["Name", "Entity", "Driver_Type", "Status"]].assign(
                        Driver_Type=plain(missing_expiry["Driver_Type"]), Status=plain(missing_expiry["Status"])).rename(columns=labels),
                        hide_index=True, width="stretch")

            with st.expander("Look up a driver's FMS record"):
                st.caption("Read-only. Any driver in the selected entities.")
                if records.empty:
                    st.info("No FMS drivers in the selected entities.")
                else:
                    fms_choices = records.sort_values(["Name", "Entity"], kind="stable").set_index("driver_id").to_dict("index")
                    lookup_id = st.selectbox("Driver", list(fms_choices), key="saved_fms_driver",
                                            format_func=lambda key: f"{fms_choices[key]['Name']} ({fms_choices[key]['Entity']})")
                    stored_record, stored_audit = saved_fms_record(data_root, lookup_id)

                    def saved_value(key):
                        value = stored_record.get(key)
                        if value is None or pd.isna(value):
                            return "Not recorded"
                        if key == "VL_Expiry_Date":
                            return pd.Timestamp(value).strftime("%d %b %Y")
                        if key == "UPDATE_STATUS_FMS":
                            return "Yes" if value == "UPDATED" else str(value).replace("_", " ").capitalize()
                        return readable_time(pd.Series([value])).iloc[0]
                    st.dataframe(pd.DataFrame([{"Field": label, "Value": saved_value(key)} for key, label in
                                               {"VL_Expiry_Date": "Licence expiry", "UPDATE_STATUS_FMS": "Updated by this app",
                                                "UPDATE_DT_FMS": "Updated at"}.items()]), hide_index=True, width="stretch")
                    st.write("**Approved changes**")
                    if stored_audit.empty:
                        st.caption("No changes approved in this app for this driver.")
                    else:
                        st.dataframe(pd.DataFrame({
                            "Old expiry": pd.to_datetime(stored_audit["old_expiry"]).dt.strftime("%d %b %Y"),
                            "New expiry": pd.to_datetime(stored_audit["new_expiry"]).dt.strftime("%d %b %Y"),
                            "Result": plain(stored_audit["outcome"]), "Approved by": stored_audit["officer_id"],
                            "Completed at": readable_time(stored_audit["completed_at"])}), hide_index=True, width="stretch")
                        successful = stored_audit.loc[stored_audit["outcome"] == "SUCCESS"]
                        if not successful.empty:
                            latest_success = successful.iloc[0]
                            matches = (pd.Timestamp(stored_record["VL_Expiry_Date"]).date() == pd.Timestamp(latest_success["new_expiry"]).date()
                                       and stored_record.get("UPDATE_STATUS_FMS") == "UPDATED")
                            if matches:
                                st.success("FMS matches the latest approved change.")
                            else:
                                st.warning("The FMS record does not match the latest approved change. Review before making another change.")


    # Opening FMS must not query/write all other screens' histories.
    if storage_connection and fms_tab.open:
        st.stop()

    # Reporting pages read saved tables independently of the verification pipeline.
    if not prepared_mode or any(tab.open for tab in (onemotoring_tab,tpp_tab,moobicast_tab,review_tab)):
        prepared = None
        if prepared_mode:
            try:
                from dr13.pipeline import ensure_prepared
                ensure_prepared = traced_call("automatic verification preparation", ensure_prepared)
                with st.spinner("Loading verification results; preparing them automatically if needed..."):
                    prepared = ensure_prepared(PROJECT_ROOT,data_root,today,runtime.config,
                        force=st.session_state.get("workflow_needs_run",False))
                st.session_state.pop("workflow_needs_run",None)
            except (RuntimeError,ValueError,OSError,sqlite3.Error) as error:
                st.error(f"Verification results could not be prepared: {error}. Refresh to retry.")
                st.stop()
            selected_ids = set(worklist['driver_id'])
            prepared['responses'] = [row for row in prepared['responses'] if row['driver_id'] in selected_ids]
            prepared['tpp_responses'] = [row for row in prepared['tpp_responses'] if row['driver_id'] in selected_ids]
            if review_tab.open:
                from dr13.pipeline import latest_review_results
                prepared['responses'],prepared['tpp_responses'] = latest_review_results(
                    data_root,worklist,prepared['responses'],prepared['tpp_responses'],today)
            st.caption(f"Showing saved workflow results prepared at {prepared['prepared_at']}.")


        with onemotoring_tab:
            st.caption("Uses the drivers selected in the FMS tab. The sidebar settings apply to both tabs.")
            st.subheader("Automated simulated OneMotoring enquiries")
            st.caption("Each driver in this worklist is processed automatically. No live portal access or CAPTCHA bypass.")
            st.write("**Demo scenarios:** Renewed (later expiry than FMS, not due), due for renewal (same expiry as FMS, requirements outstanding), "
                     "or not eligible (same expiry as FMS). Scenarios are assigned for demonstration, not inferred from driver records. "
                     "Existing FMS LTA fields are not used as new responses. Evaluations below use these simulated responses.")
            # A visible browser only makes sense on a local machine, not in the Databricks App.
            if not on_databricks_app:
                from dr13.live_onemotoring_ui import render_live_onemotoring
                with st.container(border=True):
                    render_live_onemotoring(worklist, data_root)
            if worklist.empty:
                st.info("No drivers to process for this worklist.")
                st.session_state.pop("onemotoring_batch", None)
            else:
                # A new list/date/filter triggers a new batch. Inspection alone does not repeat enquiries.
                signature = hashlib.sha256(worklist.to_json(date_format="iso").encode()).hexdigest()
                context = ("shared-workflow-v5", today.isoformat(), entity, signature,
                           prepared["run_id"] if prepared_mode else repr(sorted(scenario_settings(scenario_database).items())))
                cached = st.session_state.get("onemotoring_batch")
                if prepared_mode:
                    st.session_state["onemotoring_batch"] = {"context": context, "results": prepared["responses"]}
                elif cached is None or cached["context"] != context:
                    with st.spinner("Retrieving simulated responses for the worklist..."):
                        results = verify_worklist(worklist, today, scenario_database=scenario_database)
                    st.session_state["onemotoring_batch"] = {"context": context, "results": results}
                results = st.session_state["onemotoring_batch"]["results"]
                received = sum(row["enquiry_status"] == "RESPONSE_RECEIVED" for row in results)
                st.write(f"**Batch completed:** {len(results)} drivers processed; {received} responses received; "
                         f"{len(results) - received} need attention.")
                st.caption("Response received means HTML was returned, not that renewal was confirmed.")
                result_frame = pd.DataFrame(in_view(results))
                scenario_labels = {"renewed": "Renewed", "expired_not_eligible": "Not eligible",
                                   "pending_renewal": "Due for renewal"}
                result_frame["demo_scenario"] = result_frame["demo_scenario"].map(scenario_labels).fillna("No response")
                with st.expander(f"Portal responses ({len(result_frame)})"):
                    st.dataframe(pd.concat([result_frame[["Name", "Entity", "enquiry_status", "demo_scenario"]].rename(columns={
                        "Name": "Driver", "enquiry_status": "Enquiry outcome", "demo_scenario": "Demo fixture (not an evaluated outcome)"
                    }), renewal_requirements_table(in_view(results), view)], axis=1), hide_index=True, width="stretch")
                    st.caption("Renewal requirement values are fictional simulated portal responses. Outstanding requirements are flagged in the evaluation below but do not change its result.")

                settings = runtime.config
                evaluation_frame = evaluate_worklist(worklist, results, today, settings)
                evaluations = evaluation_frame.set_index("driver_id").to_dict("index")
                # The OneMotoring evaluation is the app's own rule: shown per driver below and in Officer review / Outstanding cases.
                by_id = {row["driver_id"]: row for row in in_view(results)} or {row["driver_id"]: row for row in results}
                driver_id = st.selectbox("Inspect a processed driver", list(by_id), key="lookup_driver",
                                         format_func=lambda key: f"{by_id[key]['Name']} ({by_id[key]['Entity']})")
                response = by_id[driver_id]
                evaluation = evaluations[driver_id]
                # One line for what the app concluded; the simulated page below carries the details.
                flags = [flag.strip() for flag in evaluation["Flags"].split(",") if flag.strip()]
                outstanding_requirements = [flag for flag in flags if not flag.isupper()]   # requirement names, not codes
                age_today = evaluation["Age today"]
                age_expiry = evaluation["Age at FMS expiry"]
                summary = (f"**App reading: {outcome_label(evaluation['Result'])}.** {evaluation['Reason']} "
                           + (f"Age {int(age_today)} ({int(age_expiry)} at expiry). " if pd.notna(age_today) and pd.notna(age_expiry) else "Age unknown. ")
                           + (f"Outstanding: {', '.join(outstanding_requirements)}. " if outstanding_requirements else "")
                           + ("Medical review flag." if "MEDICAL_REQUIRED" in flags else ""))
                st.info(summary)
                if response["html"]:
                    for issue in response["parsed"].issues:
                        st.warning(issue)
                    st.caption(f"Simulated OneMotoring page · demo scenario: {scenario_labels[response['demo_scenario']]}")
                    st.html(response["html"])
                    with st.expander("Inspect the returned HTML"):
                        st.code(response["html"], language="html")
                else:
                    reasons = {"MISSING_DOB": "No usable DOB. A lookup requires both identifier and DOB.",
                               "MISSING_IDENTIFIER": "No usable driver identifier.",
                               "PORTAL_BLOCKED": "The portal requires a human step.",
                               "PORTAL_UNAVAILABLE": "The portal could not be reached.",
                               "INVALID_LOOKUP_INPUT": "The lookup inputs could not be used."}
                    st.warning(reasons[response["enquiry_status"]])

        if storage_connection and onemotoring_tab.open:
            st.stop()

        with tpp_tab:
            st.subheader("Simulated Traffic Police driving licence check")
            st.caption("Uses the same FMS worklist and sidebar filters as OneMotoring. No live TPP or Singpass access.")
            st.write("Demo responses include Valid, Suspended, Revoked and No record. These are fictional scenarios, "
                     "independent of the OneMotoring result. Class 3A and the lifetime wording follow the supplied screenshot; "
                     "they do not establish eligibility to drive a particular taxi.")
            if worklist.empty:
                st.info("No drivers to check in this worklist.")
                st.session_state.pop("tpp_batch", None)
            else:
                tpp_context = ("tpp-v2", today.isoformat(), entity,
                               hashlib.sha256(worklist.to_json(date_format="iso").encode()).hexdigest())
                cached_tpp = st.session_state.get("tpp_batch")
                if prepared_mode:
                    st.session_state["tpp_batch"] = {"context": tpp_context, "results": prepared["tpp_responses"]}
                elif cached_tpp is None or cached_tpp["context"] != tpp_context:
                    st.session_state["tpp_batch"] = {"context": tpp_context,
                                                    "results": check_tpp_worklist(worklist, today)}
                tpp_results = st.session_state["tpp_batch"]["results"]
                with st.expander(f"Portal responses ({len(in_view(tpp_results))})"):
                    st.dataframe(tpp_table(in_view(tpp_results)), hide_index=True, width="stretch")
                # The combined evaluation (OneMotoring + Traffic Police + age) is the app's own rule: it is calculated and
                # saved here, but shown in Officer review and Outstanding cases, not on this simulated Traffic Police page.
                combined_results = evaluate_combined_worklist(worklist, results, tpp_results, today, settings)
                # Widget changes and tab navigation do not create a new observation.
                # Refresh explicitly revalidates against remote history; failed saves retry.
                observation_context = (context, tpp_context, combined_results.to_json(date_format="iso"))
                if not prepared_mode and (not storage_connection or st.session_state.get("saved_observation_context") != observation_context):
                    try:
                        with st.spinner("Saving verification results..."):
                            persist_workflow_history(data_root / "analytics" / "case_history.sqlite3", worklist,
                                                     results, tpp_results, combined_results, today, settings)
                        st.session_state["saved_observation_context"] = observation_context
                    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
                        st.error(f"Case history could not be saved: {error}")
                # Automatic steps (the first SMS today). Repeating them is safe; the context only avoids extra writes.
                if st.session_state.get("automatic_context") != observation_context:
                    try:
                        st.session_state["automatic_run"] = run_automatic_steps(worklist, combined_results, today, settings, data_root)
                        st.session_state["automatic_context"] = observation_context
                    except (OSError, ValueError, sqlite3.Error) as error:
                        st.error(f"Automatic reminders could not be sent: {error}. They will be retried on the next run.")
                tpp_by_id = {row["driver_id"]: row for row in in_view(tpp_results)} or {row["driver_id"]: row for row in tpp_results}
                tpp_id = st.selectbox("Inspect a TPP response", list(tpp_by_id), key="tpp_driver",
                                      format_func=lambda key: f"{tpp_by_id[key]['Name']} ({tpp_by_id[key]['Entity']})")
                tpp_response = tpp_by_id[tpp_id]
                # The driving-licence reading only; the combined result is shown in Officer review and Outstanding cases.
                dl_result = combined_results.set_index("driver_id").loc[tpp_id, "Driving licence result"]
                licence = tpp_response["parsed"]
                st.info(f"**App reading: {({'DL_VALID': 'Driving licence valid'}).get(dl_result) or outcome_label(dl_result)}.** "
                        + (f"Traffic Police shows: {licence.status} · class {', '.join(licence.classes) or 'none shown'}." if licence else ""))
                if tpp_response["html"]:
                    for issue in licence.issues:
                        st.warning(issue)
                    st.caption(f"Simulated Traffic Police page · enquiry date {tpp_response['queried_on']:%d %b %Y}")
                    st.html(tpp_response["html"])
                    with st.expander("Inspect the TPP HTML"):
                        st.code(tpp_response["html"], language="html")
                else:
                    st.warning({"NO_RECORD": "No driving licence record found.",
                                "MISSING_DOB": "Not checked: no date of birth in FMS.",
                                "MISSING_IDENTIFIER": "Not checked: no NRIC in FMS.",
                                "PORTAL_UNAVAILABLE": "The Traffic Police site could not be reached.",
                                "PORTAL_BLOCKED": "The Traffic Police site needs a human step."}.get(
                        tpp_response["enquiry_status"], f"No driving licence response: {tpp_response['enquiry_status']}."))

        CLAIM_DEMO = {"renewed": "Renewed (the claim is true)", "pending_renewal": "Not renewed yet (the claim is false)",
                      "expired_not_eligible": "Not eligible"}

        if not storage_connection or moobicast_tab.open:
            with moobicast_tab:
                st.caption("Simulation only: no real SMS or calls, and no FMS records are changed.")
                followup_database = data_root / "analytics" / "followups.sqlite3"
                sms_database = data_root / "moobicast" / "messages.sqlite3"
                date_format = st.column_config.DateColumn(format="DD MMM YYYY")

                # 1. Officer work: the D-14 call and the D-7 relief / next-of-kin contact.
                # The D-1 recovery step is the vehicle return, recorded in Outstanding cases.
                followups = pd.DataFrame()
                if not worklist.empty:
                    followups = in_view(with_recorded_outcomes(followup_plan(worklist, combined_results, today, settings),
                                                               read_followup_history(followup_database)))
                    followups = followups.loc[followups["Action"] != "Officer recovery review"]
                if not followups.empty:
                    followups = followups.assign(Status=[
                        "Done" if outcome != "Not recorded" else "Due today" if timing == "Due today"
                        else "Upcoming" if timing == "Upcoming" else "Overdue: no outcome yet"
                        for outcome, timing in zip(followups["Latest outcome"], followups["Timing"])])
                due_now = followups["Status"].isin(["Due today", "Overdue: no outcome yet"]) if not followups.empty else pd.Series(dtype=bool)
                st.subheader(f"Calls and contacts to make ({int(due_now.sum())} due)")
                st.caption("Call the driver 14 days before expiry, then the relief driver / next of kin at 7 days if still not renewed. "
                           "The vehicle return at the exit deadline is recorded in Outstanding cases.")
                if followups.empty:
                    st.info("No calls or contacts planned for these drivers.")
                else:
                    followup_filter = st.selectbox("Show", ["Due now", "Upcoming", "Done", "All"], key="followup_filter")
                    visible_followups = (followups.loc[due_now] if followup_filter == "Due now" else followups
                                         if followup_filter == "All" else followups.loc[followups["Status"] == followup_filter])
                    all_followup_columns = st.toggle("Show all columns", key="followup_all_columns")
                    shown_followups = visible_followups.rename(columns={"FMS expiry": "Licence expiry"})
                    columns = (["Driver", "Entity", "Action", "Due date", "Status", "Latest outcome"] if not all_followup_columns else
                               ["Driver", "Entity", "Driver type", "Licence expiry", "Action", "Due date", "Status", "Latest outcome", "Reason", "Review note"])
                    st.dataframe(shown_followups[columns], hide_index=True, width="stretch",
                                 column_config={"Due date": date_format, "Licence expiry": date_format})

                    recordable = followups.loc[followups["Due date"] <= today]
                    if not recordable.empty:
                        st.write("**Record a call or contact outcome**")
                        plan_by_id = recordable.set_index("Plan ID").to_dict("index")
                        plan_id = st.selectbox("Call or contact", list(plan_by_id), key="outcome_plan",
                            format_func=lambda key: f"{plan_by_id[key]['Driver']} · {plan_by_id[key]['Action']} · due {plan_by_id[key]['Due date']:%d %b}")
                        # Outside the form so choices change immediately with the selected action.
                        outcome = st.selectbox("Outcome", OUTCOMES[plan_by_id[plan_id]["Action"]], key=f"followup_outcome_{plan_id}")
                        claim_driver = records.loc[records["driver_id"] == plan_by_id[plan_id]["driver_id"]].iloc[0].to_dict()
                        demo_choice = None
                        if outcome == "Driver says renewed":
                            current_scenario = selected_scenario(claim_driver, scenario_settings(scenario_database))
                            demo_choice = st.radio("Demo control: what the portal will show", list(CLAIM_DEMO),
                                index=list(CLAIM_DEMO).index(current_scenario), format_func=CLAIM_DEMO.get,
                                key=f"claim_demo_{plan_id}", horizontal=True)
                            st.caption("A simulator setting, not evidence from the driver. It is applied when you save, "
                                       "then OneMotoring and TPP are rechecked automatically.")
                        with st.form("record_followup"):
                            officer = st.text_input("Officer name", key="followup_officer", value=st.session_state.get("review_officer", ""))
                            note = st.text_area("Notes", key="followup_note")
                            submitted = st.form_submit_button("Save outcome")
                        if submitted:
                            try:
                                added = record_followup_outcome(followup_database, worklist, combined_results,
                                    today, settings, plan_id, officer, outcome, note)
                                st.success("Outcome saved." if added else "This outcome is already recorded; no duplicate created.")
                                if outcome == "Driver says renewed":
                                    if demo_choice != selected_scenario(claim_driver, scenario_settings(scenario_database)):
                                        set_demo_scenario(scenario_database, claim_driver, demo_choice)
                                    # Recheck straight away.
                                    claims = pending_rechecks(followup_database)
                                    claim_ids = [] if claims.empty else list(claims.loc[claims["plan_id"] == plan_id, "event_id"])
                                    if claim_ids:
                                        checked = recheck_claim(data_root, records, int(claim_ids[-1]), today, runtime.config)
                                        st.info(f"Automatic recheck of OneMotoring and TPP: {outcome_label(checked['outcome'])}. {checked['reason']} "
                                                "Unconfirmed claims stay visible in Outstanding cases (filter: Driver reported renewal).")
                                        st.session_state.pop("onemotoring_batch", None)
                            except (ValueError, OSError, sqlite3.Error) as error:
                                st.error(str(error))

                # 2. The automatic first SMS (D-60).
                st.subheader("Automatic first SMS (60 days before expiry)")
                st.caption("Sent automatically to drivers who have not renewed. A missed date is caught up on the next run, "
                           "until the driver reaches the 14-day call stage.")
                if worklist.empty:
                    st.info("No drivers in this worklist.")
                else:
                    previews = in_view(reminder_preview(worklist, combined_results, today, settings))
                    automatic = st.session_state.get("automatic_run")
                    sent_now = automatic["first_sms"]["new"] if automatic else 0
                    sent_total = len(simulated_message_history(sms_database, records))
                    st.write(f"**Today: {sent_now} sent on this run · {sent_total} sent in total**")
                    unreachable = previews.loc[previews["Preview result"] == "Officer review"]
                    if not unreachable.empty:
                        st.warning(f"{len(unreachable)} drivers who have not renewed cannot get the SMS. Check their FMS details.")
                        st.dataframe(unreachable[["Driver", "Entity", "FMS expiry", "Reason"]].rename(
                            columns={"FMS expiry": "Licence expiry", "Reason": "Why"}), hide_index=True, width="stretch",
                            column_config={"Licence expiry": date_format})

                # 3. Records, collapsed.
                history = simulated_message_history(sms_database, records)
                with st.expander(f"Messages sent ({len(history)})"):
                    if history.empty:
                        st.caption("No messages recorded for the selected entities.")
                    else:
                        messages = history.assign(**{
                            "Step": history["Step"].map({"SMS_BULK_1": "First reminder"}).fillna(history["Step"]),
                            "Outcome": history["Outcome"].map({"SIMULATED_SENT": "Sent (simulated)",
                                                               "SIMULATED_DEMO_SENT": "Demo send (simulated)"}).fillna(history["Outcome"]),
                            "Simulated send time": pd.to_datetime(history["Simulated send time"].str[:19]).dt.strftime("%d %b %Y %H:%M"),
                        }).rename(columns={"Step": "Message", "Outcome": "Status", "Simulated send time": "Sent at", "Message": "Text"})
                        show_text = st.toggle("Show message text", key="messages_text")
                        st.dataframe(messages[["Driver", "Entity", "Licence expiry", "Message", "Recipient", "Sent at", "Status"]
                                              + (["Text"] if show_text else [])], hide_index=True, width="stretch",
                                     column_config={"Licence expiry": date_format})
                recorded = read_followup_history(followup_database)
                if not recorded.empty:
                    recorded = recorded.loc[recorded["entity"].isin(entities)]
                with st.expander(f"Follow-up history ({len(recorded)})"):
                    if recorded.empty:
                        st.caption("No call or contact outcomes recorded yet.")
                    else:
                        st.dataframe(pd.DataFrame({"Driver": recorded["driver"], "Entity": recorded["entity"], "Action": recorded["action"],
                            "Due date": pd.to_datetime(recorded["due_date"]).dt.strftime("%d %b %Y"), "Outcome": recorded["outcome"],
                            "Notes": recorded["note"], "Officer": recorded["officer"],
                            "Recorded at": pd.to_datetime(recorded["recorded_at"].str[:19]).dt.strftime("%d %b %Y %H:%M")}).iloc[::-1],
                            hide_index=True, width="stretch")

        if not storage_connection or review_tab.open:
            with review_tab:
                if "officer_decision_feedback" in st.session_state:
                    st.success(st.session_state.pop("officer_decision_feedback"))
                decisions = decision_history(data_root)
                if view.empty:
                    st.info("No drivers expire in this period. Try a longer \"Expiring within\" period in the sidebar.")
                else:
                    def on_officer_decision(case, decision, officer, note, evidence_confirmed, medical_confirmed):
                        try:
                            result = submit_decision(data_root,case["driver_id"],case["old_expiry"].isoformat(),
                                case["new_expiry"].isoformat(),today,settings,decision=decision,officer=officer,note=note,
                                evidence_confirmed=evidence_confirmed,medical_confirmed=medical_confirmed)
                            st.session_state["officer_decision_feedback"] = (
                                f"Approved: {case['Driver']}'s licence expiry in FMS is now {case['new_expiry']:%d %b %Y}. The case is closed."
                                if result["status"] == "UPDATED"
                                else f"Rejected: FMS is unchanged and {case['Driver']}'s case stays open. Your note is saved.")
                            st.session_state.pop("onemotoring_batch",None)
                            st.session_state.pop("tpp_batch",None)
                            st.rerun()
                        except (ValueError,PermissionError,RuntimeError,OSError,sqlite3.Error) as error:
                            st.error(f"The decision could not be saved: {error}. Try again; an approval that was already saved will not be repeated.")
                    review_cases = officer_review_cases(view, in_view(results), in_view(tpp_results), today, settings)
                    if not decisions.empty:
                        rejected_keys = {(row["driver_id"], row["old_expiry"], row["new_expiry"]) for row in decisions.to_dict("records") if row["status"] == "REJECTED"}
                        for case in review_cases:
                            if case["old_expiry"] and case["new_expiry"] and (case["driver_id"],case["old_expiry"].isoformat(),case["new_expiry"].isoformat()) in rejected_keys:
                                case["ready"] = False
                                case["Combined result"] = "OFFICER_REJECTED"
                                case["Reason"] = "Officer rejected this proposed expiry change. See saved decision history."
                    render_officer_review(review_cases,on_decision=on_officer_decision)
                if not decisions.empty:
                    decisions=decisions.loc[decisions["driver_id"].isin(records["driver_id"])]
                    pending_decisions = decisions.loc[decisions["status"] == "PENDING"]
                    if not pending_decisions.empty:
                        st.warning("An approval was interrupted before FMS was updated. Finish it here; do not approve the driver again.")
                        names = records.set_index("driver_id")["Name"].to_dict()
                        resume_by_id = pending_decisions.set_index("operation_id").to_dict("index")
                        resume_id = st.selectbox("Unfinished approval",list(resume_by_id),key="resume_officer_operation",
                            format_func=lambda key: f"{names.get(resume_by_id[key]['driver_id'], resume_by_id[key]['driver_id'])} · "
                                                    f"approved by {resume_by_id[key]['officer']}")
                        if st.button("Finish this approval",key="resume_officer_update"):
                            saved = resume_by_id[resume_id]
                            try:
                                result = submit_decision(data_root,saved["driver_id"],saved["old_expiry"],saved["new_expiry"],today,
                                    runtime.config,
                                    decision="APPROVE",officer=saved["officer"],note=saved["note"],evidence_confirmed=True,medical_confirmed=True)
                                st.session_state["officer_decision_feedback"] = "Approval finished: FMS is updated and the case is closed."
                                st.session_state.pop("onemotoring_batch",None)
                                st.rerun()
                            except (ValueError,PermissionError,RuntimeError,OSError,sqlite3.Error) as error:
                                st.error(f"Could not resume operation: {error}")
                from dr13.officer_review_ui import render_decision_history
                render_decision_history(decisions, records.set_index("driver_id")["Name"].to_dict())

    if not storage_connection or outstanding_tab.open:
        with outstanding_tab:
            st.subheader("Outstanding renewal cases")
            st.caption("Every open case for the selected entities, including drivers outside the \"Expiring within\" period. "
                       "A case closes when a renewal is approved or a vehicle return is recorded.")
            outstanding = outstanding_worklist(data_root, records, today, window, entities, runtime.config)
            if outstanding.empty:
                st.info("No saved open cases for these entities.")
            else:
                return_is_due = outstanding["Return due"].map(lambda due: due is not None and not pd.isna(due) and due <= today)
                st.write(f"**{len(outstanding)} open renewal cases**: {int(return_is_due.sum())} with a vehicle return due, "
                         f"{int((outstanding['Window position'] == 'Past expiry').sum())} past expiry, "
                         f"{int((outstanding['Renewal reported'] == 'Yes').sum())} reported renewed by the driver.")
                outstanding_filter = st.selectbox("Filter outstanding cases", ["All open cases", "Return due", "Overdue (past expiry)",
                                                  "Within selected window", "Beyond selected window", "Driver reported renewal"],
                                                  key="outstanding_filter")
                visible = outstanding
                if outstanding_filter == "Return due":
                    visible = visible.loc[return_is_due]
                elif outstanding_filter == "Overdue (past expiry)":
                    visible = visible.loc[visible["Window position"] == "Past expiry"]
                elif outstanding_filter == "Driver reported renewal":
                    visible = visible.loc[visible["Renewal reported"] == "Yes"]
                elif outstanding_filter != "All open cases":
                    visible = visible.loc[visible["Window position"] == outstanding_filter]
                from dr13.labels import outcome as outcome_label
                shown = visible.assign(**{"Latest result": visible["Latest result"].map(outcome_label)}).rename(columns={
                    "Cycle expiry": "Licence expiry", "Latest result": "Result", "Days to cycle expiry": "Days left",
                    "Return route": "Return reason", "Renewal reported": "Driver says renewed"})
                officer_columns = ["Driver", "Entity", "Licence expiry", "Days left", "Result", "Next action", "Return due",
                                   "Return reason", "Driver says renewed", "Latest follow-up", "Last checked", "Review note"]
                all_columns = st.toggle("Show all columns", key="outstanding_all_columns",
                                        help="Adds case ID, check freshness, SMS counts and follow-up counts")
                st.dataframe(shown, hide_index=True, width="stretch",
                             column_order=None if all_columns else officer_columns,
                             column_config={"Licence expiry": st.column_config.DateColumn(format="DD MMM YYYY"),
                                            "Return due": st.column_config.DateColumn(format="DD MMM YYYY"),
                                            "Next action": st.column_config.TextColumn(width="large"),
                                            "driver_id": None})

                # P6, P7, P8: the vehicle comes back (or goes to another hirer / relief driver). Recording it closes the case.
                if "vehicle_return_feedback" in st.session_state:
                    st.success(st.session_state.pop("vehicle_return_feedback"))
                returns_due = outstanding.loc[return_is_due].sort_values("Return due", kind="stable")
                st.subheader(f"Record a vehicle return ({len(returns_due)} due)")
                if returns_due.empty:
                    st.info("No vehicle returns are due.")
                else:
                    st.caption("Due immediately for an invalid licence (P6), from 1 day before expiry for a driver who has not renewed (P7), "
                               "and from the last driving day for an age exit (P8). Recording it closes the case. FMS is not changed.")
                    by_case = returns_due.set_index("Case ID").to_dict("index")
                    with st.form("vehicle_return_form", clear_on_submit=True):
                        return_case = st.selectbox("Driver", list(by_case), key="return_case",
                            format_func=lambda key: f"{by_case[key]['Driver']} ({by_case[key]['Entity']}) — {by_case[key]['Return route']}, "
                                                    f"due {by_case[key]['Return due']:%d %b %Y}")
                        from dr13.vehicle_returns import OUTCOMES as RETURN_OUTCOMES
                        return_outcome = st.radio("Outcome", list(RETURN_OUTCOMES), format_func=RETURN_OUTCOMES.get,
                                                  key="return_outcome", horizontal=True)
                        returned_on = st.date_input("Date", value=today, max_value=today, key="returned_on")
                        return_officer = st.text_input("Officer name", key="return_officer", value=st.session_state.get("review_officer", ""))
                        return_note = st.text_input("Note (optional)", key="return_note", placeholder="e.g. returned to Ubi depot")
                        return_confirmed = st.checkbox("I confirm the vehicle has been returned or handed over", key="return_confirmed")
                        if st.form_submit_button("Record vehicle return"):
                            if not return_confirmed:
                                st.error("Tick the confirmation first.")
                            else:
                                try:
                                    from dr13.vehicle_returns import record_vehicle_return
                                    record_vehicle_return(data_root, return_case, returned_on, today, officer=return_officer,
                                                          outcome=return_outcome, note=return_note, config=runtime.config)
                                    st.session_state["vehicle_return_feedback"] = (
                                        f"{RETURN_OUTCOMES[return_outcome]} recorded for {by_case[return_case]['Driver']}. The case is closed.")
                                    st.rerun()
                                except (ValueError, OSError, sqlite3.Error) as error:
                                    st.error(str(error))

    if not storage_connection or insights_tab.open:
        with insights_tab:
            insights = insights_data(data_root, entities, today, runtime.config)
            render_insights(insights, today, entities)
            # The saved case history is the data these charts are built from. It is kept for the dashboard, not for daily work.
            with st.expander("Data behind these charts"):
                st.caption("Synthetic observations only, not findings about actual CDG drivers. One case per driver and licence expiry, "
                           "saved each time the app checks a driver; a detected renewal date is when the app first saw a later expiry, "
                           "not the actual renewal date. Time saved and causal impact have not been measured.")
                saved_cases, saved_events = read_history(data_root / "analytics" / "case_history.sqlite3")
                if saved_cases.empty:
                    st.info("No case observations saved yet.")
                else:
                    saved_cases = saved_cases.loc[saved_cases["entity"].isin(entities)]
                    checks = saved_events.loc[saved_events["case_id"].isin(saved_cases["case_id"])].groupby("case_id").size()
                    names = records.set_index("driver_id")["Name"] if not records.empty else pd.Series(dtype="object")
                    def day(values):
                        return pd.to_datetime(values, errors="coerce").dt.strftime("%d %b %Y").fillna("")
                    case_table = pd.DataFrame({
                        "Driver": saved_cases["driver_id"].map(names).fillna(saved_cases["driver_id"]), "Entity": saved_cases["entity"],
                        "Licence expiry": day(saved_cases["cycle_expiry"]), "Latest result": saved_cases["current_outcome"].map(outcome_label),
                        "Status": saved_cases["lifecycle"].str.capitalize(), "First checked": day(saved_cases["first_observed_on"]),
                        "Last checked": day(saved_cases["last_observed_on"]), "Renewal detected on": day(saved_cases["renewal_first_observed_on"]),
                        "Checks": saved_cases["case_id"].map(checks).fillna(0).astype(int)})
                    st.write(f"**{len(case_table)} saved renewal cases; {int(case_table['Checks'].sum())} checks.**")
                    st.dataframe(case_table, hide_index=True, width="stretch")
                    st.download_button("Download case summary", case_table.to_csv(index=False), "dr13_case_summary.csv", "text/csv",
                                       key="insights_download")
                st.write(f"**{len(insights['returns'])} recorded vehicle returns**, newest first.")
                if insights["returns"].empty:
                    st.caption("Vehicle returns recorded in Outstanding cases appear here.")
                else:
                    st.dataframe(insights["returns"], hide_index=True, width="stretch")
