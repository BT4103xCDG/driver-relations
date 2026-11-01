"""The simulated outside world for DR-10: a fake FMS (SQLite, also the expiry-report API) and a fake DR mailbox (.eml files).

This is the wiring: it registers both with the adapter factory under mode "sim". A real deployment registers real connectors instead
(see docs/adapter_swap_guide.md). Their settings (address, folders, database file) come from the `sim:` section of config.yml.
Supporting files: fms_db.py, mailbox.py.
"""
from cdg_common.adapters import register

from .fms_db import SimFmsInsClient
from .mailbox import SimMailbox

register("fms_ins", "sim", lambda root, approval_checker=None, clock=None, **settings: SimFmsInsClient(root, approval_checker, clock, **settings))
register("mailbox", "sim", lambda root, clock=None, **settings: SimMailbox(root, clock, **settings))
