"""Simulated external systems. Importing this package registers them with the adapter factory.

Pipelines must NOT import from here (enforced by tests/test_architecture.py); only dr10.context wires them in.
"""
from . import main  # noqa: F401  (registers the simulated clients)
from .fms_db import SimFmsInsClient
from .mailbox import SimMailbox

__all__ = ["SimFmsInsClient", "SimMailbox"]
