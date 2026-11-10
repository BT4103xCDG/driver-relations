"""Local-only SMS gateway: atomic simulated sends and durable duplicate protection."""
from datetime import datetime
from pathlib import Path
import sqlite3
import uuid
from zoneinfo import ZoneInfo

from cdg_common.adapters import SmsGateway, SmsMessage


from .runtime import audit_now_iso

from .storage_access import connect_database, database_exists, read_sql_frame
from .direct_actions import routine_action

class MockMoobicastGateway(SmsGateway):
    def __init__(self, database: Path, *, demo_override: bool = False):
        self.database = Path(database)
        self.demo_override = demo_override

    @routine_action
    def bulk_send(self, items: list[tuple[str, str, str | None]]) -> list[str]:
        if not items:
            return []
        if any(not to or not text or not tag for to, text, tag in items):
            raise ValueError("Simulated reminders require recipient, text and a duplicate-protection tag")
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with connect_database(self.database) as connection:
            connection.execute('''CREATE TABLE IF NOT EXISTS sms (
                sms_id TEXT PRIMARY KEY, recipient TEXT NOT NULL, text TEXT NOT NULL,
                sent_ts TEXT NOT NULL, tag TEXT UNIQUE NOT NULL, status TEXT NOT NULL)''')
            connection.execute("BEGIN IMMEDIATE")
            ids = []
            for to, text, tag in items:
                existing = connection.execute("SELECT sms_id FROM sms WHERE tag=?", (tag,)).fetchone()
                if existing:
                    ids.append(existing[0])
                    continue
                sms_id = "SIM-" + uuid.uuid4().hex
                connection.execute("INSERT INTO sms VALUES (?, ?, ?, ?, ?, ?)",
                    (sms_id, to, text, audit_now_iso(), tag,
                     "SIMULATED_DEMO_SENT" if self.demo_override else "SIMULATED_SENT"))
                ids.append(sms_id)
        return ids

    def send(self, to: str, text: str, tag: str | None = None) -> str:
        return self.bulk_send([(to, text, tag)])[0]

    def all_messages(self) -> list[SmsMessage]:
        if not database_exists(self.database):
            return []
        with connect_database(self.database) as connection:
            rows = connection.execute("SELECT sms_id, recipient, text, sent_ts, tag, status FROM sms ORDER BY sent_ts, sms_id").fetchall()
        return [SmsMessage(*row) for row in rows]

    def history(self, to: str) -> list[SmsMessage]:
        return [message for message in self.all_messages() if message.to == to]

    def fetch_replies(self, since: str | None = None) -> list:
        return []  # Reply simulation is a later increment.
