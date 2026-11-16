"""The demo's sidebar: the Live / Simulation switch and, in Simulation, the controls that move through days (see dr10_sim/worlds.py).

    Live         what an officer works on: today in Singapore, with the history simulated from 25 Oct 2026. Only today can be changed.
    Simulation   a sandbox with the same history: any day can be shown and changed, and Restart simulation puts it back as it started.

When the app starts, the history is simulated once in the background (a fresh start each time); the pages wait for it.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import streamlit as st

from cdg_common.dates import parse_any
from dr10.context import build_context
from dr10_sim.reader import TruthReader
from dr10_sim.worlds import Worlds

_WORLDS: dict[str, Worlds] = {}                                       # one per data folder, for the life of the app process


def _build(root: str, run_date: str):
    return lambda: build_context(root=root, run_date=run_date, llm=TruthReader(root))


def today_in_singapore():
    return datetime.now(ZoneInfo("Asia/Singapore")).date()


def _worlds(root: str) -> Worlds:
    if root not in _WORLDS:
        first = parse_any(str(build_context(root=root).config.get("sim.mock_data_as_of", "2026-10-25")))
        worlds = _WORLDS[root] = Worlds(root, _build, first, seed=int(os.environ.get("DR10_SIM_SEED", "3")))
        threading.Thread(target=worlds.prepare, args=(today_in_singapore(),), daemon=True).start()
    return _WORLDS[root]


def _use(root, day, label: str) -> None:
    """Point this session's pages at a world's data folder and day."""
    if (st.session_state.get("cdg_root"), st.session_state.get("cdg_run_date")) != (str(root), day.isoformat()):
        st.session_state["cdg_generation"] = st.session_state.get("cdg_generation", 0) + 1
    st.session_state.update(cdg_root=str(root), cdg_run_date=day.isoformat(), cdg_date_label=label, cdg_read_only=False)


def sidebar() -> bool:
    """Draw the sidebar. Returns False while the history is still being built (the page then shows progress instead)."""
    worlds, today = _worlds(os.environ["CDG_DATA_ROOT"]), today_in_singapore()
    progress = worlds.progress
    if not progress["ready"]:
        st.title("Preparing the demo")
        if progress["error"]:
            st.error(f"The history could not be built: {progress['error']}")
            return False
        done, total = progress["done"], max(progress["total"], 1)
        now = f" (now {parse_any(progress['day']):%d %b})" if progress["day"] else ""
        st.progress(done / total, text=f"Simulating the history from {worlds.first_day:%d %b %Y} to today: {done} of {total} days{now}. "
                                       "This happens once each time the app starts.")
        time.sleep(3)
        st.rerun()

    world = st.sidebar.segmented_control("World", ["Live", "Simulation"], default="Live", key="cdg_world", width="stretch") or "Live"
    if world == "Live":
        worlds.catch_up_live(today)
        _use(worlds.live, worlds.live_day(), "Today in Singapore")
        st.sidebar.caption("The system as it is today, with its history since 25 Oct 2026. Only today can be changed.")
        st.sidebar.divider()
        return True

    shown = worlds.sim_day()
    _use(worlds.sim, shown, "Simulation date")
    st.info(f"**Simulation · {shown.day} {shown:%b %Y}**. A practice copy: anything done here leaves Live untouched. "
            "Use Live in the sidebar to get back to today.", icon=":material/science:")
    officers = st.sidebar.toggle("Simulated officers work the queue", value=False, key="sim_officers",
                                 help="On: on each simulated day, simulated officers approve and send back cases. Off: cases wait for you.")

    def move(target, label):
        with st.sidebar.status(label, expanded=False) as status:
            worlds.sim_go_to(target, officers, lambda day: status.update(label=f"Simulating {day:%d %b %Y}"))
        st.rerun()

    pick = st.sidebar.date_input("Show the simulation on", value=shown, min_value=worlds.first_day, max_value=today + timedelta(days=60),
                                 key="sim_day_pick", help="Days up to today open instantly. Going forward from a changed day, or past today, "
                                                         "simulates the days in between (about 15 seconds each).")
    if st.sidebar.button("Go to this date", key="sim_go", disabled=pick == shown, width="stretch"):
        move(pick, f"Going to {pick:%d %b %Y}")
    one, week = st.sidebar.columns(2)
    if one.button("Next day", key="sim_day", width="stretch"):
        move(shown + timedelta(days=1), "Next day")
    if week.button("Next week", key="sim_week", width="stretch"):
        move(shown + timedelta(days=7), "Next week")
    with st.sidebar.popover("Restart simulation", width="stretch"):
        st.markdown("Puts the simulation back as it started: the history up to today, with every change made here undone. Live is not affected.")
        if st.button("Restart now", key="sim_restart", type="primary"):
            worlds.restart_sim(today)
            st.rerun()
    st.sidebar.divider()
    return True
