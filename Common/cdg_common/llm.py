"""One small LLM client for the whole project, with budget guards. The model is the Databricks Foundation Model serving endpoint of the
workspace (REST, OpenAI chat format). Claude / Anthropic models are never used.

The client keeps the account inside a budget we set (config.yml, `llm:`): requests / minute, tokens / minute (a sliding 60 s window),
requests / day and tokens / day (persisted in `llm_usage.json` under the data root, so the daily budget survives restarts). A call that would
exceed a minute budget waits for it; one that would exceed a daily budget raises LlmBudgetExceeded and is not sent.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .env import data_root, get_secret


class LlmError(RuntimeError):
    """A provider call failed (network, HTTP error, bad answer)."""


class LlmBudgetExceeded(LlmError):
    """The call would exceed a rate limit / daily budget; it was NOT sent."""


class LlmUnavailable(LlmError):
    """No configured provider could answer."""


@dataclass(frozen=True)
class Limits:
    rpm: int
    tpm: int
    rpd: int
    tpd: int


def estimate_tokens(*texts: str) -> int:
    """A deliberately high estimate (2.5 characters per token; OCR text is worse than prose) so that the reserved budget covers the real use."""
    return int(sum(len(t) for t in texts) / 2.5) + 1


class Ledger:
    """Counts requests / tokens per provider: a sliding minute window in memory, the day totals in a small JSON file."""

    def __init__(self, path: Path | None = None, now: Callable[[], float] = time.time):
        self.path, self.now = path, now
        self._window: dict[str, deque[tuple[float, int]]] = {}
        self._lock = threading.Lock()

    def _day(self) -> str:
        return datetime.fromtimestamp(self.now(), tz=timezone.utc).strftime("%Y-%m-%d")

    def _read(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text()) if self.path and self.path.exists() else {}
        except (OSError, ValueError):
            return {}

    def day_totals(self, provider: str) -> tuple[int, int]:
        entry = self._read().get(provider, {})
        return (entry.get("requests", 0), entry.get("tokens", 0)) if entry.get("day") == self._day() else (0, 0)

    def minute_totals(self, provider: str) -> tuple[int, int, float]:
        """(requests, tokens, seconds until the oldest request leaves the window)"""
        win = self._window.setdefault(provider, deque())
        cutoff = self.now() - 60
        while win and win[0][0] <= cutoff:
            win.popleft()
        wait = (win[0][0] + 60 - self.now()) if win else 0.0
        return len(win), sum(t for _, t in win), max(0.0, wait)

    def record(self, provider: str, tokens: int) -> None:
        with self._lock:
            self._window.setdefault(provider, deque()).append((self.now(), tokens))
            if self.path is None:
                return
            data = self._read()
            requests, used = self.day_totals(provider)
            data[provider] = {"day": self._day(), "requests": requests + 1, "tokens": used + tokens}
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(data))
            except OSError:
                pass

    def correct(self, provider: str, estimated: int, actual: int) -> None:
        """Replace the pre-call estimate by the token count the API reported."""
        with self._lock:
            win = self._window.get(provider)
            if win:
                ts, _ = win[-1]
                win[-1] = (ts, actual)
            if self.path is None:
                return
            data = self._read()
            if provider in data:
                data[provider]["tokens"] = max(0, data[provider].get("tokens", 0) - estimated + actual)
                try:
                    self.path.write_text(json.dumps(data))
                except OSError:
                    pass


def _post_json(url: str, headers: dict[str, str], body: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "User-Agent": "cdg-dr/1.0", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        detail = err.read().decode(errors="replace")[:300]
        raise LlmError(f"HTTP {err.code}: {detail}") from err
    except (urllib.error.URLError, TimeoutError, ValueError) as err:
        raise LlmError(f"{type(err).__name__}: {err}") from err


Post = Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]]


class Provider:
    name = ""
    hint = "not configured"
    limits: Limits

    def __init__(self, ledger: Ledger, post: Post | None = None, sleep: Callable[[float], None] = time.sleep):
        self.ledger, self.post, self.sleep = ledger, post or _post_json, sleep

    def available(self) -> bool:
        raise NotImplementedError

    def _request(self, messages: list[dict[str, str]], max_tokens: int, json_mode: bool) -> dict[str, Any]:
        raise NotImplementedError

    def _reserve(self, estimate: int) -> None:
        """Wait for the minute budget, refuse if the day budget (or a single call) can not fit."""
        lim = self.limits
        if estimate > lim.tpm:
            raise LlmBudgetExceeded(f"{self.name}: one call (~{estimate} tokens) is larger than the per-minute budget {lim.tpm}")
        requests_day, tokens_day = self.ledger.day_totals(self.name)
        if requests_day + 1 > lim.rpd or tokens_day + estimate > lim.tpd:
            raise LlmBudgetExceeded(f"{self.name}: daily budget used ({requests_day} requests, {tokens_day} tokens)")
        for _ in range(3):
            requests_min, tokens_min, wait = self.ledger.minute_totals(self.name)
            if requests_min + 1 <= lim.rpm and tokens_min + estimate <= lim.tpm:
                return
            self.sleep(min(wait + 0.5, 61.0))
        raise LlmBudgetExceeded(f"{self.name}: per-minute budget still full after waiting")

    def chat(self, system: str, user: str, max_tokens: int = 600, json_mode: bool = True) -> str:
        if json_mode:                                      # some endpoints insist on the lower-case word "json" in the prompt
            system = f"{system}\nRespond with a single json object and nothing else."
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        estimate = estimate_tokens(system, user) + max_tokens
        self._reserve(estimate)
        self.ledger.record(self.name, estimate)
        try:
            data = self._request(messages, max_tokens, json_mode)
        except LlmError as err:
            if "HTTP 429" in str(err):                      # the provider's own limiter: back off, do not retry here
                self.ledger.record(self.name, self.limits.tpm)
            raise
        usage = (data.get("usage") or {}).get("total_tokens")
        if isinstance(usage, int):
            self.ledger.correct(self.name, estimate, usage)
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as err:
            raise LlmError(f"{self.name}: unexpected response shape") from err


class DatabricksProvider(Provider):
    """Foundation Model endpoint of the workspace. On a cluster or serverless notebook the runtime's own identity is used (nothing to set up);
    on a laptop the Databricks login (`databricks auth login`). A PAT can be given as the secrets `databricks_token` and `databricks_host`."""
    name = "databricks"
    hint = "not logged in (run `databricks auth login`, and set DATABRICKS_CONFIG_PROFILE if your profile is not the default)"

    def __init__(self, ledger: Ledger, post: Post | None = None, sleep: Callable[[float], None] = time.sleep,
                 endpoint: str | None = None, limits: Limits | None = None):
        super().__init__(ledger, post, sleep)
        self.endpoint = os.environ.get("CDG_DATABRICKS_MODEL") or endpoint or "databricks-meta-llama-3-3-70b-instruct"
        self.limits = limits or DEFAULT_LIMITS                  # our own budget; the workspace enforces its own on top
        self._auth: tuple[str, str] | None = None
        self.auth_errors: list[str] = []

    def _credentials(self) -> tuple[str, str] | None:
        """(workspace host, bearer token), tried in this order: 1. explicit (secrets databricks_host + databricks_token), 2. the Databricks SDK's
        default authentication: on a cluster or serverless notebook the runtime's own identity (nothing to configure), on a laptop the profile in
        $DATABRICKS_CONFIG_PROFILE (OAuth after `databricks auth login`); a fresh token every call, so a long run does not outlive it, 3. the
        Databricks CLI itself, for a laptop without the SDK."""
        if self._auth:
            return self._auth
        host, token = os.environ.get("DATABRICKS_HOST") or get_secret("databricks_host"), get_secret("databricks_token")
        if host and token:
            self._auth = (host.rstrip("/"), token)
            return self._auth
        try:
            from databricks.sdk.core import Config  # type: ignore
            cfg = Config(profile=os.environ["DATABRICKS_CONFIG_PROFILE"]) if os.environ.get("DATABRICKS_CONFIG_PROFILE") else Config()
            header = cfg.authenticate().get("Authorization", "")
            if cfg.host and header.startswith("Bearer "):
                return cfg.host.rstrip("/"), header[len("Bearer "):]
        except Exception as err:
            self.auth_errors.append(f"SDK: {type(err).__name__}: {str(err)[:200]}")
        try:                                                  # the CLI (profile in $DATABRICKS_CONFIG_PROFILE, else the CLI's default)
            profile = ["--profile", os.environ["DATABRICKS_CONFIG_PROFILE"]] if os.environ.get("DATABRICKS_CONFIG_PROFILE") else []
            described = subprocess.run(["databricks", "auth", "describe", "-o", "json", *profile], capture_output=True, text=True, timeout=30)
            info = json.loads(described.stdout).get("details", {}) if described.returncode == 0 else {}
            host = info.get("host") or (info.get("configuration", {}).get("host") or {}).get("value")
            out = subprocess.run(["databricks", "auth", "token", *profile], capture_output=True, text=True, timeout=30)
            token = json.loads(out.stdout).get("access_token") if out.returncode == 0 else None
        except (OSError, ValueError, subprocess.SubprocessError) as err:
            self.auth_errors.append(f"CLI: {type(err).__name__}: {str(err)[:200]}")
            return None
        if host and token:
            self._auth = (host.rstrip("/"), token)
        return self._auth

    def available(self) -> bool:
        return self._credentials() is not None

    def _request(self, messages, max_tokens, json_mode):
        creds = self._credentials()
        if not creds:
            raise LlmError("databricks: no host / token")
        host, token = creds
        body = {"messages": messages, "temperature": 0, "max_tokens": max_tokens}      # no response_format: the prompt asks for json, the parser is tolerant
        return self.post(f"{host}/serving-endpoints/{self.endpoint}/invocations", {"Authorization": f"Bearer {token}"}, body)


class LlmClient:
    def __init__(self, providers: list[Provider]):
        self.providers = providers
        self.last_provider: str | None = None

    @property
    def available(self) -> bool:
        return any(p.available() for p in self.providers)

    def complete(self, system: str, user: str, max_tokens: int = 600, json_mode: bool = True) -> str:
        errors = []
        for p in self.providers:
            if not p.available():
                errors.append(f"{p.name}: {p.hint}" + (f" [{'; '.join(getattr(p, 'auth_errors', [])[-2:])}]" if getattr(p, "auth_errors", None) else ""))
                continue
            try:
                text = p.chat(system, user, max_tokens, json_mode)
                self.last_provider = p.name
                return text
            except LlmError as err:
                errors.append(str(err)[:160])
        raise LlmUnavailable("; ".join(errors) or "no LLM provider configured")

    def complete_json(self, system: str, user: str, max_tokens: int = 600) -> dict[str, Any]:
        text = self.complete(system, user, max_tokens, json_mode=True)
        data = parse_json_object(text)
        if data is None:
            raise LlmError("the model did not return a JSON object")
        return data


def parse_json_object(answer: str) -> dict[str, Any] | None:
    text = answer.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[4:] if text.lower().startswith("json") else text
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _limits(values: dict[str, int] | None, default: Limits) -> Limits:
    v = values or {}
    return Limits(rpm=int(v.get("requests_per_minute", default.rpm)), tpm=int(v.get("tokens_per_minute", default.tpm)),
                  rpd=int(v.get("requests_per_day", default.rpd)), tpd=int(v.get("tokens_per_day", default.tpd)))


DEFAULT_LIMITS = Limits(rpm=30, tpm=20_000, rpd=2_000, tpd=1_000_000)


def build_client(root: str | Path | None = None, post: Post | None = None, settings: dict[str, Any] | None = None) -> LlmClient:
    """The project's LLM client. `settings` is the `llm:` section of a config.yml (endpoint, budget); $CDG_DATABRICKS_MODEL wins over the endpoint."""
    cfg = settings or {}
    ledger = Ledger(Path(root or data_root()) / "llm_usage.json")
    return LlmClient([DatabricksProvider(ledger, post, endpoint=cfg.get("endpoint"), limits=_limits(cfg.get("budget"), DEFAULT_LIMITS))])
