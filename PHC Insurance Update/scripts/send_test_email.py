"""TEST: put a driver email of your own into the simulated DR mailbox, to try what the daily run does with it (local data only).

    python "PHC Insurance Update/scripts/send_test_email.py" --root .data_test --date 2026-10-25 \
        --sender driver@example.com --subject "[DR10-SFB2552D-20261017] my insurance" --attach ~/Desktop/coi.pdf
    python "PHC Insurance Update/scripts/send_test_email.py" --root .data_test --subject "Automatic reply: out of office" --repeat 3

Then run the daily step (scripts/run_daily.py, same --root and --date) and look at the result in the app. The subject's [DR10-...] token
matches the email to that case; without it the email is matched by sender, by a plate in the text, or not at all (Unmatched mail).
"""
from pathlib import Path

from _common import context, parse

args = parse(__doc__,
             ("--sender", dict(default="driver@example.com", help="the From address (a driver's FMS email matches by sender)")),
             ("--subject", dict(default="My insurance", help="subject line; put [DR10-<case id>] in it to match a case")),
             ("--body", dict(default="Please find my insurance attached.", help="email text")),
             ("--attach", dict(action="append", default=[], help="a file to attach (repeat for several)")),
             ("--header", dict(action="append", default=[], help="a mail header as Name=value, e.g. Auto-Submitted=auto-replied")),
             ("--repeat", dict(type=int, default=1, help="send the same email this many times (flood tests)")))
from cdg_common.adapters import Attachment, EmailMessage      # noqa: E402

TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".heic": "image/heic"}

ctx = context(args)
files = [Path(p).expanduser() for p in args.attach]
attachments = [Attachment(f.name, TYPES.get(f.suffix.lower(), "application/octet-stream"), f.read_bytes()) for f in files]
headers = dict(h.split("=", 1) for h in args.header)
for _ in range(args.repeat):
    message_id = ctx.mailbox.deliver(EmailMessage("", args.sender, [], args.subject, args.body, ctx.clock.now_iso(), attachments, headers=headers))
    print("delivered", message_id, "with", [a.filename for a in attachments] or "no attachment")
