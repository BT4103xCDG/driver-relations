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
# Shared/Common locally; Common/ at the top of the driver-relations repo.
sys.path[:0] = [str(Path(__file__).resolve().parent / "src"), str(PROJECT_ROOT / "Shared" / "Common"), str(PROJECT_ROOT / "Common")]

from dr13.activity_steps import prepare_fms_worklist, verify_worklist, renewal_requirements_table, evaluate_worklist, check_tpp_worklist, tpp_table, evaluate_combined_worklist, reminder_preview, send_simulated_reminders, simulated_message_history, persist_workflow_history, followup_plan, record_followup_outcome, outstanding_worklist, insights_data, officer_review_cases, saved_fms_record
from dr13.officer_review_ui import render_officer_review
from dr13.officer_decisions import submit_decision, decision_history
from dr13.dashboard_ui import render_insights
from dr13.followup_history import OUTCOMES, read_followup_history, with_recorded_outcomes
from dr13.case_history import read_history
from dr13.demo_progression import SCENARIOS, scenario_settings, selected_scenario, set_demo_scenario
from dr13.rechecks import pending_rechecks, read_rechecks, recheck_claim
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

    # Databricks App: work on local disk, back up to a Unity Catalog volume in the background.
    @st.cache_resource
    def volume_state(root, volume_dir):
        from dr13.fms_input import seed_source
        from dr13.fms_setup import initialise_local_fms
        from dr13.real_drivers import real_drivers_path
        from dr13.volume_state import VolumeState
        state = VolumeState(root, volume_dir)
        activity = PROJECT_ROOT / "Vocational License (Taxi) Update"
        state.outcome = state.restore_or_seed(lambda target: initialise_local_fms(
            seed_source(activity), target, real_drivers=real_drivers_path(activity), run_date=today))
        return state.start()

    app_state = None
    if os.environ.get("DR13_STATE_VOLUME"):
        try:
            with st.spinner("Restoring saved DR-13 data..."):
                app_state = volume_state(str(runtime.root), os.environ["DR13_STATE_VOLUME"])
        except Exception as error:
            st.error(f"Could not restore saved data from {os.environ['DR13_STATE_VOLUME']}: {error}")
            st.info("Nothing was seeded or overwritten. Check the app's volume permission, then reload.")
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
        backup = f"last backup {app_state.last_backup[11:19]}" if app_state.last_backup else "no changes to back up yet"
        st.caption(f"Storage: Databricks App disk · backed up to {os.environ['DR13_STATE_VOLUME']} every few seconds ({backup})")
        if app_state.last_error:
            st.warning(f"Latest volume backup failed and will be retried: {app_state.last_error}")
    else:
        st.caption("Storage: local files on this computer")

    with st.sidebar:
        st.header("Worklist settings")
        if runtime.simulated_date:
            st.write(f"Simulation date: **{today:%d %b %Y}**")
            st.caption("CDG_RUN_DATE / project configuration. Audit timestamps still use actual Singapore time.")
        else:
            st.write(f"Today in Singapore: **{today:%d %b %Y}**")
        entity = st.selectbox("Entity", ["All entities", "Comfort", "CityCab", "Real Drivers"], key="worklist_entity")
        window = st.selectbox("Expiring within", [7, 14, 30, 60], format_func=lambda n: f"Next {n} days", key="worklist_window")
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
            records, worklist, missing_expiry = prepare_fms_worklist(
                PROJECT_ROOT, today, window, entities, data_root=data_root)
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

    fms_tab, onemotoring_tab, tpp_tab, moobicast_tab, review_tab, outstanding_tab, history_tab, insights_tab = st.tabs(["FMS", "OneMotoring", "Traffic Police", "Moobicast", "Officer review", "Outstanding cases", "Case history", "Insights"], **({"on_change": "rerun", "key": "workflow_tab"} if storage_connection else {}))

    interaction.identify(tab=st.session_state.get("workflow_tab", "FMS"),entity=entity,expiry_days=window)

    if not storage_connection or fms_tab.open:
        with fms_tab:
            st.subheader(f"Expiring {today:%d %b %Y} to {end_date:%d %b %Y}")
            st.caption("Both dates are included. The range filters the expiry currently recorded in FMS.")
            total, selected, missing = st.columns(3)
            total.metric("FMS drivers in selected entities", len(records))
            selected.metric("Drivers in expiry window", len(worklist))
            missing.metric("Missing expiry date", len(missing_expiry))

            labels = {"Name": "Driver", "Entity": "Entity", "Driver_Type": "Driver type",
                      "Status": "FMS engagement status", "VL_Expiry_Date": "FMS licence expiry",
                      "DAYS_TO_EXPIRY": "Days remaining"}
            if worklist.empty:
                st.info("No drivers have an FMS licence expiry in this range. Try another entity or a longer window.")
            else:
                st.dataframe(worklist[list(labels)].rename(columns=labels), hide_index=True, width="stretch",
                             column_config={"FMS licence expiry": st.column_config.DateColumn(format="DD MMM YYYY"),
                                            "Days remaining": st.column_config.NumberColumn(format="%d")})

            st.caption("Engagement status is not licence validity. This list does not yet decide who should receive a reminder.")
            with st.expander(f"Review missing expiry dates ({len(missing_expiry)})"):
                if missing_expiry.empty:
                    st.write("No missing expiry dates in the selected entities.")
                else:
                    st.write("These drivers are excluded from the dated worklist because their FMS expiry is missing.")
                    st.dataframe(missing_expiry[["Name", "Entity", "Driver_Type", "Status"]].rename(columns=labels),
                                 hide_index=True, width="stretch")


            st.subheader("Saved FMS record lookup")
            st.caption("Read directly from the saved simulated FMS tables. Includes drivers outside the expiry window; the entity filter still applies.")
            if records.empty:
                st.info("No FMS drivers in the selected entities.")
            else:
                fms_choices = records.sort_values(["Name", "Entity"], kind="stable").set_index("driver_id").to_dict("index")
                lookup_id = st.selectbox("Look up a saved FMS driver", list(fms_choices), key="saved_fms_driver",
                                        format_func=lambda key: f"{fms_choices[key]['Name']} ({fms_choices[key]['Entity']})")
                stored_record, stored_audit = saved_fms_record(data_root, lookup_id)
                display_fields = {"Name": "Driver", "Entity": "Entity", "VL_Expiry_Date": "Saved licence expiry",
                                  "UPDATE_STATUS_FMS": "Saved update status", "UPDATE_DT_FMS": "Saved update timestamp (Singapore)"}
                def saved_value(key):
                    value = stored_record.get(key)
                    if value is None or pd.isna(value):
                        return "Not recorded"
                    if key == "VL_Expiry_Date":
                        return pd.Timestamp(value).strftime("%d %b %Y")
                    return str(value)
                st.dataframe(pd.DataFrame([{"Field": label, "Saved value": saved_value(key)}
                                          for key, label in display_fields.items()]), hide_index=True, width="stretch")
                st.write("**FMS update audit**")
                if stored_audit.empty:
                    st.info("No FMS updates by this PoC are recorded for this driver. Existing source status fields may contain historical values.")
                else:
                    st.dataframe(stored_audit[["old_expiry", "new_expiry", "outcome", "officer_id", "completed_at"]].rename(columns={
                        "old_expiry": "Old expiry", "new_expiry": "New expiry", "outcome": "Outcome",
                        "officer_id": "Approving officer", "completed_at": "Completed at"}), hide_index=True, width="stretch")
                    successful = stored_audit.loc[stored_audit["outcome"] == "SUCCESS"]
                    if not successful.empty:
                        latest_success = successful.iloc[0]
                        matches = (pd.Timestamp(stored_record["VL_Expiry_Date"]).date() == pd.Timestamp(latest_success["new_expiry"]).date()
                                   and stored_record.get("UPDATE_STATUS_FMS") == "UPDATED")
                        if matches:
                            st.success("Verified read-back: saved FMS expiry and UPDATED status match the latest successful update audit.")
                        else:
                            st.warning("The saved FMS record does not match the latest successful update audit. Review before making another change.")
                st.caption("This lookup does not edit data. The original Excel workbook is unchanged.")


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
            if not os.environ.get("DR13_STATE_VOLUME"):
                from dr13.live_onemotoring_ui import render_live_onemotoring
                with st.container(border=True):
                    render_live_onemotoring(worklist, data_root)
            if worklist.empty:
                st.info("No drivers to process for this worklist.")
                st.session_state.pop("onemotoring_batch", None)
            else:
                # A new list/date/filter triggers a new batch. Inspection alone does not repeat enquiries.
                signature = hashlib.sha256(worklist.to_json(date_format="iso").encode()).hexdigest()
                context = ("shared-workflow-v4", today.isoformat(), entity, window, signature,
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
                result_frame = pd.DataFrame(results)
                scenario_labels = {"renewed": "Renewed", "expired_not_eligible": "Not eligible",
                                   "pending_renewal": "Due for renewal"}
                result_frame["demo_scenario"] = result_frame["demo_scenario"].map(scenario_labels).fillna("No response")
                st.dataframe(pd.concat([result_frame[["Name", "Entity", "enquiry_status", "demo_scenario"]].rename(columns={
                    "Name": "Driver", "enquiry_status": "Enquiry outcome", "demo_scenario": "Demo fixture (not an evaluated outcome)"
                }), renewal_requirements_table(results, worklist)], axis=1), hide_index=True, width="stretch")
                st.caption("Renewal requirement values are fictional simulated portal responses. Outstanding requirements are flagged in the evaluation below but do not change its result.")

                settings = runtime.config
                evaluation_frame = evaluate_worklist(worklist, results, today, settings)
                evaluations = evaluation_frame.set_index("driver_id").to_dict("index")
                st.subheader("Evaluation")
                st.caption("Read-only decisions for this selected worklist. No reminders are sent and no FMS records are changed. "
                           "Age is calculated from DOB, using today and the FMS expiry date. MEDICAL_REQUIRED is a review flag, not proof a medical is overdue.")
                st.dataframe(evaluation_frame[["Driver", "Entity", "Result", "Reason", "Next action", "Flags"]].replace({"Flags": {"": "None"}}), hide_index=True, width="stretch")

                by_id = {row["driver_id"]: row for row in results}
                driver_id = st.selectbox("Inspect a processed driver", list(by_id), key="lookup_driver",
                                         format_func=lambda key: f"{by_id[key]['Name']} ({by_id[key]['Entity']})")
                response = by_id[driver_id]
                evaluation = evaluations[driver_id]
                st.write(f"**Evaluation: {evaluation['Result']}**")
                st.write(evaluation['Reason'])
                st.write(f"Next action: {evaluation['Next action']}")
                age_today = evaluation["Age today"]
                age_expiry = evaluation["Age at FMS expiry"]
                st.caption(f"Age today: {int(age_today) if pd.notna(age_today) else 'Unknown'}; "
                           f"age at FMS expiry: {int(age_expiry) if pd.notna(age_expiry) else 'Unknown'}. "
                           f"Flags: {evaluation['Flags'] or 'None'}.")
                if response["html"]:
                    parsed = response["parsed"]
                    st.write("**Fields extracted from the response**")
                    st.caption("These are the portal statements used by the evaluation above.")
                    st.write(f"Renewal eligibility: **{parsed.eligibility}**")
                    st.write("Information date: " + (parsed.information_date.strftime("%d %b %Y")
                                                  if parsed.information_date else "Unknown"))
                    if parsed.licences:
                        st.dataframe(pd.DataFrame([{
                            "Licence type": licence.licence_type, "Licence status": licence.status,
                            "Expiry date": licence.expiry_date.strftime("%d %b %Y") if licence.expiry_date else "Unknown",
                        } for licence in parsed.licences]), hide_index=True, width="stretch")
                    for issue in parsed.issues:
                        st.warning(issue)
                    st.write("**Retrieved simulated portal response**")
                    st.caption(f"Demo fixture: {scenario_labels[response['demo_scenario']]}. "
                               "This fixture is illustrative.")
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
                tpp_context = ("tpp-v1", today.isoformat(), entity, window,
                               hashlib.sha256(worklist.to_json(date_format="iso").encode()).hexdigest())
                cached_tpp = st.session_state.get("tpp_batch")
                if prepared_mode:
                    st.session_state["tpp_batch"] = {"context": tpp_context, "results": prepared["tpp_responses"]}
                elif cached_tpp is None or cached_tpp["context"] != tpp_context:
                    st.session_state["tpp_batch"] = {"context": tpp_context,
                                                    "results": check_tpp_worklist(worklist, today)}
                tpp_results = st.session_state["tpp_batch"]["results"]
                st.dataframe(tpp_table(tpp_results), hide_index=True, width="stretch")
                st.subheader("Combined licence evaluation")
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
                st.dataframe(combined_results.drop(columns=["driver_id"]), hide_index=True, width="stretch")
                st.caption("PoC assumption: accepted driving licence classes are "
                           + ", ".join(settings.get("dr13.accepted_dl_classes") or []) + ". "
                   
                           "A ready-for-review result is not officer approval.")
                tpp_by_id = {row["driver_id"]: row for row in tpp_results}
                tpp_id = st.selectbox("Inspect a TPP response", list(tpp_by_id), key="tpp_driver",
                                      format_func=lambda key: f"{tpp_by_id[key]['Name']} ({tpp_by_id[key]['Entity']})")
                tpp_response = tpp_by_id[tpp_id]
                st.caption(f"Simulated enquiry date: {tpp_response['queried_on']:%d %b %Y}. "
                           "This is the enquiry date, not an information date stated by the portal.")
                if tpp_response["html"]:
                    st.html(tpp_response["html"])
                    for issue in tpp_response["parsed"].issues:
                        st.warning(issue)
                    with st.expander("Inspect the TPP HTML"):
                        st.code(tpp_response["html"], language="html")
                else:
                    st.warning(f"No driving licence response available: {tpp_response['enquiry_status']}.")
            st.info("Evaluation does not update FMS. Use Officer review for the final approval and simulated update.")

        if not storage_connection or moobicast_tab.open:
            with moobicast_tab:
                st.subheader("Moobicast simulated reminders")
                st.caption("Local simulation only. No real SMS is sent and no FMS records are changed.")
                st.write("The first SMS is provisionally scheduled 60 days before expiry. A past schedule date does not mean a message was sent; "
                         "catch-up sending has not been enabled.")
                if worklist.empty:
                    st.info("No drivers in this worklist.")
                else:
                    previews = reminder_preview(worklist, combined_results, today, settings)
                    candidates = previews.loc[previews["Preview result"] == "Reminder candidate"]
                    st.write(f"**{len(candidates)} reminder candidates** from {len(previews)} selected drivers.")
                    reminder_filter = st.selectbox(
                        "Filter reminder list",
                        ["All drivers", "Reminder candidate", "Officer review", "Excluded / officer review"],
                        key="reminder_filter",
                    )
                    visible_previews = (previews if reminder_filter == "All drivers" else
                                        previews.loc[previews["Preview result"] == reminder_filter])
                    st.caption(f"Showing {len(visible_previews)} of {len(previews)} drivers.")
                    st.dataframe(visible_previews.drop(columns=["driver_id", "Message preview"]),
                                 hide_index=True, width="stretch")
                    if candidates.empty:
                        st.info("No reminder candidates pass the current checks. Try a longer expiry window to inspect more demo scenarios.")
                    else:
                        drafts = candidates.set_index("driver_id").to_dict("index")
                        preview_id = st.selectbox("Inspect a draft reminder", list(drafts), key="reminder_driver",
                                                 format_func=lambda key: f"{drafts[key]['Driver']} ({drafts[key]['Entity']})")
                        st.write("**SMS message preview**")
                        st.text(drafts[preview_id]["Message preview"])
                        st.caption("A reminder candidate is not an instruction to send today. Check the planned date above.")

                sms_database = data_root / "moobicast" / "messages.sqlite3"
                if not worklist.empty and not candidates.empty:
                    st.caption("For the presentation, you can simulate sending the selected draft regardless of its planned date. "
                               "This is recorded as a demo send, not an on-schedule reminder. Eligibility checks still apply.")
                    if st.button("Send selected draft for demo", key="send_demo_sms"):
                        try:
                            sent = send_simulated_reminders(worklist, combined_results, today, settings,
                                                            sms_database, demo_driver_id=preview_id)
                            if sent["new"]:
                                st.success("Selected draft recorded as a simulated demo send. No real SMS was sent.")
                            else:
                                st.info("This reminder was already recorded; no duplicate was created.")
                        except (OSError, ValueError, sqlite3.Error) as error:
                            st.error(f"Could not save the demo message: {error}")
                due_count = 0 if worklist.empty else int(((previews["Preview result"] == "Reminder candidate") &
                                                         (previews["First SMS planned date"] == today)).sum())
                st.caption(f"{due_count} eligible first reminders scheduled today. Sending uses all due candidates in the selected worklist, not the display filter.")
                if st.button("Send simulated reminders due today", disabled=due_count == 0, key="send_simulated_sms"):
                    try:
                        sent = send_simulated_reminders(worklist, combined_results, today, settings, sms_database)
                        st.success(f"{sent['new']} new simulated messages saved; {sent['already_recorded']} already recorded and skipped.")
                    except (OSError, ValueError, sqlite3.Error) as error:
                        st.error(f"Could not save simulated reminders: {error}")
                st.subheader("Simulated message history")
                history = simulated_message_history(sms_database, records)
                if history.empty:
                    st.info("No simulated messages recorded for the selected entities.")
                else:
                    st.dataframe(history, hide_index=True, width="stretch")

                st.subheader("Follow-up action plan")
                st.caption("Routine follow-ups for active pending-renewal drivers in the selected worklist. "
                           "Other cases retain their evaluation-specific officer-review or exit route. "
                           "These are plans only: no calls, contact attempts or recovery actions are performed.")
                if worklist.empty:
                    st.info("No drivers to plan follow-ups for.")
                else:
                    followup_database = data_root / "analytics" / "followups.sqlite3"
                    followup_history = read_followup_history(followup_database)
                    followups = with_recorded_outcomes(followup_plan(worklist, combined_results, today, settings), followup_history)
                    if followups.empty:
                        st.info("No routine follow-ups for this worklist. Check the combined evaluation for other review routes.")
                    else:
                        followup_filter = st.selectbox("Filter follow-up timing", ["All planned actions", "Due today", "Upcoming",
                                                       "Date passed — completion unknown", "Date passed — outcome recorded"], key="followup_filter")
                        visible_followups = followups if followup_filter == "All planned actions" else followups.loc[followups["Timing"] == followup_filter]
                        st.dataframe(visible_followups.drop(columns=["Plan ID", "driver_id"]), hide_index=True, width="stretch")
                        st.caption("A past date alone does not establish whether an action was performed. "
                                   "Relief/NOK contact relationships and vehicle-return calculations are not implemented yet.")

                        recordable = followups.loc[followups["Due date"] <= today]
                        if not recordable.empty:
                            st.write("**Record a simulated follow-up outcome**")
                            plan_by_id = recordable.set_index("Plan ID").to_dict("index")
                            plan_id = st.selectbox("Follow-up action", list(plan_by_id), key="outcome_plan",
                                format_func=lambda key: f"{plan_by_id[key]['Driver']} — {plan_by_id[key]['Action']} ({plan_by_id[key]['Due date']})")
                            # Outside the form so choices change immediately with the selected action.
                            outcome = st.selectbox("Outcome", OUTCOMES[plan_by_id[plan_id]["Action"]], key=f"followup_outcome_{plan_id}")
                            with st.form("record_followup"):
                                officer = st.text_input("Officer name", key="followup_officer")
                                note = st.text_area("Simulated follow-up notes", key="followup_note")
                                submitted = st.form_submit_button("Save simulated outcome")
                            if submitted:
                                try:
                                    added = record_followup_outcome(followup_database, worklist, combined_results,
                                        today, settings, plan_id, officer, outcome, note)
                                    st.success("Simulated outcome saved." if added else "This outcome is already recorded; no duplicate created.")
                                    if outcome == "Driver says renewed":
                                        st.info("Portal recheck required. Use the recheck section below. The claim alone does not change the simulator or FMS.")
                                except (ValueError, OSError, sqlite3.Error) as error:
                                    st.error(str(error))
                    st.write("**Recorded follow-up history**")
                    recorded = read_followup_history(followup_database)
                    if recorded.empty:
                        st.info("No follow-up outcomes recorded yet.")
                    else:
                        recorded = recorded.loc[recorded["entity"].isin(entities)]
                        st.dataframe(recorded[["driver", "entity", "action", "due_date", "officer", "outcome", "note", "status", "recorded_at"]],
                                     hide_index=True, width="stretch")
                    st.caption("All entries describe simulated activity. Renewal claims need the portal recheck below. "
                               "No case is closed and no FMS record is updated by this form.")

                st.subheader("Recheck a reported renewal")
                claim_database = data_root / "analytics" / "followups.sqlite3"
                outstanding = pending_rechecks(claim_database)
                if not outstanding.empty:
                    outstanding = outstanding.loc[outstanding["driver_id"].isin(records["driver_id"])]
                if outstanding.empty:
                    st.info("No outstanding renewal claims for the selected entities.")
                else:
                    claims_by_id = outstanding.set_index("event_id").to_dict("index")
                    claim_id = st.selectbox("Renewal claim to recheck", list(claims_by_id), key="recheck_claim",
                        format_func=lambda key: f"{claims_by_id[key]['driver']} — {claims_by_id[key]['recorded_on']} ({claims_by_id[key]['action']})")
                    claim = claims_by_id[claim_id]
                    driver_row = records.loc[records["driver_id"] == claim["driver_id"]].iloc[0].to_dict()
                    with st.expander("Demo control: change the fictional portal response"):
                        current_scenario = selected_scenario(driver_row, scenario_settings(scenario_database))
                        choice = st.selectbox("OneMotoring demo scenario", list(SCENARIOS), index=list(SCENARIOS).index(current_scenario),
                                              format_func=lambda key: SCENARIOS[key], key=f"recheck_scenario_{claim_id}")
                        st.caption("Changing this setting is an explicit simulator action, not evidence supplied by the driver. Use the recheck below to retrieve the new response. TPP and age checks are unaffected.")
                        if st.button("Apply demo portal scenario", key="apply_demo_scenario"):
                            set_demo_scenario(scenario_database, driver_row, choice)
                            st.session_state.pop("onemotoring_batch", None)
                            st.rerun()
                    if st.button("Recheck OneMotoring and TPP", key="run_portal_recheck"):
                        try:
                            checked = recheck_claim(data_root, records, int(claim_id), today,
                                runtime.config)
                            st.success(f"Recheck saved: {checked['outcome']}")
                            st.write(checked["reason"])
                            st.session_state.pop("onemotoring_batch", None)
                        except (ValueError, OSError, sqlite3.Error) as error:
                            st.error(str(error))
                checked_claims = read_rechecks(claim_database)
                if not checked_claims.empty:
                    checked_claims = checked_claims.loc[checked_claims["driver_id"].isin(records["driver_id"])]
                    st.write("**Saved recheck results**")
                    st.dataframe(checked_claims.drop(columns=["driver_id"]), hide_index=True, width="stretch")
                st.caption("Original claims remain in the follow-up history. Unchanged or unclear results stay available for another recheck. Ready or escalated results leave this queue on refresh. "
                           "An unchanged expiry remains pending; unclear results need review. No approval or FMS update occurs.")

        if not storage_connection or review_tab.open:
            with review_tab:
                if "officer_decision_feedback" in st.session_state:
                    st.success(st.session_state.pop("officer_decision_feedback"))
                decisions = decision_history(data_root)
                if worklist.empty:
                    st.info("No drivers in the selected worklist to review.")
                else:
                    def on_officer_decision(case, decision, officer, note, evidence_confirmed, medical_confirmed):
                        try:
                            result = submit_decision(data_root,case["driver_id"],case["old_expiry"].isoformat(),
                                case["new_expiry"].isoformat(),today,settings,decision=decision,officer=officer,note=note,
                                evidence_confirmed=evidence_confirmed,medical_confirmed=medical_confirmed)
                            st.session_state["officer_decision_feedback"] = (
                                "Simulated FMS updated and renewal case closed." if result["status"] == "UPDATED"
                                else "Proposal rejected and reason saved. FMS is unchanged; the renewal case stays open.")
                            st.session_state.pop("onemotoring_batch",None)
                            st.session_state.pop("tpp_batch",None)
                            st.rerun()
                        except (ValueError,PermissionError,RuntimeError,OSError,sqlite3.Error) as error:
                            st.error(f"Decision could not complete: {error}. If an update was interrupted, retry the same reviewed request.")
                    review_cases = officer_review_cases(worklist, results, tpp_results, today, settings)
                    if not decisions.empty:
                        rejected_keys = {(row["driver_id"], row["old_expiry"], row["new_expiry"]) for row in decisions.to_dict("records") if row["status"] == "REJECTED"}
                        for case in review_cases:
                            if case["old_expiry"] and case["new_expiry"] and (case["driver_id"],case["old_expiry"].isoformat(),case["new_expiry"].isoformat()) in rejected_keys:
                                case["ready"] = False
                                case["Combined result"] = "OFFICER_REJECTED"
                                case["Reason"] = "Officer rejected this proposed expiry change. See saved decision history."
                    render_officer_review(review_cases,on_decision=on_officer_decision)
                st.write("**Saved officer decisions**")
                if decisions.empty:
                    st.caption("No decisions recorded yet.")
                else:
                    decisions=decisions.loc[decisions["driver_id"].isin(records["driver_id"])]
                    st.dataframe(decisions.drop(columns=["operation_id","driver_id"]),hide_index=True,width="stretch")
                    pending_decisions = decisions.loc[decisions["status"] == "PENDING"]
                    if not pending_decisions.empty:
                        st.warning("An approved operation is incomplete. Resume it to finish the update/audit and closure; do not create another approval.")
                        resume_by_id = pending_decisions.set_index("operation_id").to_dict("index")
                        resume_id = st.selectbox("Pending operation",list(resume_by_id),key="resume_officer_operation")
                        if st.button("Resume saved approved operation",key="resume_officer_update"):
                            saved = resume_by_id[resume_id]
                            try:
                                result = submit_decision(data_root,saved["driver_id"],saved["old_expiry"],saved["new_expiry"],today,
                                    runtime.config,
                                    decision="APPROVE",officer=saved["officer"],note=saved["note"],evidence_confirmed=True,medical_confirmed=True)
                                st.session_state["officer_decision_feedback"] = "Saved approved operation completed. Simulated FMS and case closure are up to date."
                                st.session_state.pop("onemotoring_batch",None)
                                st.rerun()
                            except (ValueError,PermissionError,RuntimeError,OSError,sqlite3.Error) as error:
                                st.error(f"Could not resume operation: {error}")

    if not storage_connection or outstanding_tab.open:
        with outstanding_tab:
            st.subheader("Outstanding renewal cases")
            st.caption("All saved OPEN cases for the selected entities, including cases outside the expiry window. "
                       "The expiry-window control only labels their position here; it does not hide them. "
                       "Only drivers previously observed by this PoC appear; this is not a complete historical FMS backlog.")
            outstanding = outstanding_worklist(data_root, records, today, window, entities)
            if outstanding.empty:
                st.info("No saved open cases for these entities.")
            else:
                st.write(f"**{len(outstanding)} open renewal cases**, including "
                         f"{int((outstanding['Window position'] == 'Past expiry').sum())} past expiry.")
                outstanding_filter = st.selectbox("Filter outstanding cases", ["All open cases", "Outside selected expiry window", "Recheck needed"], key="outstanding_filter")
                visible = outstanding
                if outstanding_filter == "Outside selected expiry window":
                    visible = visible.loc[visible["Window position"] != "Within selected window"]
                elif outstanding_filter == "Recheck needed":
                    visible = visible.loc[visible["Freshness"] != "Checked today"]
                st.dataframe(visible.drop(columns=["driver_id"]), hide_index=True, width="stretch")
                st.caption("Scheduled and demo SMS counts are separate. Follow-up entries include recorded attempts, not confirmed successful contacts. "
                           "A saved renewal result does not close a case; closure remains a later explicit step.")

    if not storage_connection or history_tab.open:
        with history_tab:
            st.subheader("Saved simulated case history")
            st.caption("History starts when this feature runs. It is not a reconstruction of earlier sessions. "
                       "A detected renewal date is when we first observed a later expiry, not the actual renewal date.")
            saved_cases, saved_events = read_history(data_root / "analytics" / "case_history.sqlite3")
            if saved_cases.empty:
                st.info("No case observations saved yet.")
            else:
                saved_cases = saved_cases.loc[saved_cases["entity"].isin(entities)]
                saved_events = saved_events.loc[saved_events["case_id"].isin(saved_cases["case_id"])]
                st.write(f"**{len(saved_cases)} saved renewal cases; {len(saved_events)} observations.**")
                st.dataframe(saved_cases, hide_index=True, width="stretch")
                st.write("**Observation history**")
                st.dataframe(saved_events.drop(columns=["payload"]), hide_index=True, width="stretch")
                st.caption("Each observation also saves driver characteristics, parsed portal fields, response HTML and evaluation reasons. "
                           "Messages remain in the separate Moobicast history, linked by driver ID and licence expiry. "
                           "Cases remain open until a later explicit closure step.")

    if not storage_connection or insights_tab.open:
        with insights_tab:
            render_insights(insights_data(data_root, entities), today, entities)
