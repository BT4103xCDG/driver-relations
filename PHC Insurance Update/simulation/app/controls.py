"""The simulation controls in the demo app's sidebar: which day it is, move it on, or start again."""
from __future__ import annotations

import os
from datetime import date

import streamlit as st

from dr10.context import build_context
from dr10_sim.main import new_scenario, run
from dr10_sim.reader import TruthReader
from dr10_sim.state import ScenarioState


def _build(root: str, run_date: str):
    return lambda: build_context(root=root, run_date=run_date, llm=TruthReader(root))


def _autostart(root: str) -> None:
    """DR10_SIM_AUTOSTART="<first day>,<seed>,<days>[,pack]" builds that scenario when there is none, e.g. on a hosted app whose disk was wiped
    by a restart. Unset (the default on a laptop), the sidebar waits for someone to start one."""
    spec = os.environ.get("DR10_SIM_AUTOSTART")
    if not spec or ScenarioState(root).data.get("last_day"):
        return
    start, seed, days, *rest = [part.strip() for part in spec.split(",")]
    with st.spinner(f"Building the demo scenario: {days} simulated days from {start} (about a minute)..."):
        ctx = new_scenario(_build(root, start), start, seed=int(seed), test_pack="pack" in rest)
        run(ctx, int(days), officers=False)


def sidebar() -> None:
    root = os.environ["CDG_DATA_ROOT"]
    _autostart(root)
    last = ScenarioState(root).data.get("last_day")
    if last:
        os.environ["CDG_RUN_DATE"] = last                             # the officer review page reads its run date from here
    st.sidebar.subheader("Simulation")
    st.sidebar.caption(f"Simulated day: **{last}**" if last else "No scenario yet: start one below.")
    officers = st.sidebar.toggle("Simulated officers work the queue", value=True, key="sim_officers",
                                 help="Off: cases wait for you to approve them on the Officer review page.")
    if last:
        one, week = st.sidebar.columns(2)
        days = 1 if one.button("Next day", key="sim_day", width="stretch") else 7 if week.button("Next week", key="sim_week", width="stretch") else 0
        if days:
            with st.spinner(f"Simulating {days} day(s)..."):
                run(_build(root, last)(), days, officers=officers)
            st.rerun()
    with st.sidebar.expander("Start a new scenario", expanded=not last):
        start = st.date_input("First day", date(2026, 10, 25), key="sim_start")
        seed = st.number_input("Seed", value=7, step=1, key="sim_seed")
        pack = st.checkbox("Include the nine CDG test documents", key="sim_pack")
        if st.button("Start (clears the scenario data)", key="sim_new"):
            new_scenario(_build(root, start.isoformat()), start.isoformat(), seed=int(seed), test_pack=pack)
            st.cache_resource.clear()                                 # the review page caches its context: the old one points at deleted files
            st.rerun()
    st.sidebar.divider()
