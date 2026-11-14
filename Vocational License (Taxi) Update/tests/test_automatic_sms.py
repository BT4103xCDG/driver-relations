"""The first SMS goes out automatically from D-60, catches up a missed date, and stops at the D-14 call stage."""
from datetime import date, timedelta
from pathlib import Path
import sys

import pandas as pd

ACTIVITY = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ACTIVITY.parent / 'Common'), str(ACTIVITY / 'src')]   # repo Common/ before any vendored copy

from cdg_common.config import Config  # noqa: E402
from dr13.activity_steps import run_automatic_steps  # noqa: E402
from dr13.mock_moobicast import MockMoobicastGateway  # noqa: E402
from dr13.reminders import build_reminder_preview  # noqa: E402

TODAY = date(2026, 10, 25)


def drivers(days_left: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    worklist = pd.DataFrame([{'driver_id': name, 'Name': name, 'Entity': 'Comfort', 'Status': 'ACTIVE', 'MOBILE1_N': '91234567',
                              'VL_Expiry_Date': TODAY + timedelta(days=days)} for name, days in days_left.items()])
    combined = pd.DataFrame([{'driver_id': name, 'Combined result': 'PENDING_RENEWAL', 'Reason': '', 'Flags': ''}
                             for name in days_left])
    return worklist, combined


def test_timing_due_catch_up_and_call_stage():
    config = Config.load(extra_dirs=[ACTIVITY / 'config.yml'])
    worklist, combined = drivers({'future': 61, 'today': 60, 'missed': 40, 'call': 14})
    timing = build_reminder_preview(worklist, combined, TODAY, config).set_index('driver_id')['Schedule timing']
    assert timing.to_dict() == {'future': 'Future', 'today': 'Due today', 'missed': 'Catch-up (date passed)',
                                'call': 'Call stage reached: no SMS'}


def test_automatic_run_sends_due_sms_once(tmp_path):
    config = Config.load(extra_dirs=[ACTIVITY / 'config.yml'])
    worklist, combined = drivers({'future': 61, 'today': 60, 'missed': 40, 'call': 14})
    first = run_automatic_steps(worklist, combined, TODAY, config, tmp_path)['first_sms']
    again = run_automatic_steps(worklist, combined, TODAY, config, tmp_path)['first_sms']
    assert (first['new'], again['new'], again['already_recorded']) == (2, 0, 2)
    assert len(MockMoobicastGateway(tmp_path / 'moobicast' / 'messages.sqlite3').all_messages()) == 2
