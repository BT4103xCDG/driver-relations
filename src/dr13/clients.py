"""Composition root: choose the adapter here, outside notebook/business logic."""
from pathlib import Path
from datetime import date

from cdg_common.adapters import FmsVlClient, OneMotoringClient, get_client, register
from .runtime import local_table_store
from .sim_fms import SimFmsVlClient
from .mock_onemotoring import MockOneMotoringClient, renewed_demo_fixture, expired_demo_fixture, pending_demo_fixture, scenario_for_driver


def create_fms_client(data_root: Path) -> FmsVlClient:
    register("fms_vl", "sim", SimFmsVlClient)
    return get_client("fms_vl", mode="sim", store=local_table_store(data_root))


def create_onemotoring_demo_client(fms_record: dict, as_at: date, *, scenario: str | None = None) -> OneMotoringClient:
    register("onemotoring", "sim", MockOneMotoringClient)
    fixture_factory = {"renewed": renewed_demo_fixture, "expired_not_eligible": expired_demo_fixture,
                       "pending_renewal": pending_demo_fixture}[scenario or onemotoring_demo_scenario(fms_record)]
    fixture = fixture_factory(fms_record)
    return get_client("onemotoring", mode="sim", fixtures=[fixture], as_at=as_at)


def onemotoring_demo_scenario(fms_record: dict) -> str:
    return scenario_for_driver(fms_record)


def create_tpp_demo_client(fms_record: dict, as_at: date):
    """Choose fictional QDL data independently of OneMotoring and FMS LTA fields."""
    from .mock_tpp import MockTrafficPoliceClient, TppFixture, scenario_for_driver
    from cdg_common.dates import parse_any
    scenario = scenario_for_driver(fms_record)
    fixtures = [] if scenario == "no_record" else [TppFixture(
        str(fms_record["NRIC"]), parse_any(fms_record["DOB"]), scenario.title())]
    register("traffic_police", "sim", MockTrafficPoliceClient)
    return get_client("traffic_police", mode="sim", fixtures=fixtures)
