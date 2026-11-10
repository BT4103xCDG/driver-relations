"""Live OneMotoring VL status enquiries, with a person solving every CAPTCHA.

The app starts this file as its own process so Streamlit is never blocked while
someone works through the CAPTCHAs. For each driver it:
  1. fills NRIC and date of birth on the real OneMotoring page,
  2. waits for a person to tick "I'm not a robot" (nothing here solves or skips it),
  3. submits, captures the portal's JSON answer and the rendered result,
  4. presses Reset and moves to the next driver.

The app passes Real Drivers only. Progress goes to status.json and results go
to results.json in the session folder, rewritten after every driver.
"""
import argparse
from datetime import date, datetime
import json
import os
from pathlib import Path
import sys
import time
from zoneinfo import ZoneInfo

URL = ("https://onemotoring.lta.gov.sg/content/onemotoring/home/driving/"
       "vocational_licence/vocational_licence_renewal.html")
CAPTCHA_WAIT_SECONDS = 300
CAPTCHA_RETRIES = 2
SGT = ZoneInfo("Asia/Singapore")

STATUS_FILE, RESULTS_FILE, DRIVERS_FILE, STOP_FILE = "status.json", "results.json", "drivers.json", "stop"

# Outcomes recorded per driver.
RESPONSE_RECEIVED = "RESPONSE_RECEIVED"
NO_RECORD = "NO_RECORD"
CAPTCHA_REJECTED = "CAPTCHA_REJECTED"
CAPTCHA_TIMEOUT = "CAPTCHA_TIMEOUT"
PORTAL_UNAVAILABLE = "PORTAL_UNAVAILABLE"
NOT_CHECKED = "NOT_CHECKED"

_BANNER_JS = """(text) => {
  let b = document.getElementById('dr13-banner');
  if (!b) {
    b = document.createElement('div');
    b.id = 'dr13-banner';
    b.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;background:#06245a;'
      + 'color:#fff;font:600 16px/1.4 sans-serif;padding:10px 16px;text-align:center;pointer-events:none';
    document.body.appendChild(b);
  }
  b.textContent = text;
}"""


def now_iso() -> str:
    return datetime.now(SGT).isoformat(timespec="seconds")


def portal_dob(value: str) -> str:
    """FMS DOB (ISO yyyy-mm-dd) to the portal's dd-MM-yyyy."""
    return date.fromisoformat(str(value)[:10]).strftime("%d-%m-%Y")


