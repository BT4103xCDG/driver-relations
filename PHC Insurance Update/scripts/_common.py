"""Shared bits of the command-line scripts: paths and the context."""
import argparse
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT.parent / "Common"), str(PROJECT / "src")]

from dr10.context import build_context                        # noqa: E402


def parse(description: str, *extra: tuple[str, dict]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument("--root", default=str(PROJECT.parents[1] / ".data"), help="where the mock FMS, mailbox and tables are written (default ./.data)")
    ap.add_argument("--date", default=None, help="run date YYYY-MM-DD (default today); the mock data is dated around 2026-10-25")
    for flag, kwargs in extra:
        ap.add_argument(flag, **kwargs)
    return ap.parse_args()


def context(args: argparse.Namespace):
    return build_context(root=args.root, run_date=args.date)


def show(result: dict) -> None:
    for key, value in result.items():
        print(f"{key}: {value}")


def llm_status(ctx) -> None:
    """Say up front whether a language model is reachable: without one every document ends as EXTRACTION_FAILED (an officer reads it)."""
    ready = [p.name for p in ctx.llm.providers if p.available()]
    for p in ctx.llm.providers:
        print(f"LLM {p.name}: {'ready' if p.name in ready else 'NOT available: ' + p.hint}")
    if not ready:
        print("WARNING: the Databricks LLM is not available, so documents cannot be read. Run `databricks auth login` (and set DATABRICKS_CONFIG_PROFILE if your "
              "profile is not the default), then run this again: documents that failed are read again automatically.")
