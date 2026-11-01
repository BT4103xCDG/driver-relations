"""Locations inside the DR-10 project folder. The folder names come from config.yml (`paths:`)."""
from pathlib import Path

import yaml

PROJECT_DIR = Path(__file__).resolve().parents[2]            # .../PHC Insurance Update
CONFIG_FILE = PROJECT_DIR / "config.yml"
_PATHS = yaml.safe_load(CONFIG_FILE.read_text()).get("paths", {})
TEST_PACK_DIR = PROJECT_DIR / _PATHS.get("test_pack_dir", "Data/Mock PHC Insurance Test Pack")     # the CDG test documents
MOCK_DATA_DIR = PROJECT_DIR / _PATHS.get("mock_data_dir", "mock_data")                              # the mock FMS records (csv) loaded by setup
