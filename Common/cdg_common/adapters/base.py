"""Interfaces to the external systems. Pipelines depend on these, never on a concrete (simulated) client.

Swapping the simulation for a real FMS / mailbox / SMS connector means writing one class per interface and
registering it in the factory (see adapters/registry.py); no pipeline code changes.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import pandas as pd


@dataclass
class Attachment:
    filename: str
    content_type: str
    data: bytes


@dataclass
class EmailMessage:
    message_id: str
    from_addr: str
    to_addrs: list[str]
    subject: str
    body: str
    received_ts: str
    attachments: list[Attachment] = field(default_factory=list)
    in_reply_to: str | None = None
    direction: str = "in"  # "in" (driver -> DR mailbox) or "out" (DR -> driver)
    headers: dict[str, str] = field(default_factory=dict)  # raw mail headers when the connector has them (Auto-Submitted, X-Autoreply, ...)


@dataclass
class SmsMessage:
    sms_id: str
    to: str
    text: str
    sent_ts: str
    tag: str | None = None
    status: str = "DELIVERED"


@dataclass
class SmsReply:
    reply_id: str
    from_number: str
    text: str
    received_ts: str
    in_reply_to: str | None = None


class Mailbox(ABC):
    @abstractmethod
    def fetch_new(self, since: str | None = None) -> list[EmailMessage]:
        """Inbound messages not yet marked processed (optionally only those received after `since`)."""

    @abstractmethod
    def mark_processed(self, message_ids: list[str]) -> None: ...

    @abstractmethod
    def send(self, message: EmailMessage) -> str:
        """Queue an outbound email; returns its message id."""

    @abstractmethod
    def outbox(self) -> list[EmailMessage]: ...


class SmsGateway(ABC):
    @abstractmethod
    def send(self, to: str, text: str, tag: str | None = None) -> str: ...

    @abstractmethod
    def bulk_send(self, items: list[tuple[str, str, str | None]]) -> list[str]: ...

    @abstractmethod
    def fetch_replies(self, since: str | None = None) -> list[SmsReply]: ...

    @abstractmethod
    def history(self, to: str) -> list[SmsMessage]: ...


class FmsInsClient(ABC):
    """The DR-10 view of FMS: the expiry report, the insurance record, and officer-approved updates."""

    @abstractmethod
    def get_expiry_report(self, run_date: str, window_days: int | None = None) -> pd.DataFrame: ...

    def get_expiring_insurance(self, run_date: str, window_days: int | None = None) -> list[dict[str, Any]]:
        """The same report as a JSON-style list of records (what the real FMS API returns): one dict per vehicle with
        DRV_NM, DRV_IC_N (masked), VEH_REGN, MOBILE1_N, EMAIL, INS_EFFECTIVE, INS_EXPIRY; a missing value is None."""
        frame = self.get_expiry_report(run_date, window_days)
        return [{k: (None if v is None or (not isinstance(v, str) and pd.isna(v)) else v) for k, v in row.items()} for row in frame.to_dict("records")]

    @abstractmethod
    def get_policy(self, veh_regn: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def get_driver(self, veh_regn: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def export_insurance_records(self) -> pd.DataFrame:
        """One row per vehicle: VEH_REGN, DRV_NM, insurer, policy_no, policy_holder, INS_EFFECTIVE, INS_EXPIRY, doc_type, interim_flag,
        updated_at. Feeds the dashboard; a real connector would read FMS (or its nightly extract)."""

    @abstractmethod
    def update_insurance(self, veh_regn: str, start: str, end: str, insurer: str | None, policy_no: str | None,
                         approval_id: str | None, doc_type: str = "COI", interim: bool = False,
                         policy_holder: str | None = None) -> None:
        """Write the insurance period. Must raise PermissionError unless `approval_id` is a valid officer approval."""

    @abstractmethod
    def attach_evidence(self, veh_regn: str, filename: str, data: bytes, approval_id: str | None) -> str: ...

    def deassociate(self, veh_regn: str, approval_id: str | None) -> str:
        """Day 0: remove the vehicle from its driver once the insurance has expired. Must raise PermissionError unless `approval_id` is a valid
        officer approval. Returns DEASSOCIATED, or PENDING_LOGOUT when the driver is still logged into the Driver App (nothing changed)."""
        raise NotImplementedError("this FMS connector cannot de-associate vehicles")

    def get_assignment(self, veh_regn: str) -> dict[str, Any] | None:
        """status ASSOCIATED | PENDING_LOGOUT | DEASSOCIATED, driver_id (the last driver once de-associated), deassociated_at. None = unknown."""
        return None


class PortalUnavailable(RuntimeError):
    """The external portal is down or timing out. Callers retry, then fall back to a manual check."""


class PortalBlocked(PortalUnavailable):
    """The portal demands a CAPTCHA / human step that the automation must not bypass."""


class FmsWriteError(RuntimeError):
    """The FMS rejected or timed out on a write. Nothing was changed; the caller records the failure and retries."""


class FmsVlClient(ABC):
    """The DR-13 view of FMS: the weekly vocational-licence expiry report, driver records and officer-approved updates."""

    @abstractmethod
    def get_expiring_vl(self, entity: str, start: str, end: str) -> pd.DataFrame:
        """Weekly report for one entity: drivers whose FMS VL expiry is in [start, end] (inclusive, ISO dates)."""

    @abstractmethod
    def list_drivers(self, entity: str | None = None) -> pd.DataFrame: ...

    @abstractmethod
    def get_driver(self, driver_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def get_licence(self, driver_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def get_relief_drivers(self, driver_id: str) -> list[dict[str, Any]]:
        """Relief drivers covering this hirer's vehicle (contacted at one week to expiry)."""

    @abstractmethod
    def export_vl_records(self) -> pd.DataFrame:
        """One row per driver with the FMS licence fields (feeds the dashboard's FMS-vs-LTA view)."""

    @abstractmethod
    def update_vl_expiry(self, driver_id: str, new_expiry: str, approval_id: str | None, actor: str = "bot") -> None:
        """Write the VL expiry and set UPDATE_STATUS_FMS=UPDATED. Must raise PermissionError without a valid officer approval."""

    @abstractmethod
    def attach_evidence(self, driver_id: str, filename: str, data: bytes, approval_id: str | None, actor: str = "bot") -> str: ...

    @abstractmethod
    def add_remark(self, driver_id: str, text: str, approval_id: str | None, actor: str = "bot") -> None: ...


class OneMotoringClient(ABC):
    """OneMotoring 'Status of Vocational Licence' enquiry. Returns the result page HTML; parsing is the pipeline's job."""

    @abstractmethod
    def lookup(self, nric: str, dob: str) -> str:
        """Raises PortalUnavailable (outage) or PortalBlocked (CAPTCHA). A wrong NRIC/DOB pair returns the no-record page."""


class TrafficPoliceClient(ABC):
    @abstractmethod
    def lookup_dl(self, nric: str, dob: str) -> dict[str, Any] | None:
        """Driving-licence status (classes, validity, suspension) or None when there is no record."""


class MyinfoClient(ABC):
    """Singpass Myinfo with driver consent. No credentials or OTPs are ever handled by this system."""

    @abstractmethod
    def request_consent(self, nric: str) -> str: ...

    @abstractmethod
    def consent_state(self, consent_id: str) -> str:
        """PENDING | GRANTED | EXPIRED"""

    @abstractmethod
    def fetch(self, consent_id: str) -> dict[str, Any]: ...