def write_json(path: Path, data) -> None:
    """Atomic write, so the app never reads a half-written file."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def summarise(data: dict | None) -> dict:
    """Pick the fields the portal page itself displays out of its JSON answer."""
    data = data or {}
    renewal = data.get("RenewalInfos") or {}
    def flag(key):
        value = renewal.get(key)
        return None if value is None else ("Required" if value == "Y" else "Completed")
    return {
        "status_code": (data.get("status") or {}).get("statusCode"),
        "status_message": (data.get("status") or {}).get("statusMessage"),
        "licences": [{"type": item.get("type"), "status": item.get("status"), "expiry": item.get("expiryDate")}
                     for item in (data.get("vlInfos") or [])],
        "renewal_message": renewal.get("RenewalMessage"),
        "ready_for_renewal": renewal.get("isReadyForRenewal") == 1 if renewal else None,
        "medical": flag("MedInd"),
        "fitness_assessment": flag("AssessmentInd"),
        "medisave": flag("MedSaveInd"),
        "refresher_course": flag("RefresherCrsInd"),
        "refresher_hours": renewal.get("RefresherCrsHr"),
        "refresher_type": renewal.get("refresherCrsType"),
    }


class Session:
    def __init__(self, folder: Path):
        self.folder = folder
        self.drivers = read_json(folder / DRIVERS_FILE, [])
        self.results: list[dict] = []
        self.status = {"state": "starting", "pid": os.getpid(), "started_at": now_iso(),
                       "total": len(self.drivers), "done": 0, "current": None, "message": ""}

    def save(self, **changes) -> None:
        self.status.update(changes)
        write_json(self.folder / STATUS_FILE, self.status)
        write_json(self.folder / RESULTS_FILE, self.results)

    def stop_requested(self) -> bool:
        return (self.folder / STOP_FILE).exists()

    def record(self, driver: dict, outcome: str, data=None, html: str = "") -> None:
        self.results.append({"driver_id": driver["driver_id"], "Name": driver["name"], "outcome": outcome,
                             "checked_at": now_iso(), **summarise(data), "html": html, "raw": data})
        self.save(done=len(self.results))


def banner(page, text: str) -> None:
    try:
        page.evaluate(_BANNER_JS, text)
    except Exception:
        pass  # Cosmetic only.


def open_form(page) -> None:
    page.wait_for_selector("#nric", state="visible", timeout=60_000)
    page.wait_for_function("() => window.grecaptcha && typeof grecaptcha.getResponse === 'function'",
                           timeout=60_000)


# The DOB box has a date picker that wipes typed text on Escape, Tab or blur, so set it
# through the picker's own API (it is created lazily when the box is first focused).
_SET_DOB_JS = """(value) => {
  const $dob = $('#dob');
  $dob.val(value);
  if ($dob.data('datepicker')) { $dob.datepicker('update', value); $dob.datepicker('hide'); }
  $dob.trigger('change');
}"""


def fill_inputs(page, nric: str, dob: str) -> None:
    page.fill("#nric", nric)
    page.click("#dob")
    page.evaluate(_SET_DOB_JS, dob)
    if page.input_value("#dob") != dob:
        raise RuntimeError("Could not set the date of birth on the OneMotoring page")


def lookup(page, session: Session, driver: dict, position: int) -> None:
    total = len(session.drivers)
    dob = portal_dob(driver["dob"])
    fill_inputs(page, driver["nric"], dob)
    for attempt in range(CAPTCHA_RETRIES + 1):
        retry = " (CAPTCHA was rejected, please tick it again)" if attempt else ""
        banner(page, f"Driver {position} of {total}: {driver['name']}. "
                     f"Tick \"I'm not a robot\"{retry}. Submit happens automatically.")
        try:
            page.wait_for_function("() => grecaptcha.getResponse().length > 0",
                                   timeout=CAPTCHA_WAIT_SECONDS * 1000, polling=500)
        except Exception as error:
            if type(error).__name__ != "TimeoutError":
                raise
            session.record(driver, CAPTCHA_TIMEOUT)
            return
        banner(page, f"Driver {position} of {total}: {driver['name']}. Submitting...")
        # Clicking around the page while solving the CAPTCHA can make the date picker clear the DOB.
        if page.input_value("#nric") != driver["nric"] or page.input_value("#dob") != dob:
            fill_inputs(page, driver["nric"], dob)
        try:
            with page.expect_response(lambda r: "/vldatainfo" in r.url, timeout=60_000) as answer:
                page.click("#proceedBtn")
            response = answer.value
            text = response.text() if response.ok else ""
        except Exception as error:
            if type(error).__name__ != "TimeoutError":
                raise
            text = ""
        page.wait_for_function(
            "() => document.querySelector('#license-results').innerText.trim() !== 'Loading...'",
            timeout=30_000)
        html = page.inner_html("#license-results")
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = None
        code = ((data or {}).get("status") or {}).get("statusCode")
        if code == 1002 and attempt < CAPTCHA_RETRIES:
            continue  # The site already reset the CAPTCHA; ask for it again.
        outcome = {1: RESPONSE_RECEIVED, 0: NO_RECORD, 1002: CAPTCHA_REJECTED}.get(code, PORTAL_UNAVAILABLE)
        session.record(driver, outcome, data, html)
        return


def run(folder: Path) -> None:
    from playwright.sync_api import sync_playwright
    session = Session(folder)
    session.save()
    with sync_playwright() as playwright:
        browser = None
        for channel in ("msedge", "chrome", None):
            try:
                browser = playwright.chromium.launch(headless=False, channel=channel) if channel \
                    else playwright.chromium.launch(headless=False)
                break
            except Exception:
                continue
        if browser is None:
            session.save(state="failed", message="No browser could be started (tried Edge, Chrome, Chromium).")
            return
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        try:
            page.goto(URL, wait_until="domcontentloaded", timeout=60_000)
            open_form(page)
            page.locator("#license-search-form").scroll_into_view_if_needed()
            for position, driver in enumerate(session.drivers, start=1):
                if session.stop_requested():
                    break
                session.save(state="running", current={"position": position, "name": driver["name"]},
                             message="Waiting for the CAPTCHA to be ticked in the browser window.")
                lookup(page, session, driver, position)
                if position < len(session.drivers):
                    banner(page, "Resetting for the next driver...")
                    page.click("#resetBtn")  # The site reloads the page.
                    page.wait_for_load_state("domcontentloaded")
                    open_form(page)
                    page.locator("#license-search-form").scroll_into_view_if_needed()
            stopped = session.stop_requested() and len(session.results) < len(session.drivers)
            for driver in session.drivers[len(session.results):]:
                session.results.append({"driver_id": driver["driver_id"], "Name": driver["name"],
                                        "outcome": NOT_CHECKED, "checked_at": None})
            session.save(state="stopped" if stopped else "finished", current=None, finished_at=now_iso(),
                         message="Stopped from the app." if stopped else "All drivers processed.")
            if not stopped:
                banner(page, "All drivers processed. You can close this window.")
                time.sleep(3)
        except Exception as error:
            closed = "closed" in str(error).lower() or "Target" in type(error).__name__
            for driver in session.drivers[len(session.results):]:
                session.results.append({"driver_id": driver["driver_id"], "Name": driver["name"],
                                        "outcome": NOT_CHECKED, "checked_at": None})
            session.save(state="stopped" if closed else "failed", current=None, finished_at=now_iso(),
                         message="The browser window was closed." if closed else f"{type(error).__name__}: {error}")
        finally:
            try:
                browser.close()
            except Exception:
                pass


# --- Used by the app -------------------------------------------------------

def start_session(base: Path, drivers: list[dict]) -> Path:
    """Write the driver list and start the browser process. Returns the session folder."""
    import subprocess
    folder = base / datetime.now(SGT).strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True, exist_ok=False)
    write_json(folder / DRIVERS_FILE, drivers)
    write_json(folder / STATUS_FILE, {"state": "starting", "total": len(drivers), "done": 0,
                                      "started_at": now_iso(), "current": None, "message": "Opening the browser..."})
    src = Path(__file__).resolve().parent.parent
    with open(folder / "session.log", "w", encoding="utf-8") as log:
        process = subprocess.Popen([sys.executable, "-m", "dr13.live_onemotoring", str(folder)],
                                   stdout=log, stderr=subprocess.STDOUT, cwd=str(src))
    status = read_json(folder / STATUS_FILE, {})
    if status.get("state") == "starting" and "pid" not in status:
        write_json(folder / STATUS_FILE, dict(status, pid=process.pid))
    return folder


def request_stop(folder: Path) -> None:
    (folder / STOP_FILE).write_text(now_iso(), encoding="utf-8")


def latest_session(base: Path) -> Path | None:
    folders = sorted(p for p in base.glob("*") if p.is_dir()) if base.is_dir() else []
    return folders[-1] if folders else None


def session_state(folder: Path) -> tuple[dict, list[dict]]:
    status = read_json(folder / STATUS_FILE, {}) or {}
    if status.get("state") in {"starting", "running"} and status.get("pid") and not _alive(status["pid"]):
        status = dict(status, state="failed", message="The browser process ended unexpectedly. See session.log.")
    return status, read_json(folder / RESULTS_FILE, []) or []


def _alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    run(parser.parse_args().folder.resolve())
