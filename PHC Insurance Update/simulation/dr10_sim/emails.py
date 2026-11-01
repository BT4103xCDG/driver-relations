"""The Emails page: the department <-> driver exchange, one row per email, from what the pipeline already records.

    exchange(ctx)          every email both ways, in date order: outbound from the mailbox's outbox, inbound from dr10.inbound_docs (mail the
                           daily run has read), each tied to its case, with every attachment, the route it got and whether a person must look
    filter_emails(df, ...) the page's filters (dates, direction, type, outcome, text, attachments only, manual review only)
    conversations(df)      one row per case: emails each way, the last email and whether the driver still owes a reply
    daily_volume(df)       emails per day, by direction
    checks_for(ctx, key)   the five checks run on one attachment (why it was accepted, flagged or rejected)
    preview_file(path)     first page of an attachment as a PNG
    template_of(cfg, subj) which config.yml template an outbound email came from (kind_of: its display name)

Only the Mailbox interface and the pipeline's tables are used, so the page works the same with a real mailbox.
"""
from __future__ import annotations

import io
import re
from datetime import date
from pathlib import Path

import pandas as pd

from cdg_common.config import Config

from dr10 import states, tokens
from dr10.app.service import CHECK_COLUMNS, local_file
from dr10.context import Context
from dr10.ingestion.mail_ingest import BRONZE_DOCS
from dr10.validate_insurance.main import CHECKS, ROUTES

OUT, IN = "to driver", "from driver"
COLUMNS = ["email_id", "ts", "day", "time", "direction", "case_id", "vehicle", "address", "kind", "subject", "body", "attachments", "attachment",
           "outcome", "needs_review"]
#: outcomes a person has to act on: the document needs a review, or the email could not be tied to a case
REVIEW_OUTCOMES = {states.NEEDS_REVIEW, "UNMATCHED", "MATCHED_NO_DOC"}

#: display name of each outbound template in config.yml (`<name>_email`)
LABELS = {"reminder": "reminder", "overdue": "overdue reminder", "no_insurance": "no insurance on record", "resubmission": "resubmission request",
          "followup": "follow-up", "interim": "cover note accepted", "encrypted": "locked PDF", "ack": "acknowledgement"}


def template_of(config: Config, subject: str) -> str | None:
    """Which config.yml template an outbound subject was rendered from (`reminder`, `ack`, ...): its fixed words must match exactly."""
    for name, template in config.templates.items():
        pattern = re.sub(r"\\\{\w+\\\}", ".+?", re.escape(template["subject"]))
        if re.fullmatch(pattern, subject.strip()):
            return name.removesuffix("_email")
    return None


def kind_of(config: Config, subject: str) -> str:
    name = template_of(config, subject)
    return LABELS.get(name, name) if name else "other"


def _text(value) -> str | None:
    return value if isinstance(value, str) and value else None


def _outbound(ctx: Context) -> list[dict]:
    rows = []
    for m in ctx.mailbox.outbox():
        tok = tokens.parse_token(m.subject)
        rows.append(dict(email_id=m.message_id, ts=m.received_ts, direction=OUT, case_id=tok and tok[0], vehicle=tok and tok[1],
                         address=", ".join(m.to_addrs), kind=kind_of(ctx.config, m.subject), subject=m.subject, body=m.body, attachments=[], outcome=None))
    return rows


def _inbound(ctx: Context) -> list[dict]:
    docs = ctx.store.read(BRONZE_DOCS, default=pd.DataFrame())
    if docs.empty:
        return []
    routes = ctx.store.read(ROUTES, default=pd.DataFrame(columns=["doc_key", "route", "primary_reason", "summary"]))
    docs = docs.merge(routes[["doc_key", "route", "primary_reason", "summary"]], on="doc_key", how="left")
    rows = []
    for message_id, msg in docs.groupby("message_id", sort=False):
        first = msg.iloc[0]
        attachments = [dict(filename=a["filename"], file_uri=_text(a["file_uri"]), doc_key=a["doc_key"], mime=_text(a["mime"]),
                            outcome=_text(a["route"]) or a["status"], reason=_text(a["primary_reason"]), summary=_text(a["summary"]))
                       for _, a in msg[msg["kind"] == "ATTACHMENT"].iterrows()]
        main = next((a for a in attachments if a["file_uri"]), attachments[0] if attachments else None)
        case = _text(first["matched_case_id"])
        rows.append(dict(email_id=message_id, ts=first["received_ts"], direction=IN, case_id=case, vehicle=case.split("-")[1] if case else None,
                         address=first["from_addr"], kind="document" if attachments else "text reply", subject=first["subject"],
                         body=first["body_snippet"], attachments=attachments, outcome=main["outcome"] if main else first["status"]))
    return rows


