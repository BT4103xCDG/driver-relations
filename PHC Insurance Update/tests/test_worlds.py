"""The demo's two worlds: Live (today only, kept between starts) and Simulation (any day, changeable, rebuilt fresh), from one history."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "simulation"))

from dr10.app.service import ReviewService                              # noqa: E402
from dr10.context import build_context                                  # noqa: E402
from dr10_sim.reader import TruthReader                                 # noqa: E402
from dr10_sim.worlds import Worlds                                      # noqa: E402

FIRST, TODAY = date(2026, 10, 25), date(2026, 10, 27)


def build(root, run_date):
    return lambda: build_context(root=root, run_date=run_date, llm=TruthReader(root))


def escalated(root, day, case_id):
    events = build(str(root), day)().casebook().events_frame()
    return ((events["case_id"] == case_id) & (events["event_type"] == "OFFICER_ESCALATED")).any()


def an_open_case(root, day):
    return next(c["case_id"] for c in build(str(root), day)().casebook().all() if c["status"] in ("NEW", "REMINDED"))


def test_live_and_simulation_share_a_history_but_not_their_changes(tmp_path):
    worlds = Worlds(tmp_path, build, FIRST, seed=3, test_pack=False)
    worlds.prepare(TODAY)
    assert worlds.progress["ready"] and worlds.baseline_days() == [FIRST, date(2026, 10, 26), TODAY]
    assert worlds.live_day() == TODAY and worlds.sim_day() == TODAY
    for world in (worlds.live, worlds.sim):                                         # today always opens with an AI / OCR mismatch to judge
        cases = ReviewService(build(str(world), "2026-10-27")(), "officer.tan").cases("In progress")
        assert ((cases["Status"] == "Needs officer review") & cases["Next action"].str.contains("ai and ocr disagree")).any()

    live_case = an_open_case(worlds.live, "2026-10-27")                          # an officer acts on Live today
    ReviewService(build(str(worlds.live), "2026-10-27")(), "officer.tan").escalate(live_case, "live change")

    worlds.sim_go_to(date(2026, 10, 26))                                         # Simulation: a past day opens as it was, and can be changed
    assert worlds.sim_day() == date(2026, 10, 26) and not escalated(worlds.sim, "2026-10-26", live_case)
    sim_case = an_open_case(worlds.sim, "2026-10-26")
    ReviewService(build(str(worlds.sim), "2026-10-26")(), "officer.tan").escalate(sim_case, "sandbox change")
    worlds.sim_go_to(TODAY)                                                      # forward from the changed day: simulated, the change kept
    assert worlds.sim_day() == TODAY and escalated(worlds.sim, "2026-10-27", sim_case)
    assert not escalated(worlds.baseline / TODAY.isoformat(), "2026-10-27", sim_case)     # the history itself is untouched
    worlds.sim_go_to(date(2026, 10, 29))                                         # past today: the future is simulated too
    assert worlds.sim_day() == date(2026, 10, 29)
    worlds.restart_sim(TODAY)
    assert worlds.sim_day() == TODAY and not escalated(worlds.sim, "2026-10-27", sim_case)

    assert escalated(worlds.live, "2026-10-27", live_case) and not escalated(worlds.live, "2026-10-27", sim_case)
    again = Worlds(tmp_path, build, FIRST, seed=3, test_pack=False)              # the app starts again a day later
    again.prepare(date(2026, 10, 28))
    assert again.live_day() == date(2026, 10, 28) and escalated(again.live, "2026-10-28", live_case)   # Live kept and brought up to date
    assert again.sim_day() == date(2026, 10, 28) and not escalated(again.sim, "2026-10-28", sim_case)  # Simulation fresh
    redeployed = Worlds(tmp_path, build, FIRST, seed=3, test_pack=False, code_version="new code")   # same disk, other code
    redeployed.prepare(date(2026, 10, 28))
    assert redeployed.live_day() == date(2026, 10, 28) and not escalated(redeployed.live, "2026-10-28", live_case)   # Live made again
