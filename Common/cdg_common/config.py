"""ref.* configuration: business parameters live in tables, not code.

Defaults ship as seed files: a workflow's `config.yml` (everything for that workflow in one file: thresholds, reminder calendar, reasons,
status codes, templates, and plain settings such as app / sim / llm / paths), plus csv / json seeds in cdg_common/ref_data or in a config
folder (DR-13). If the store holds a `ref.<name>` table its rows override the seeds, so the business can change a threshold or a
reminder offset without a code change.

config.yml layout:  `thresholds: {name: value}` (a comment explains each),  list sections (`reminder_calendar`, `status_codes`, `reason_catalog`,
`bucket_boundaries`, ...: one mapping per row),  `templates: {name: {subject, body}}`,  and any other top-level mapping is a settings section read
with `cfg.get("sim.dr_address")`.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Iterable

import pandas as pd
import yaml

from .dates import parse_any

REF_DIR = Path(__file__).parent / "ref_data"
KEYS: dict[str, list[str]] = {
    "thresholds": ["name"],
    "reminder_calendar": ["workflow", "profile", "step"],
    "sg_public_holidays": ["date"],
    "status_codes": ["workflow", "code"],
    "reason_catalog": ["code"],
    "bucket_boundaries": ["upper_days"],
    "output_schema": ["version", "column"],
}
REPLACE_ON_OVERRIDE = {"output_schema"}          # a stored table replaces the seed (a rename or removal cannot be expressed as a keyed merge)


def _coerce(value: Any) -> Any:
    text = str(value).strip()
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


TABLE_SECTIONS = set(KEYS) | {"approved_insurers"}


def _yaml_tables(data: dict[str, Any]) -> tuple[dict[str, pd.DataFrame], dict[str, dict[str, str]], dict[str, Any]]:
    """Split a parsed config.yml into keyed tables, templates and plain settings."""
    tables: dict[str, pd.DataFrame] = {}
    templates: dict[str, dict[str, str]] = {}
    settings: dict[str, Any] = {}
    for name, value in (data or {}).items():
        if name == "thresholds":
            rows = [{"name": k, "value": str(v), "description": ""} for k, v in value.items()]
            tables[name] = pd.DataFrame(rows, columns=["name", "value", "description"])
        elif name == "templates":
            templates.update({k: {"subject": v.get("subject", ""), "body": v.get("body", "")} for k, v in value.items()})
        elif name in TABLE_SECTIONS and isinstance(value, list):
            tables[name] = pd.DataFrame(value).astype(str).replace({"None": ""})
        else:
            settings[name] = value
    return tables, templates, settings


def _deep_update(base: dict, extra: dict) -> dict:
    for k, v in extra.items():
        base[k] = _deep_update(base.get(k, {}), v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return base


class Config:
    def __init__(self, tables: dict[str, pd.DataFrame], templates: dict[str, dict[str, str]], settings: dict[str, Any] | None = None):
        self.tables = tables
        self.templates = templates
        self.settings = settings or {}

    def get(self, dotted: str, default: Any = None) -> Any:
        """A plain setting from config.yml, e.g. cfg.get("sim.dr_address") or cfg.get("llm.providers")."""
        node: Any = self.settings
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    # ---- loading -------------------------------------------------------------------------------------
    @classmethod
    def load(cls, store=None, extra_dirs: Iterable[str | Path] = ()) -> "Config":
        entries = [REF_DIR, *[Path(d) for d in extra_dirs]]
        tables: dict[str, pd.DataFrame] = {}
        templates: dict[str, dict[str, str]] = {}
        settings: dict[str, Any] = {}

        def add(name: str, df: pd.DataFrame) -> None:
            tables[name] = cls._merge(name, tables[name], df) if name in tables else df

        for entry in entries:
            yml = entry if entry.is_file() else entry / "config.yml"
            if entry.is_dir():
                for path in sorted(entry.glob("*.csv")):
                    add(path.stem, pd.read_csv(path, dtype=str, comment="#", keep_default_na=False))
                tpl = entry / "templates.json"
                if tpl.exists():
                    templates.update(json.loads(tpl.read_text()))
            if yml.exists():
                y_tables, y_templates, y_settings = _yaml_tables(yaml.safe_load(yml.read_text()))
                for name, df in y_tables.items():
                    add(name, df)
                templates.update(y_templates)
                _deep_update(settings, y_settings)
        if store is not None:
            for name in list(KEYS):
                override = store.read(f"ref.{name}")
                if override is not None and not override.empty:
                    base = tables.get(name, pd.DataFrame(columns=override.columns))
                    tables[name] = override.astype(str) if name in REPLACE_ON_OVERRIDE else cls._merge(name, base, override.astype(str))
            tpl_df = store.read("ref.templates")
            if tpl_df is not None and not tpl_df.empty:
                for row in tpl_df.itertuples():
                    templates[row.name] = {"subject": row.subject, "body": row.body}
        return cls(tables, templates, settings)

    @staticmethod
    def _merge(name: str, base: pd.DataFrame, extra: pd.DataFrame) -> pd.DataFrame:
        keys = KEYS.get(name)
        merged = pd.concat([base, extra], ignore_index=True)
        return merged.drop_duplicates(keys, keep="last").reset_index(drop=True) if keys else merged

    def write_to_store(self, store) -> None:
        """Materialise the effective configuration as ref.* tables (done by the setup notebook)."""
        for name, df in self.tables.items():
            store.write(f"ref.{name}", df)
        rows = [{"name": k, "subject": v.get("subject", ""), "body": v.get("body", "")} for k, v in self.templates.items()]
        store.write("ref.templates", pd.DataFrame(rows, columns=["name", "subject", "body"]))

    # ---- accessors -----------------------------------------------------------------------------------
    def threshold(self, name: str, default: Any = None) -> Any:
        df = self.tables.get("thresholds")
        if df is None:
            return default
        hit = df[df["name"] == name]
        return _coerce(hit.iloc[-1]["value"]) if len(hit) else default

    def reminder_steps(self, workflow: str, profile: str = "default") -> list[dict[str, Any]]:
        df = self.tables.get("reminder_calendar", pd.DataFrame())
        if df.empty:
            return []
        sel = df[(df["workflow"] == workflow) & (df["profile"] == profile) & (df["active"].astype(str) == "1")]
        steps = [
            {"step": r.step, "offset_days": int(r.offset_days), "action": r.action, "channel": r.channel}
            for r in sel.itertuples()
        ]
        return sorted(steps, key=lambda s: -s["offset_days"])

    def holidays(self) -> set[date]:
        df = self.tables.get("sg_public_holidays", pd.DataFrame())
        return {d for d in (parse_any(v) for v in df["date"]) if d} if not df.empty else set()

    def bucket_boundaries(self) -> list[tuple[int, str]] | None:
        df = self.tables.get("bucket_boundaries")
        if df is None or df.empty:
            return None
        return sorted((int(r.upper_days), r.label) for r in df.itertuples())

    def reasons(self) -> dict[str, dict[str, str]]:
        df = self.tables.get("reason_catalog", pd.DataFrame())
        return {r.code: r._asdict() for r in df.itertuples(index=False)} if not df.empty else {}

    def render(self, template: str, **values: Any) -> dict[str, str]:
        """Fill a template's {placeholders}. Raises KeyError listing any placeholder left without a value."""
        tpl = self.templates[template]
        out = {}
        for part in ("subject", "body"):
            text = tpl.get(part, "")
            try:
                out[part] = text.format(**values)
            except KeyError as missing:
                raise KeyError(f"template '{template}' needs value {missing}") from None
        return out
