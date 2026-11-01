"""Simulated DR mailbox: every message is a real RFC-822 .eml file (attachments included) plus a SQLite index.

`deliver()` is how the simulation places an inbound driver email; pipelines only use the Mailbox interface.
"""
from __future__ import annotations

import email
import email.policy
import re
import sqlite3
from contextlib import contextmanager
from email.message import EmailMessage as PyEmail
from email.utils import formatdate
from pathlib import Path
from typing import Iterator

from cdg_common.adapters import Attachment, EmailMessage, Mailbox
from cdg_common.clock import Clock


_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT UNIQUE, direction TEXT, from_addr TEXT, to_addrs TEXT,
    subject TEXT, received_ts TEXT, in_reply_to TEXT, eml_path TEXT, processed INTEGER DEFAULT 0);
"""


def _to_eml(msg: EmailMessage) -> bytes:
    out = PyEmail(policy=email.policy.SMTP)
    out["Message-ID"] = msg.message_id
    out["From"], out["To"], out["Subject"] = msg.from_addr, ", ".join(msg.to_addrs), msg.subject
    out["Date"] = formatdate(localtime=False)
    out["X-Sim-Timestamp"] = msg.received_ts
    if msg.in_reply_to:
        out["In-Reply-To"] = msg.in_reply_to
    out.set_content(msg.body)
    for att in msg.attachments:
        maintype, _, subtype = att.content_type.partition("/")
        out.add_attachment(att.data, maintype=maintype or "application", subtype=subtype or "octet-stream",
                           filename=att.filename)
    return out.as_bytes()


def _from_eml(raw: bytes, direction: str) -> EmailMessage:
    parsed = email.message_from_bytes(raw, policy=email.policy.default)
    body_part = parsed.get_body(preferencelist=("plain",))
    attachments = [
        Attachment(p.get_filename() or "attachment", p.get_content_type(), p.get_payload(decode=True) or b"")
        for p in parsed.iter_attachments()
    ]
    return EmailMessage(
        message_id=parsed["Message-ID"], from_addr=parsed["From"], to_addrs=[a.strip() for a in (parsed["To"] or "").split(",")],
        subject=parsed["Subject"] or "", body=body_part.get_content() if body_part else "",
        received_ts=parsed["X-Sim-Timestamp"] or "", attachments=attachments, in_reply_to=parsed["In-Reply-To"],
        direction=direction,
    )


class SimMailbox(Mailbox):
    def __init__(self, root: str | Path, clock: Clock | None = None, dr_address: str = "driver.relations@cdg-sim.example",
                 folder: str = "sim", mailbox_folder: str = "mailbox"):
        self.dr_address = dr_address                       # all of these come from config.yml (sim:)
        self.dir = Path(root) / folder / mailbox_folder
        (self.dir / "eml").mkdir(parents=True, exist_ok=True)
        self.db_path = self.dir / "mailbox.sqlite"
        self.clock = clock or Clock()
        with self._conn() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _store(self, msg: EmailMessage) -> str:
        if not msg.message_id:
            with self._conn() as conn:
                n = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] + 1
            msg.message_id = f"<{msg.direction}-{n:07d}@cdg-sim.example>"
        path = self.dir / "eml" / (re.sub(r"[^A-Za-z0-9._-]+", "_", msg.message_id) + ".eml")
        path.write_bytes(_to_eml(msg))
        with self._conn() as conn:
            conn.execute("INSERT OR IGNORE INTO messages (message_id, direction, from_addr, to_addrs, subject, received_ts,"
                         " in_reply_to, eml_path) VALUES (?,?,?,?,?,?,?,?)",
                         (msg.message_id, msg.direction, msg.from_addr, ", ".join(msg.to_addrs), msg.subject,
                          msg.received_ts, msg.in_reply_to, str(path)))
        return msg.message_id

    def deliver(self, msg: EmailMessage) -> str:
        """Simulation hook: a driver's email arrives in the DR mailbox."""
        msg.direction = "in"
        msg.received_ts = msg.received_ts or self.clock.now_iso()
        if not msg.to_addrs:
            msg.to_addrs = [self.dr_address]
        return self._store(msg)

    def fetch_new(self, since: str | None = None) -> list[EmailMessage]:
        sql = "SELECT * FROM messages WHERE direction = 'in' AND processed = 0"
        params: list = []
        if since:
            sql += " AND received_ts > ?"
            params.append(since)
        sql += " ORDER BY received_ts, seq"
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_from_eml(Path(r["eml_path"]).read_bytes(), "in") for r in rows]

    def mark_processed(self, message_ids: list[str]) -> None:
        with self._conn() as conn:
            conn.executemany("UPDATE messages SET processed = 1 WHERE message_id = ?", [(m,) for m in message_ids])

    def send(self, message: EmailMessage) -> str:
        message.direction = "out"
        message.from_addr = message.from_addr or self.dr_address
        message.received_ts = message.received_ts or self.clock.now_iso()
        return self._store(message)

    def outbox(self) -> list[EmailMessage]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM messages WHERE direction = 'out' ORDER BY seq").fetchall()
        return [_from_eml(Path(r["eml_path"]).read_bytes(), "out") for r in rows]

    def count(self, direction: str | None = None) -> int:
        with self._conn() as conn:
            if direction:
                return conn.execute("SELECT COUNT(*) FROM messages WHERE direction = ?", (direction,)).fetchone()[0]
            return conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
