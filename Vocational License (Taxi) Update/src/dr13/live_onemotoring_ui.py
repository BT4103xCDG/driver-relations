"""Streamlit panel for live OneMotoring checks of Real Drivers (a person solves each CAPTCHA)."""
from dataclasses import replace
from pathlib import Path

import pandas as pd
import streamlit as st

from cdg_common.dates import parse_any
from .activity_steps import renewal_requirements_table
from .fms_setup import REAL_DRIVERS_ENTITY
from .portal_parser import parse_onemotoring_response
from . import live_onemotoring as live

def _real_drivers(worklist: pd.DataFrame) -> pd.DataFrame:
    if worklist.empty:
        return worklist
    entity = worklist["Entity"].astype("string").str.strip().str.upper()
    return worklist.loc[entity.eq(REAL_DRIVERS_ENTITY.upper())]


def _parsed(item: dict):
    """Read the live page with the same parser as the simulated responses.

    The live site lays the renewal requirements out as one row across, which the
    parser does not read, so those four values come from the portal's JSON instead.
    """
    if not item.get("html"):
        return None
    parsed = parse_onemotoring_response(item["html"])
    done = {"Completed": True, "Required": False}
    return replace(parsed, medical_check_completed=done.get(item.get("medical")),
                   fitness_assessment_completed=done.get(item.get("fitness_assessment")),
                   medisave_completed=done.get(item.get("medisave")),
                   refresher_course_completed=done.get(item.get("refresher_course")))


def renewal_label(parsed, fms_expiry) -> str:
    """The simulated table's labels, worked out from what the live portal said.

    Not eligible: the portal says so. Due for renewal: the portal says the driver is due.
    Renewed: the TDVL expiry on the portal is later than the FMS expiry.
    """
    if parsed is None:
        return "No response"
    if parsed.eligibility == "Not eligible":
        return "Not eligible"
    if parsed.due_for_renewal:
        return "Due for renewal"
    if not parsed.licences:
        return "No record"
    tdvl = [licence.expiry_date for licence in parsed.licences
            if licence.expiry_date and ("TDVL" in licence.licence_type.upper()
                                        or "TAXI DRIVER" in licence.licence_type.upper())]
    if len(tdvl) == 1 and fms_expiry and tdvl[0] > fms_expiry:
        return "Renewed"
    if parsed.due_for_renewal is False:
        return "Not due for renewal"
    return "Unknown"


def _results_frame(results: list[dict], worklist: pd.DataFrame) -> pd.DataFrame:
    """Same columns as the simulated OneMotoring table below it."""
    by_id = worklist.set_index("driver_id") if not worklist.empty else pd.DataFrame(columns=["Entity", "VL_Expiry_Date"])
    entity = by_id["Entity"].to_dict()
    fms_expiry = by_id["VL_Expiry_Date"].map(parse_any).to_dict()
    responses = [{"driver_id": item["driver_id"], "parsed": _parsed(item)} for item in results]
    left = pd.DataFrame([{"Driver": item["Name"], "Entity": entity.get(item["driver_id"], REAL_DRIVERS_ENTITY),
                          "Enquiry outcome": item["outcome"],
                          "Demo fixture (not an evaluated outcome)": renewal_label(row["parsed"], fms_expiry.get(item["driver_id"]))}
                         for item, row in zip(results, responses)])
    return pd.concat([left, renewal_requirements_table(responses, worklist)], axis=1)


def render_live_onemotoring(worklist: pd.DataFrame, data_root: Path) -> None:
    base = Path(data_root) / "onemotoring_live"
    st.subheader("Live OneMotoring check (Real Drivers only)")
    st.caption("Opens the real OneMotoring site in a browser window on this computer. For each Real Driver in "
               "the worklist above it fills NRIC and date of birth, waits for you to tick the CAPTCHA, submits, "
               "saves the result, then presses Reset and moves to the next driver. Nothing is written to FMS.")
    drivers = _real_drivers(worklist)
    folder = live.latest_session(base)
    status, results = live.session_state(folder) if folder else ({}, [])
    running = status.get("state") in {"starting", "running"}

    start, stop = st.columns([3, 1])
    usable = drivers.loc[drivers["NRIC"].notna() & drivers["DOB"].notna()] if not drivers.empty else drivers
    with start:
        clicked = st.button(f"Open OneMotoring and check {len(usable)} Real Driver(s)", key="live_om_start",
                            disabled=running or usable.empty, type="primary")
    with stop:
        if st.button("Stop", key="live_om_stop", disabled=not running):
            live.request_stop(folder)
            st.toast("Stopping after the current driver.")
    if drivers.empty:
        st.info("No Real Drivers in this worklist. Choose 'All entities' or 'Real Drivers' and a longer window in the sidebar.")
    elif len(usable) < len(drivers):
        st.warning(f"{len(drivers) - len(usable)} Real Driver(s) skipped: missing NRIC or date of birth.")
    if clicked:
        try:
            payload = [{"driver_id": row["driver_id"], "name": row["Name"], "nric": str(row["NRIC"]).strip().upper(),
                        "dob": pd.Timestamp(row["DOB"]).date().isoformat()} for row in usable.to_dict("records")]
            folder = live.start_session(base, payload)
            running = True
        except ImportError:
            st.error("Playwright is not installed. Run: .venv/Scripts/python -m pip install playwright")
            return
        except OSError as error:
            st.error(f"Could not start the browser session: {error}")
            return

    if folder is None:
        return

    @st.fragment(run_every=2 if running else None)
    def progress():
        status, results = live.session_state(folder)
        state = status.get("state", "unknown")
        done, total = status.get("done", 0), status.get("total", 0)
        if state in {"starting", "running"}:
            current = status.get("current") or {}
            st.progress(done / total if total else 0.0,
                        text=f"{done} of {total} done. " + (f"Now: {current['name']}. " if current else "")
                             + (status.get("message") or ""))
        elif state == "finished":
            st.success(f"Finished: {done} of {total} drivers checked ({status.get('finished_at', '')}).")
        elif state == "stopped":
            st.warning(f"Stopped: {status.get('message', '')} {done} of {total} checked before stopping.")
        elif state == "failed":
            st.error(f"The browser session failed: {status.get('message', '')}")
        if results:
            st.dataframe(_results_frame(results, worklist), hide_index=True, width="stretch")
            checked = [r for r in results if r.get("html")]
            if checked:
                by_id = {r["driver_id"]: r for r in checked}
                pick = st.selectbox("Show the portal result for", list(by_id), key="live_om_pick",
                                    format_func=lambda key: by_id[key]["Name"])
                st.html(by_id[pick]["html"])
                with st.expander("Raw portal response (JSON)"):
                    st.json(by_id[pick].get("raw") or {})
        if state not in {"starting", "running"} and running:
            st.rerun()  # Stop polling and re-enable the start button.

    progress()
    st.caption(f"Saved in {folder}")
