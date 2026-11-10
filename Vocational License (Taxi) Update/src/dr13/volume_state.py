"""Databricks App storage: data stays on the app's local disk, backed up to a Unity Catalog volume.

Screens and saves run at local speed. A background thread uploads a snapshot only
after data changes, so no officer action waits for Databricks. On restart, the
latest snapshot is restored before the first page reads anything.
"""
from contextlib import closing
import io
import sqlite3
import tarfile
import tempfile
import threading
from pathlib import Path

from cdg_common.storage import LocalTableStore
from .approvals import local_write_lock
from .runtime import audit_now_iso

SNAPSHOT = 'dr13_state.tar.gz'
# Restore-time copies of earlier cloud tables are not part of the app's working data.
SKIPPED = ('cloud_backup',)


def _files(root):
    return sorted(path for path in root.rglob('*') if path.is_file()
                  and path.relative_to(root).parts[0] not in SKIPPED
                  and not path.name.endswith(('-journal', '-wal', '-shm', '.lock')))


def signature(root):
    """Cheap change check: names, sizes and modification times."""
    return tuple((str(path.relative_to(root)), path.stat().st_size, path.stat().st_mtime_ns) for path in _files(root))


def build_snapshot(root):
    """Consistent archive: FMS writers are paused and each SQLite file is copied with its backup API."""
    root = Path(root)
    buffer = io.BytesIO()
    with local_write_lock(LocalTableStore(root)), tarfile.open(fileobj=buffer, mode='w:gz') as archive, \
            tempfile.TemporaryDirectory() as scratch:
        for path in _files(root):
            name = str(path.relative_to(root))
            if path.suffix == '.sqlite3':
                copy = Path(scratch) / path.name
                with closing(sqlite3.connect(path, timeout=30)) as source, closing(sqlite3.connect(copy)) as target:
                    source.backup(target)
                archive.add(copy, arcname=name)
                copy.unlink()
            else:
                archive.add(path, arcname=name)
    return buffer.getvalue()


def extract_snapshot(data, root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
        archive.extractall(root, filter='data')


class VolumeState:
    """Restore once at startup, then back up changes every few seconds."""

    def __init__(self, root, volume_dir, client=None, interval=5.0):
        self.root = Path(root)
        self.remote = volume_dir.rstrip('/') + '/' + SNAPSHOT
        self._client = client
        self.interval = interval
        self.last_backup = None
        self.last_error = None
        self._saved = None
        self._stop = threading.Event()
        self._thread = None

    @property
    def client(self):
        if self._client is None:
            from databricks.sdk import WorkspaceClient
            # Inside a Databricks App this is the app's own service principal.
            self._client = WorkspaceClient()
        return self._client

    def restore_or_seed(self, seed):
        """'existing' when local data is present, 'restored' from the volume, else 'seeded' via seed(root)."""
        if (self.root / 'tables').exists():
            self._saved = None
            return 'existing'
        from databricks.sdk.errors import NotFound
        try:
            data = self.client.files.download(self.remote).contents.read()
        except NotFound:
            seed(self.root)
            return 'seeded'
        extract_snapshot(data, self.root)
        self._saved = signature(self.root)
        return 'restored'

    def backup_if_changed(self):
        current = signature(self.root)
        if current == self._saved:
            return False
        data = build_snapshot(self.root)
        self.client.files.upload(self.remote, io.BytesIO(data), overwrite=True)
        self._saved = current
        self.last_backup = audit_now_iso()
        self.last_error = None
        return True

    def start(self):
        def loop():
            while not self._stop.wait(self.interval):
                try:
                    self.backup_if_changed()
                except Exception as error:  # Retried on the next tick; shown in the app header.
                    self.last_error = f'{type(error).__name__}: {error}'
        self._thread = threading.Thread(target=loop, name='dr13-volume-backup', daemon=True)
        self._thread.start()
        return self

    def stop(self, final_backup=True):
        self._stop.set()
        if self._thread:
            self._thread.join()
        if final_backup:
            self.backup_if_changed()
