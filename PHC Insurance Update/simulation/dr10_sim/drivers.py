"""The simulated drivers. Each simulated day `step()` reads the emails the department sent since the last step, lets each driver react
according to their profile, and delivers the replies that are due today into the DR mailbox.

Profiles (seeded per vehicle, so a run is reproducible):
    prompt            replies to the first email within 0-2 days with a valid certificate
    late              ignores the first one or two emails, then replies
    cover_note_first  sends a cover note first, then the official certificate 5-15 days after the interim email
    sloppy            first sends a wrong document (one fault), then the right one after the resubmission email
    silent            never replies (the case must end on the officer's call list)

What a driver reacts to (the config.yml template the department's email was rendered from):
    ask        reminder / overdue / no insurance / follow-up   -> reply, per profile
    rejected   resubmission request / locked PDF                -> send a valid document as a PDF (unless silent)
    interim    cover note accepted                              -> send the official certificate later
    ack        insurance updated                                -> done
A driver still chased a week after sending a document sends it again (as a PDF, e.g. when the first email went unmatched).
A share of replies are written as new emails without the [DR10-...] token (matched by sender address instead).
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from email.utils import parseaddr
from typing import Any

from cdg_common.adapters import Attachment, EmailMessage
from cdg_common.config import Config
from cdg_common.dates import parse_any

from dr10 import states, tokens
from dr10.context import Context

from .documents import FAULTS, make_spec, render
from .emails import template_of
from .state import ScenarioState

PROFILES = {"prompt": 0.45, "late": 0.20, "cover_note_first": 0.10, "sloppy": 0.15, "silent": 0.10}
DEFAULTS = dict(photo_rate=0.0, no_token_rate=0.10, profiles=PROFILES)   # PDFs: OCR on a borderline photo reads differently from run to run
                                                                       # and machine to machine, so the demo would differ between laptop and
                                                                       # Databricks. Photos still come from the test pack and the unreadable fault.


#: how a driver reacts to each department template (config.yml); every other template asks for a document
REACTIONS = {"ack": "ack", "interim": "interim", "resubmission": "rejected", "encrypted": "rejected"}


def reaction(config: Config, subject: str) -> str:
    return REACTIONS.get(template_of(config, subject), "ask")


class DriverSim:
    def __init__(self, ctx: Context, state: ScenarioState, seed: int, **settings: Any):
        self.ctx, self.state, self.seed = ctx, state, seed
        self.settings = {**DEFAULTS, **settings}

    def _rng(self, *parts: Any) -> random.Random:
        return random.Random(":".join(str(p) for p in (self.seed, *parts)))

    def driver(self, veh: str) -> dict[str, Any]:
        d = self.state.drivers.get(veh)
        if d is None:
            rng = self._rng("profile", veh)
            names, weights = zip(*self.settings["profiles"].items())
            profile = rng.choices(names, weights)[0]
            d = dict(profile=profile, asks=0, ignore_asks=rng.randint(1, 2) if profile == "late" else 0, stage="waiting", sent=0, pending=None)
            self.state.drivers[veh] = d
        return d

    # ---- reacting to the department's emails ---------------------------------------------------------------------------------------
    def read_outbox(self, today: date) -> int:
        outbox = self.ctx.mailbox.outbox()
        new = outbox[self.state.data["outbox_seen"]:]
        self.state.data["outbox_seen"] = len(outbox)
        for msg in new:
            tok = tokens.parse_token(msg.subject)
            if tok:
                self.react(tok[1], tok[0], reaction(self.ctx.config, msg.subject), msg, today)
        return len(new)

    def react(self, veh: str, case_id: str, kind: str, msg: EmailMessage, today: date) -> None:
        d = self.driver(veh)
        d["case_id"], d["address"] = case_id, (msg.to_addrs or [""])[0]
        if d["profile"] == "silent" or d["stage"] == "done":
            return
        rng = self._rng("react", veh, d["sent"], kind, today)
        if kind == "ack":
            d["stage"], d["pending"] = "done", None
        elif kind == "interim":
            self.schedule(d, today + timedelta(days=rng.randint(5, 15)), "COI", "clean", force_pdf=False)
        elif kind == "rejected":
            self.schedule(d, today + timedelta(days=rng.randint(1, 3)), "COI", "clean", force_pdf=True)
        elif d["pending"] is None and d["stage"] == "submitted" and (today - parse_any(d["last_sent"])).days >= 7:
            self.schedule(d, today + timedelta(days=rng.randint(0, 2)), "COI", "clean", force_pdf=True)   # chased a week after sending: sends again
        elif d["pending"] is None and d["stage"] == "waiting":
            d["asks"] += 1
            if d["asks"] <= d["ignore_asks"]:
                return
            doc_type = "COVER_LETTER" if d["profile"] == "cover_note_first" else "COI"
            fault = rng.choice(FAULTS) if d["profile"] == "sloppy" else "clean"
            self.schedule(d, today + timedelta(days=rng.randint(0, 2)), doc_type, fault)

    @staticmethod
    def schedule(d: dict[str, Any], due: date, doc_type: str, fault: str, force_pdf: bool = False) -> None:
        d["pending"] = dict(due=due.isoformat(), doc_type=doc_type, fault=fault, force_pdf=force_pdf)

    # ---- sending the replies that are due ------------------------------------------------------------------------------------------
    def deliver_due(self, today: date) -> list[str]:
        sent = []
        for veh, d in sorted(self.state.drivers.items()):
            p = d.get("pending")
            if p and parse_any(p["due"]) <= today:
                sent.append(self.send(veh, d, p, today))
                d["pending"], d["stage"], d["sent"], d["last_sent"] = None, "submitted", d["sent"] + 1, today.isoformat()   # now waits for an answer
        return sent

    def send(self, veh: str, d: dict[str, Any], p: dict[str, Any], today: date) -> str:
        rng = self._rng("send", veh, d["sent"])
        driver = self.ctx.fms.get_driver(veh) or {}
        policy = self.ctx.fms.get_policy(veh) or {}
        photo_rate = 0.0 if p["force_pdf"] else self.settings["photo_rate"]
        spec = make_spec(rng, self.state.next_doc_id(), veh, policy.get("policy_holder") or driver.get("DRV_NM") or "DRIVER",
                         policy.get("insurer"), policy.get("INS_EXPIRY"), today, p["doc_type"], p["fault"], photo_rate)
        self.state.documents[spec.filename] = spec.to_dict() | {"case_id": d.get("case_id"), "sent_on": today.isoformat()}
        address = parseaddr(d.get("address") or "")[1] or driver.get("EMAIL") or f"{veh.lower()}@example.com"
        what = "cover note" if spec.doc_type == "COVER_LETTER" else "certificate of insurance"
        if rng.random() < self.settings["no_token_rate"]:
            subject, body = f"Insurance for my car {veh}", f"Hi, attached is my {what} for {veh}. Thanks."
        else:
            subject, body = f"Re: [{d.get('case_id')}] Insurance renewal for {veh}", f"Hello, please find my {what} attached.\n\nRegards,\n{driver.get('DRV_NM', '').title()}"
        hour, minute = rng.randint(10, 22), rng.randint(0, 59)
        msg = EmailMessage("", address, [], subject, body, f"{today.isoformat()}T{hour:02d}:{minute:02d}:00",
                           [Attachment(spec.filename, spec.content_type, render(spec, rng))])
        return self.ctx.mailbox.deliver(msg)

    def send_review_example(self, today: date) -> list[str]:
        """A driver still waiting to reply sends a document whose expiry the AI misreads (`ai_misread`), so the demo always has a case on
        Needs officer review where the AI and the OCR disagree. The first reminded case, in vehicle order, whose cover runs another week."""
        chosen = []
        for veh, d in sorted(self.state.drivers.items()):
            case = self.ctx.casebook().get(d["case_id"]) if d.get("case_id") else None
            expiry = parse_any((self.ctx.fms.get_policy(veh) or {}).get("INS_EXPIRY"))
            if (case and case["status"] == states.REMINDED and d["stage"] == "waiting" and d["pending"] is None and d["profile"] != "silent"
                    and expiry and expiry >= today + timedelta(days=7)):
                chosen.append(d)
                break
        for d in chosen:
            self.schedule(d, today, "COI", "ai_misread", force_pdf=True)
        return self.deliver_due(today)

    def step(self, today: date) -> dict[str, int]:
        read = self.read_outbox(today)
        replies = self.deliver_due(today)
        return {"emails_read": read, "replies_sent": len(replies)}
