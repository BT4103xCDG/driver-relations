"""Fictional TPP responses shaped from the supplied QDL screenshot; no live access."""
from dataclasses import dataclass
from datetime import date
import hashlib
from html import escape

from cdg_common.adapters import TrafficPoliceClient
from cdg_common.dates import parse_any
from cdg_common.nric import normalize
from .fms_setup import REAL_DRIVERS_ENTITY

LIFETIME_TEXT = "Lifetime unless revoked, suspended or disqualified"


@dataclass(frozen=True)
class TppFixture:
    nric: str
    dob: date
    status: str
    classes: str = "3A"
    validity_text: str = LIFETIME_TEXT


def scenario_for_driver(driver: dict) -> str:
    if str(driver.get("Entity") or "").strip().upper() == REAL_DRIVERS_ENTITY.upper():
        return "valid"  # Demo group: a valid QDL so the renewal flow is not blocked.
    value = hashlib.sha256(f"dr13-tpp-v1|{driver['driver_id']}".encode()).digest()[0]
    return ("valid", "valid", "valid", "suspended", "revoked", "no_record")[value % 6]


def render_tpp_result(fixture: TppFixture | None) -> str:
    heading = "<h3 style='background:#06245a;color:white;padding:12px'>Qualified Driving Licence</h3>"
    if fixture is None:
        return heading + "<p>No record found</p>"
    # The screenshot number was redacted. Use an explicit placeholder, not the NRIC.
    values = [("Driving Licence Number", "SIMULATED — number omitted"),
              ("Status of Driving Licence", fixture.status),
              ("Class(es) of Driving Licence", fixture.classes),
              ("Expiry Date", fixture.validity_text)]
    return heading + "<table style='width:100%;background:#eee' cellpadding='12'>" + "".join(
        f"<tr><th style='text-align:left'>{escape(label)}</th><td>{escape(value)}</td></tr>"
        for label, value in values) + "</table>"


class MockTrafficPoliceClient(TrafficPoliceClient):
    def __init__(self, fixtures: list[TppFixture]):
        self.fixtures = {(normalize(item.nric), item.dob): item for item in fixtures}
        if len(self.fixtures) != len(fixtures):
            raise ValueError("Duplicate TPP mock identity pairs")

    def lookup_dl(self, nric: str, dob: str) -> dict | None:
        fixture = self.fixtures.get((normalize(nric), parse_any(dob)))
        return {"html": render_tpp_result(fixture)} if fixture else None
