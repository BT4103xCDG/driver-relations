"""What the simulation remembers between days, as JSON files under `<root>/sim/scenario/` (so a demo can run one day per command).

    state.json      seed, last simulated day, how far the drivers have read the outbox, each driver's profile and scheduled replies
    documents.json  every generated document: what it prints and its fault, keyed by attachment filename (the ground truth)
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class ScenarioState:
    def __init__(self, root: str | Path, folder: str = "sim"):
        self.dir = Path(root) / folder / "scenario"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.data: dict[str, Any] = self._read("state.json", {"seed": None, "last_day": None, "outbox_seen": 0, "doc_seq": 0, "drivers": {}})
        self.documents: dict[str, dict[str, Any]] = self._read("documents.json", {})

    def _read(self, name: str, default: Any) -> Any:
        path = self.dir / name
        return json.loads(path.read_text()) if path.exists() else default

    def save(self) -> None:
        (self.dir / "state.json").write_text(json.dumps(self.data, indent=1, sort_keys=True))
        (self.dir / "documents.json").write_text(json.dumps(self.documents, indent=1, sort_keys=True))

    def next_doc_id(self) -> str:
        self.data["doc_seq"] += 1
        return f"SIM{self.data['doc_seq']:05d}"

    @property
    def drivers(self) -> dict[str, dict[str, Any]]:
        return self.data["drivers"]


def load_documents(root: str | Path, folder: str = "sim") -> dict[str, dict[str, Any]]:
    """The ground truth only (read by the stand-in LLM and the report without loading the whole state)."""
    path = Path(root) / folder / "scenario" / "documents.json"
    return json.loads(path.read_text()) if path.exists() else {}
