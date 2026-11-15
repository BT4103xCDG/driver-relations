"""P7 vehicle return: D-1, moved back to the working day before when D-1 is a weekend or Singapore public holiday."""
from datetime import date
from pathlib import Path
import sys

ACTIVITY = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ACTIVITY.parent / 'Common'), str(ACTIVITY / 'src')]   # repo Common/ before any vendored copy

from cdg_common.config import Config  # noqa: E402
from dr13.vehicle_returns import P7, exit_deadline, return_due  # noqa: E402

FRI_30_OCT, FRI_6_NOV = date(2026, 10, 30), date(2026, 11, 6)


def test_weekend_and_public_holiday_move_back_to_the_working_day_before():
    config = Config.load(extra_dirs=[ACTIVITY / 'config.yml'])
    cases = {date(2026, 10, 31): FRI_30_OCT,          # Saturday expiry: D-1 is Friday
             date(2026, 11, 1): FRI_30_OCT,           # Sunday expiry: D-1 Saturday -> Friday
             date(2026, 11, 2): FRI_30_OCT,           # Monday expiry: D-1 Sunday -> Friday
             date(2026, 11, 4): date(2026, 11, 3),    # Wednesday expiry: D-1 Tuesday, unchanged
             date(2026, 11, 10): FRI_6_NOV}           # Tuesday expiry: D-1 Mon 9 Nov is Deepavali (observed) -> Friday
    for expiry, due in cases.items():
        assert exit_deadline(expiry, config) == due, expiry
        assert exit_deadline(expiry) == due, expiry   # without config: shared holiday list
    assert return_due('PENDING_RENEWAL', date(2026, 11, 2), None, date(2026, 10, 25), config) == (P7, FRI_30_OCT)
