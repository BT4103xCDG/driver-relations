"""DL-4 first increment: deterministic mock HTML, never a live portal request."""
from dataclasses import dataclass, replace
from datetime import date
import hashlib
from html import escape

from cdg_common.adapters import OneMotoringClient
from cdg_common.dates import add_months, parse_any
from cdg_common.nric import normalize
from .fms_setup import REAL_DRIVERS_ENTITY


RENEWAL_CHECKS = ("Medical Check", "Assessment of Fitness to Drive", "MediSave", "Refresher Course")


@dataclass(frozen=True)
class PortalFixture:
    nric: str
    dob: date
    licence_type: str
    licence_status: str
    expiry: date
    eligibility_message: str
    due_for_renewal: bool = False
    completed_checks: tuple[str, ...] = ()


def demo_completed_checks(fms_record: dict) -> tuple[str, ...]:
    """Stable fictional mix per driver; these are not actual driver records.

    A driver due for renewal has not finished at least one of medical check,
    fitness assessment or MediSave. The refresher course varies independently.
    """
    digest = hashlib.sha256(f"dr13-demo-checks-v1|{fms_record.get('driver_id')}".encode()).digest()
    completed = [check for index, check in enumerate(RENEWAL_CHECKS) if digest[index] % 2]
    required = RENEWAL_CHECKS[:3]
    if all(check in completed for check in required):
        completed.remove(required[digest[4] % len(required)])
    return tuple(completed)


def renewed_demo_fixture(fms_record: dict) -> PortalFixture:
    """Invent a demo outcome from identity/current expiry, ignoring FMS's stored LTA fields.

    The twelve-month extension is a demonstration choice, not an LTA renewal rule.
    """
    dob, expiry = parse_any(fms_record.get("DOB")), parse_any(fms_record.get("VL_Expiry_Date"))
    identifier = fms_record.get("NRIC")
    if dob is None or expiry is None or identifier is None:
        raise ValueError("A driver identifier, DOB and FMS expiry are needed for this demo")
    identifier = normalize(str(identifier))
    if not identifier:
        raise ValueError("A driver identifier is required")
    return PortalFixture(identifier, dob, "Taxi Driver's Vocational Licence (TDVL)",
                         "Valid", add_months(expiry, 12),
                         "You are not due for renewal of vocational licenses")


def expired_demo_fixture(fms_record: dict) -> PortalFixture:
    """Not eligible for renewal: the expiry still matches FMS and the licence stays Valid until then.

    The scenario key keeps its original name so saved demo overrides remain usable.
    The fixture is assigned to a fictional driver only for demonstration.
    """
    return replace(renewed_demo_fixture(fms_record), expiry=parse_any(fms_record["VL_Expiry_Date"]),
                   # A driver due for renewal is always eligible, so a not-eligible driver is never due.
                   eligibility_message="You are not Eligible for renewal",
                   due_for_renewal=False)


def pending_demo_fixture(fms_record: dict) -> PortalFixture:
    """Valid, eligible demo response whose expiry still matches FMS."""
    return replace(renewed_demo_fixture(fms_record), expiry=parse_any(fms_record["VL_Expiry_Date"]),
                   eligibility_message="You are due for renewal of Vocational Licenses",
                   due_for_renewal=True, completed_checks=demo_completed_checks(fms_record))


def scenario_for_driver(fms_record: dict) -> str:
    """Stable demo assignment, independent of saved FMS LTA/status fields and filter order."""
    if str(fms_record.get("Entity") or "").strip().upper() == REAL_DRIVERS_ENTITY.upper():
        return "pending_renewal"  # Demo group: always shown as due for renewal.
    driver_id = fms_record.get("driver_id")
    if not driver_id:
        return "renewed"  # Preserve the standalone one-driver demonstration default.
    value = hashlib.sha256(f"dr13-demo-v1|{driver_id}".encode()).digest()[0]
    return ("renewed", "expired_not_eligible", "pending_renewal")[value % 3]


def render_result(fixture: PortalFixture | None, as_at: date) -> str:
    """Copy the plan's structural result fields; not a verified visual replica."""
    heading = ("<h3>STATUS OF VOCATIONAL LICENCE</h3>"
               f"<p style='color:#b21f2d'>The information contained herein is correct as at {as_at:%d-%m-%Y}</p>")
    if fixture is None:
        return heading + "<p>No record found</p>"
    # A licence whose expiry has passed shows as Expired, as the real portal would.
    status = "Expired" if fixture.expiry < as_at else fixture.licence_status
    # Requirements are only stated for a driver who is due for renewal.
    requirements = "" if not fixture.due_for_renewal else (
        "<h4>RENEWAL REQUIREMENTS</h4>"
        "<table style='width:100%;border-collapse:collapse' border='1' cellpadding='10'><tbody>"
        + "".join(f"<tr><th style='text-align:left'>{check}</th><td>{'Completed' if check in fixture.completed_checks else 'Required'}</td></tr>"
                  for check in RENEWAL_CHECKS)
        + "</tbody></table>")
    return (heading + "<h4>TYPE OF VOCATIONAL LICENCE</h4>"
            "<table style='width:100%;border-collapse:collapse' border='1' cellpadding='10'>"
            "<thead style='background:#bbb8ca;color:#202020'><tr><th>VL Type</th><th>Status</th><th>Expiry Date</th></tr></thead>"
            f"<tbody><tr><td>{escape(fixture.licence_type)}</td>"
            f"<td>{escape(status)}</td><td>{fixture.expiry:%d-%m-%Y}</td></tr></tbody></table>"
            f"<p>{escape(fixture.eligibility_message)}</p>" + requirements)


class MockOneMotoringClient(OneMotoringClient):
    def __init__(self, fixtures: list[PortalFixture], as_at: date):
        self.as_at = as_at
        self.registry = {(normalize(row.nric), row.dob): row for row in fixtures}
        if len(self.registry) != len(fixtures):
            raise ValueError("Duplicate mock NRIC/DOB pairs")

    def lookup(self, nric: str, dob: str) -> str:
        fixture = self.registry.get((normalize(nric), parse_any(dob)))
        return render_result(fixture, self.as_at)
