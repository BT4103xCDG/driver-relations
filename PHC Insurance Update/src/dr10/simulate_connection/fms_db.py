"""Simulated FMS for DR-10: a real SQL database (SQLite) with the DR-10 specific schema.

Behaves like the real thing where it matters: the expiry report has the same columns and masks the IC number,
and every write must carry an officer approval id that exists in the audit trail (otherwise PermissionError).
Every accepted write is logged in `update_log`.

Day 0 (run_day0_deassociation): on the insurance expiry date FMS de-associates the vehicle from its driver. A driver still logged into the
Driver App blocks it until they log out. A de-associated vehicle keeps its last driver (`last_driver_id`), so the reads below still name the
driver DR-10 must chase; an approved renewal re-associates them. These changes are logged in `assignment_log`.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Iterator

import pandas as pd

from cdg_common import nric
from cdg_common.adapters import FmsInsClient
from cdg_common.clock import Clock
from cdg_common.dates import iso, parse_any

REPORT_COLUMNS = ["DRV_NM", "DRV_IC_N", "VEH_REGN", "MOBILE1_N", "EMAIL", "INS_EFFECTIVE", "INS_EXPIRY"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS drivers (
    driver_id TEXT PRIMARY KEY, DRV_NM TEXT NOT NULL, DRV_IC_N TEXT, MOBILE1_N TEXT, EMAIL TEXT);
CREATE TABLE IF NOT EXISTS vehicles (
    VEH_REGN TEXT PRIMARY KEY, fleet_type TEXT DEFAULT 'PHC', current_driver_id TEXT REFERENCES drivers(driver_id),
    last_driver_id TEXT, deassociated_at TEXT, app_logged_in INTEGER DEFAULT 0, deassociation_blocked_at TEXT);
CREATE TABLE IF NOT EXISTS insurance_policies (
    VEH_REGN TEXT PRIMARY KEY REFERENCES vehicles(VEH_REGN), insurer TEXT, policy_no TEXT, policy_holder TEXT,
    INS_EFFECTIVE TEXT, INS_EXPIRY TEXT, doc_type TEXT, interim_flag INTEGER DEFAULT 0, updated_at TEXT);
CREATE TABLE IF NOT EXISTS attachments (
    attachment_id INTEGER PRIMARY KEY AUTOINCREMENT, VEH_REGN TEXT, filename TEXT, sha256 TEXT, path TEXT,
    size INTEGER, approval_id TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS update_log (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, VEH_REGN TEXT, action TEXT, before_json TEXT,
    after_json TEXT, approval_id TEXT, actor TEXT);
CREATE TABLE IF NOT EXISTS assignment_log (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, VEH_REGN TEXT, driver_id TEXT, action TEXT, reason TEXT,
    approval_id TEXT, actor TEXT);
"""
# Added to vehicles after the first release: an older database gets them on open.
VEHICLE_COLUMNS = {"last_driver_id": "TEXT", "deassociated_at": "TEXT", "app_logged_in": "INTEGER DEFAULT 0", "deassociation_blocked_at": "TEXT"}
# The driver a vehicle belongs to for DR-10: the current one, or the last one once FMS has de-associated the vehicle.
DRIVER_JOIN = "JOIN drivers d ON d.driver_id = COALESCE(v.current_driver_id, v.last_driver_id)"


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)


