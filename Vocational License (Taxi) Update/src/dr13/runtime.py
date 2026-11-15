"""DR-10-compatible runtime conventions, with isolated DR-13 local storage.

CDG_RUN_DATE selects a business/simulation date. Audit timestamps always use
actual Singapore time. No date supplied means today's Singapore calendar date.
Building a runtime does not create data, connect remotely, or migrate storage.
"""
from dataclasses import dataclass
from datetime import date, datetime, time
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from cdg_common.clock import Clock, SimClock
from cdg_common.config import Config
from cdg_common.env import on_databricks
from cdg_common.storage import LocalTableStore, TableStore

SINGAPORE = ZoneInfo('Asia/Singapore')
PROJECT_ROOT = Path(__file__).resolve().parents[3]
ACTIVITY = Path(__file__).resolve().parents[2]      # the DR-13 folder: config.yml sits here, wherever it is deployed


class SingaporeClock(Clock):
    """Real audit clock; deliberately independent of CDG_RUN_DATE."""
    def now(self) -> datetime:
        return datetime.now(SINGAPORE).replace(microsecond=0)


def audit_now_iso() -> str:
    return datetime.now(SINGAPORE).isoformat()


def _simulation_date(value) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',value):
        raise ValueError('Simulation date must be YYYY-MM-DD (CDG_RUN_DATE)')
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ValueError('Simulation date must be a valid YYYY-MM-DD date') from error


def resolve_data_root(project_root: Path = PROJECT_ROOT, config: Config | None = None) -> Path:
    config = config or Config.load(extra_dirs=[ACTIVITY/'config.yml'])
    specific=os.environ.get('DR13_FMS_DATA_ROOT')
    if specific:
        return Path(specific).expanduser().resolve()
    from .storage_access import remote_settings
    remote = remote_settings()
    if remote and remote.get('fms_mode') == 'local':
        return Path(remote['local_fms_root']).expanduser().resolve()
    # A verified return from cloud storage keeps its restored local data root.
    import json
    local_settings=ACTIVITY/'work'/'local_storage.json'
    if local_settings.exists():
        saved=json.loads(local_settings.read_text())
        if saved.get('verified'):
            return Path(saved['data_root']).expanduser().resolve()
    shared=os.environ.get('CDG_DATA_ROOT')
    if shared:
        # DR-10 may use the shared root directly. Keep DR-13 tables and ops isolated.
        return (Path(shared).expanduser()/'dr13').resolve()
    if on_databricks():
        return Path(config.get('databricks.local_data_dir','/tmp/cdg_dr13')).expanduser().resolve()
    path=Path(config.get('storage.local_data_dir','work/simulated_fms')).expanduser()
    return (path if path.is_absolute() else ACTIVITY/path).resolve()      # relative to the DR-13 folder


def local_table_store(root: Path) -> TableStore:
    """Same TableStore API used by DR-10; current FMS write recovery is local-only."""
    from .storage_access import backend_for_root
    backend=backend_for_root(root)
    if backend is not None:
        if getattr(backend,'settings',{}).get('fms_mode') == 'local':
            from .dr10_storage import Dr10TableStore
            return Dr10TableStore(backend,root)
        from .warehouse_backend import RemoteTableStore
        return RemoteTableStore(backend)
    return LocalTableStore(root)


@dataclass(frozen=True)
class Runtime:
    config: Config
    clock: Clock
    audit_clock: Clock
    root: Path
    store: TableStore
    simulated_date: bool

    @property
    def run_date(self) -> date:
        return self.clock.today()


def build_runtime(project_root: Path = PROJECT_ROOT, *, run_date=None, config: Config | None = None) -> Runtime:
    config = config or Config.load(extra_dirs=[ACTIVITY/'config.yml'])
    selected = run_date if run_date is not None else os.environ.get('CDG_RUN_DATE') or config.get('dr13.run_date')
    clock = (SimClock(datetime.combine(_simulation_date(selected),time(8),tzinfo=SINGAPORE))
             if selected is not None else SingaporeClock())
    root=resolve_data_root(project_root,config)
    return Runtime(config,clock,SingaporeClock(),root,local_table_store(root),selected is not None)
