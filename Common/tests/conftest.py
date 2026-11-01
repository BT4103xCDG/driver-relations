import pytest

from cdg_common.clock import SimClock
from cdg_common.storage import LocalTableStore


@pytest.fixture
def store(tmp_path):
    return LocalTableStore(tmp_path)


@pytest.fixture
def clock():
    return SimClock("2026-10-25T08:00:00")