def exchange(ctx: Context) -> pd.DataFrame:
    rows = _outbound(ctx) + _inbound(ctx)
    if not rows:
        return pd.DataFrame(columns=COLUMNS)
    df = pd.DataFrame(rows).sort_values("ts", kind="stable").reset_index(drop=True)
    df["day"], df["time"] = df["ts"].str[:10], df["ts"].str[11:16]
    df["attachment"] = df["attachments"].map(lambda atts: ", ".join(a["filename"] for a in atts if a["filename"]) or None)
    df["outcome"] = df.apply(lambda r: (r["outcome"] + f" ({r['attachments'][0]['reason']})")
                             if r["attachments"] and r["attachments"][0].get("reason") else r["outcome"], axis=1)
    df["needs_review"] = (df["direction"] == IN) & df.apply(
        lambda r: r["case_id"] is None or any(a["outcome"] in REVIEW_OUTCOMES for a in r["attachments"]) or r["kind"] == "text reply", axis=1)
    return df[COLUMNS]


def filter_emails(df: pd.DataFrame, start: date | None = None, end: date | None = None, directions: list[str] | None = None,
                  kinds: list[str] | None = None, outcomes: list[str] | None = None, text: str = "", with_attachment: bool = False,
                  review_only: bool = False) -> pd.DataFrame:
    keep = pd.Series(True, index=df.index)
    if start:
        keep &= df["day"] >= start.isoformat()
    if end:
        keep &= df["day"] <= end.isoformat()
    if directions:
        keep &= df["direction"].isin(directions)
    if kinds:
        keep &= df["kind"].isin(kinds)
    if outcomes:
        keep &= df["outcome"].fillna("").str.split(" ").str[0].isin(outcomes)
    if text:
        t = text.strip().lower()
        keep &= (df[["case_id", "vehicle", "address", "subject"]].fillna("").apply(lambda c: c.str.lower().str.contains(t, regex=False))).any(axis=1)
    if with_attachment:
        keep &= df["attachment"].notna()
    if review_only:
        keep &= df["needs_review"]
    return df[keep]


def conversations(df: pd.DataFrame, statuses: dict[str, str] | None = None) -> pd.DataFrame:
    """One row per case. `awaiting driver` = the last email went to the driver (and the case is still open, when statuses are given)."""
    cols = ["case_id", "vehicle", "status", "emails to driver", "emails from driver", "last email", "last kind", "awaiting driver"]
    df = df[df["case_id"].notna()]
    if df.empty:
        return pd.DataFrame(columns=cols)
    out = df.groupby("case_id", sort=False).agg(
        vehicle=("vehicle", "first"), sent=("direction", lambda d: int((d == OUT).sum())), received=("direction", lambda d: int((d == IN).sum())),
        last=("ts", "last"), last_kind=("kind", "last"), last_dir=("direction", "last")).reset_index()
    out["status"] = out["case_id"].map(statuses or {})
    closed = out["status"].isin(["CLOSED", "SUPERSEDED", "FMS_UPDATED"])
    out["awaiting driver"] = (out["last_dir"] == OUT) & ~closed & (out["last_kind"] != "acknowledgement")
    out = out.rename(columns={"sent": "emails to driver", "received": "emails from driver", "last": "last email", "last_kind": "last kind"})
    return out[cols].sort_values("last email", ascending=False).reset_index(drop=True)


def daily_volume(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=[OUT, IN])
    return df.pivot_table(index="day", columns="direction", values="ts", aggfunc="count", fill_value=0).reindex(columns=[OUT, IN], fill_value=0)


def checks_for(ctx: Context, doc_key: str) -> pd.DataFrame:
    checks = ctx.store.read(CHECKS, default=pd.DataFrame(columns=CHECK_COLUMNS + ["doc_key"]))
    return checks.loc[checks["doc_key"] == doc_key, CHECK_COLUMNS].reset_index(drop=True)


def preview_file(path: str | Path | None, width: int = 700) -> bytes | None:
    """First page of a PDF or the image itself, as a PNG. None when the file is missing or cannot be opened (e.g. a locked PDF).
    Files on a Unity Catalog volume are fetched with the review app's `local_file`, as the case review screen does."""
    path = local_file(str(path) if path else None)
    if path is None:
        return None
    from PIL import Image
    try:
        if str(path).lower().endswith(".pdf"):
            import pdfplumber
            with pdfplumber.open(path) as pdf:
                img = pdf.pages[0].to_image(resolution=100).original
        else:
            img = Image.open(path)
    except Exception:                                   # noqa: BLE001  (a locked or broken file is shown as "no preview", not an error)
        return None
    img = img.convert("RGB")
    img.thumbnail((width, width * 2))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()