class SimFmsInsClient(FmsInsClient):
    def __init__(self, root: str | Path, approval_checker: Callable[[str | None], bool] | None = None,
                 clock: Clock | None = None, folder: str = "sim", db_file: str = "fms_ins.sqlite"):
        self.dir = Path(root) / folder                     # folder and db_file come from config.yml (sim:)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.dir / db_file
        self.attachment_dir = self.dir / "fms_attachments"
        self.approval_checker = approval_checker or (lambda _id: False)
        self.clock = clock or Clock()
        with self._conn() as conn:
            conn.executescript(SCHEMA)
            have = {row[1] for row in conn.execute("PRAGMA table_info(vehicles)")}
            for column, decl in VEHICLE_COLUMNS.items():
                if column not in have:
                    conn.execute(f"ALTER TABLE vehicles ADD COLUMN {column} {decl}")

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ---- loading (used by the generators, not by pipelines) ------------------------------------------
    def load_fleet(self, drivers: pd.DataFrame, vehicles: pd.DataFrame, policies: pd.DataFrame) -> None:
        """Replace the whole simulated FMS content (the setup phase loads the mock records here)."""
        with self._conn() as conn:
            for table in ("update_log", "assignment_log", "attachments", "insurance_policies", "vehicles", "drivers"):
                conn.execute(f"DELETE FROM {table}")
            drivers.to_sql("drivers", conn, if_exists="append", index=False)
            vehicles.to_sql("vehicles", conn, if_exists="append", index=False)
            policies.to_sql("insurance_policies", conn, if_exists="append", index=False)

    def table(self, name: str) -> pd.DataFrame:
        with self._conn() as conn:
            return pd.read_sql_query(f"SELECT * FROM {name}", conn)

    # ---- reads ----------------------------------------------------------------------------------------
    def get_expiry_report(self, run_date: str, window_days: int | None = None) -> pd.DataFrame:
        """The 'PHC Rental INS Expire alert report': 7 columns, IC masked, blanks kept (no insurance on record)."""
        run = parse_any(run_date)
        sql = f"""SELECT d.DRV_NM, d.DRV_IC_N, v.VEH_REGN, d.MOBILE1_N, d.EMAIL, p.INS_EFFECTIVE, p.INS_EXPIRY
                 FROM vehicles v {DRIVER_JOIN}
                 LEFT JOIN insurance_policies p ON p.VEH_REGN = v.VEH_REGN"""
        params: list[Any] = []
        if window_days is not None:
            sql += " WHERE p.INS_EXPIRY IS NULL OR p.INS_EXPIRY <= ?"
            params.append(iso(run + timedelta(days=window_days)))
        sql += " ORDER BY v.rowid"
        with self._conn() as conn:
            df = pd.read_sql_query(sql, conn, params=params)
        df["DRV_IC_N"] = df["DRV_IC_N"].map(nric.mask)
        df = df[REPORT_COLUMNS]
        return df

    def export_insurance_records(self) -> pd.DataFrame:
        with self._conn() as conn:
            return pd.read_sql_query(f"""SELECT v.VEH_REGN, d.DRV_NM, p.insurer, p.policy_no, p.policy_holder, p.INS_EFFECTIVE, p.INS_EXPIRY,
                                               p.doc_type, p.interim_flag, p.updated_at
                                        FROM vehicles v {DRIVER_JOIN}
                                        LEFT JOIN insurance_policies p ON p.VEH_REGN = v.VEH_REGN ORDER BY v.rowid""", conn)

    def _one(self, sql: str, params: tuple) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def get_policy(self, veh_regn: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM insurance_policies WHERE VEH_REGN = ?", (veh_regn,))

    def get_driver(self, veh_regn: str) -> dict[str, Any] | None:
        row = self._one(f"""SELECT d.driver_id, d.DRV_NM, d.DRV_IC_N, d.MOBILE1_N, d.EMAIL, v.fleet_type FROM vehicles v
                           {DRIVER_JOIN} WHERE v.VEH_REGN = ?""", (veh_regn,))
        if row:
            row["DRV_IC_N"] = nric.mask(row["DRV_IC_N"])      # pipelines never see clear NRICs
        return row

    def vehicles_for_email(self, email: str) -> list[str]:
        """Vehicles whose driver has this email address (used to match inbound mail)."""
        with self._conn() as conn:
            rows = conn.execute(f"""SELECT v.VEH_REGN FROM vehicles v {DRIVER_JOIN}
                                   WHERE lower(d.EMAIL) = lower(?)""", (email,)).fetchall()
        return [r[0] for r in rows]

    def get_assignment(self, veh_regn: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM vehicles WHERE VEH_REGN = ?", (veh_regn,))
        if row is None:
            return None
        status = ("DEASSOCIATED" if row["current_driver_id"] is None else
                  "PENDING_LOGOUT" if row["deassociation_blocked_at"] else "ASSOCIATED")
        return {"status": status, "driver_id": row["current_driver_id"] or row["last_driver_id"],
                "deassociated_at": row["deassociated_at"], "app_logged_in": bool(row["app_logged_in"])}

    # ---- FMS's own Day-0 job (no officer approval: it is FMS policy, not a DR-10 decision) -------------------------------
    def run_day0_deassociation(self, run_date: str) -> dict[str, list[str]]:
        run = iso(parse_any(run_date))
        done, blocked = [], []
        with self._conn() as conn:
            rows = conn.execute("""SELECT v.VEH_REGN, v.current_driver_id, v.app_logged_in, v.deassociation_blocked_at, p.INS_EXPIRY
                                   FROM vehicles v JOIN insurance_policies p ON p.VEH_REGN = v.VEH_REGN
                                   WHERE v.current_driver_id IS NOT NULL AND p.INS_EXPIRY IS NOT NULL AND p.INS_EXPIRY <= ?""",
                                (run,)).fetchall()
            for r in rows:
                if r["app_logged_in"]:
                    if not r["deassociation_blocked_at"]:
                        conn.execute("UPDATE vehicles SET deassociation_blocked_at = ? WHERE VEH_REGN = ?", (self.clock.now_iso(), r["VEH_REGN"]))
                        self._log_assignment(conn, r["VEH_REGN"], r["current_driver_id"], "DEASSOCIATION_BLOCKED",
                                             "driver still logged into the Driver App")
                    blocked.append(r["VEH_REGN"])
                    continue
                conn.execute("""UPDATE vehicles SET last_driver_id = current_driver_id, current_driver_id = NULL, deassociated_at = ?,
                                deassociation_blocked_at = NULL WHERE VEH_REGN = ?""", (self.clock.now_iso(), r["VEH_REGN"]))
                self._log_assignment(conn, r["VEH_REGN"], r["current_driver_id"], "DEASSOCIATE", f"insurance expired {r['INS_EXPIRY']}")
                done.append(r["VEH_REGN"])
        return {"deassociated": done, "pending_logout": blocked}

    def simulate_driver_logout(self, veh_regn: str) -> None:
        """The simulated Driver App: the driver logs out (in production the driver does this on their phone)."""
        with self._conn() as conn:
            conn.execute("UPDATE vehicles SET app_logged_in = 0 WHERE VEH_REGN = ?", (veh_regn,))

    def _log_assignment(self, conn: sqlite3.Connection, veh_regn: str, driver_id: str | None, action: str, reason: str,
                        approval_id: str | None = None, actor: str = "fms-day0") -> None:
        conn.execute("INSERT INTO assignment_log (ts, VEH_REGN, driver_id, action, reason, approval_id, actor) VALUES (?,?,?,?,?,?,?)",
                     (self.clock.now_iso(), veh_regn, driver_id, action, reason, approval_id, actor))

    # ---- writes (officer approval required) -----------------------------------------------------------
    def _require_approval(self, approval_id: str | None) -> None:
        if not self.approval_checker(approval_id):
            raise PermissionError("FMS write rejected: no valid officer approval id")

    def update_insurance(self, veh_regn: str, start: str, end: str, insurer: str | None, policy_no: str | None,
                         approval_id: str | None, doc_type: str = "COI", interim: bool = False,
                         policy_holder: str | None = None) -> None:
        self._require_approval(approval_id)
        before = self.get_policy(veh_regn)
        if self._one("SELECT 1 AS x FROM vehicles WHERE VEH_REGN = ?", (veh_regn,)) is None:
            raise KeyError(f"unknown vehicle {veh_regn}")
        after = {
            "VEH_REGN": veh_regn, "insurer": insurer or (before or {}).get("insurer"),
            "policy_no": policy_no or (before or {}).get("policy_no"),
            "policy_holder": policy_holder or (before or {}).get("policy_holder"),
            "INS_EFFECTIVE": start, "INS_EXPIRY": end, "doc_type": doc_type, "interim_flag": int(interim),
            "updated_at": self.clock.now_iso(),
        }
        with self._conn() as conn:
            conn.execute("""INSERT INTO insurance_policies (VEH_REGN, insurer, policy_no, policy_holder, INS_EFFECTIVE,
                            INS_EXPIRY, doc_type, interim_flag, updated_at)
                            VALUES (:VEH_REGN, :insurer, :policy_no, :policy_holder, :INS_EFFECTIVE, :INS_EXPIRY,
                                    :doc_type, :interim_flag, :updated_at)
                            ON CONFLICT(VEH_REGN) DO UPDATE SET insurer=excluded.insurer, policy_no=excluded.policy_no,
                              policy_holder=excluded.policy_holder, INS_EFFECTIVE=excluded.INS_EFFECTIVE,
                              INS_EXPIRY=excluded.INS_EXPIRY, doc_type=excluded.doc_type,
                              interim_flag=excluded.interim_flag, updated_at=excluded.updated_at""", after)
            conn.execute("INSERT INTO update_log (ts, VEH_REGN, action, before_json, after_json, approval_id, actor) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (self.clock.now_iso(), veh_regn, "UPDATE_INSURANCE", json.dumps(before), json.dumps(after),
                          approval_id, "dr10-bot"))
            if end and end >= iso(self.clock.today()):          # valid insurance again: undo Day 0 (re-associate / cancel a blocked removal)
                vehicle = conn.execute("SELECT * FROM vehicles WHERE VEH_REGN = ?", (veh_regn,)).fetchone()
                if vehicle["current_driver_id"] is None and vehicle["last_driver_id"]:
                    conn.execute("""UPDATE vehicles SET current_driver_id = last_driver_id, last_driver_id = NULL, deassociated_at = NULL
                                    WHERE VEH_REGN = ?""", (veh_regn,))
                    self._log_assignment(conn, veh_regn, vehicle["last_driver_id"], "REASSOCIATE", f"insurance renewed to {end}", approval_id, "dr10-bot")
                elif vehicle["deassociation_blocked_at"]:
                    conn.execute("UPDATE vehicles SET deassociation_blocked_at = NULL WHERE VEH_REGN = ?", (veh_regn,))

    def attach_evidence(self, veh_regn: str, filename: str, data: bytes, approval_id: str | None) -> str:
        self._require_approval(approval_id)
        target = self.attachment_dir / _safe(veh_regn)
        target.mkdir(parents=True, exist_ok=True)
        path = target / _safe(filename)
        path.write_bytes(data)
        with self._conn() as conn:
            conn.execute("INSERT INTO attachments (VEH_REGN, filename, sha256, path, size, approval_id, created_at) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (veh_regn, filename, hashlib.sha256(data).hexdigest(), str(path), len(data), approval_id,
                          self.clock.now_iso()))
            conn.execute("INSERT INTO update_log (ts, VEH_REGN, action, before_json, after_json, approval_id, actor) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (self.clock.now_iso(), veh_regn, "ATTACH_EVIDENCE", None, json.dumps({"filename": filename}),
                          approval_id, "dr10-bot"))
        return str(path)

    def update_log(self) -> pd.DataFrame:
        return self.table("update_log")

    def assignment_log(self) -> pd.DataFrame:
        return self.table("assignment_log")
