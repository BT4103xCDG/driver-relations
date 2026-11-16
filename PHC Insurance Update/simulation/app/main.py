"""The simulation demo app: the team's officer review app, used as it is, plus the email exchange and buttons that move the simulation on.

    streamlit run "PHC Insurance Update/simulation/app/main.py"

    Officer review   src/dr10/app/main.py, run unchanged as a page (its changes show up here automatically)
    Emails           the department <-> driver exchange: filterable, click an email to open its conversation and attachments
    sidebar          Live (today, history since 25 Oct 2026) or Simulation (any day, changeable, Restart simulation)

Data: CDG_DATA_ROOT, default ./.data_scenario (the scenario data, not the normal demo data). Start a scenario from the sidebar or with
scripts/run_scenario.py; the app's run date follows the simulated day.
"""
import os
import sys
from pathlib import Path

import streamlit as st

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]                                             # PHC Insurance Update
for path in (PROJECT / "src", PROJECT.parent / "Common", PROJECT / "simulation", HERE):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
os.environ.setdefault("CDG_DATA_ROOT", str(PROJECT.parent / ".data_scenario"))

import controls                                                       # noqa: E402

page = st.navigation([
    st.Page(PROJECT / "src" / "dr10" / "app" / "main.py", title="Officer review", icon="📋", url_path="review", default=True),
    st.Page(HERE / "emails_page.py", title="Emails", icon="✉️", url_path="emails"),
])
if controls.sidebar():                                               # False while the history is still being built
    page.run()
