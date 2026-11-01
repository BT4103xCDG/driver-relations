"""The shared LLM client: Databricks Foundation Model only, with a budget that is enforced (minute window, day totals), tolerant JSON parsing,
and a clear message when no model can be reached."""
import json
from pathlib import Path

import pytest

from cdg_common import llm as L
from cdg_common.llm import DatabricksProvider, Ledger, Limits, LlmBudgetExceeded, LlmClient, LlmError, LlmUnavailable

BUDGET = Limits(rpm=22, tpm=6000, rpd=750, tpd=150000)


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class FakeApi:
    """Plays the serving endpoint: answers every call with a small json body and records what it was sent."""
    def __init__(self, tokens=200, fail=None):
        self.calls, self.tokens, self.fail = [], tokens, fail

    def __call__(self, url, headers, body):
        self.calls.append((url, headers, body))
        if self.fail:
            raise LlmError(self.fail)
        return {"choices": [{"message": {"content": '{"ok": true}'}}], "usage": {"total_tokens": self.tokens}}


def provider(api, clock, tmp_path=None, endpoint=None, limits=BUDGET):
    ledger = Ledger(tmp_path / "usage.json" if tmp_path else None, now=clock.now)
    p = DatabricksProvider(ledger, api, clock.sleep, endpoint=endpoint, limits=limits)
    p._auth = ("https://example.cloud.databricks.com", "token-123")
    return p, ledger


def test_the_request_goes_to_the_serving_endpoint_without_response_format(monkeypatch):
    monkeypatch.delenv("CDG_DATABRICKS_MODEL", raising=False)
    api, clock = FakeApi(), Clock()
    p, _ = provider(api, clock)
    assert p.chat("extract", "text") == '{"ok": true}'
    url, headers, body = api.calls[0]
    assert url == "https://example.cloud.databricks.com/serving-endpoints/databricks-meta-llama-3-3-70b-instruct/invocations"
    assert headers["Authorization"] == "Bearer token-123" and "response_format" not in body and body["temperature"] == 0 and body["max_tokens"] == 600
    assert "json" in body["messages"][0]["content"]                            # the endpoint wants the word json in the prompt


def test_the_endpoint_comes_from_the_settings_and_the_environment_wins(monkeypatch, tmp_path):
    monkeypatch.delenv("CDG_DATABRICKS_MODEL", raising=False)
    client = L.build_client(tmp_path, settings={"endpoint": "databricks-gpt-oss-20b", "budget": {"requests_per_minute": 5, "tokens_per_minute": 2000,
                                                                                               "requests_per_day": 50, "tokens_per_day": 25000}})
    p = client.providers[0]
    assert [x.name for x in client.providers] == ["databricks"] and p.endpoint == "databricks-gpt-oss-20b"
    assert (p.limits.rpm, p.limits.tpm, p.limits.rpd, p.limits.tpd) == (5, 2000, 50, 25000)
    monkeypatch.setenv("CDG_DATABRICKS_MODEL", "databricks-qwen3-next-80b-a3b-instruct")
    assert L.build_client(tmp_path).providers[0].endpoint == "databricks-qwen3-next-80b-a3b-instruct"


def test_requests_per_minute_never_exceed_the_budget():
    api, clock = FakeApi(tokens=10), Clock()
    p, _ = provider(api, clock)
    sent_at = []
    for _ in range(60):
        p.chat("s", "u", max_tokens=10)
        sent_at.append(clock.now())
    for t in sent_at:                                                                # in ANY sliding 60 s window: at most 22 requests
        assert sum(1 for u in sent_at if t <= u < t + 60) <= 22
    assert max(sent_at) - min(sent_at) > 60                                          # it waited instead of bursting


def test_tokens_per_minute_never_exceed_the_budget():
    api, clock = FakeApi(tokens=2500), Clock()
    p, _ = provider(api, clock)
    sent = []
    for _ in range(12):
        p.chat("s", "u", max_tokens=2500)                                            # (real usage never exceeds the reserved max_tokens + the prompt)
        sent.append((clock.now(), 2500))
    for t, _ in sent:
        assert sum(n for u, n in sent if t <= u < t + 60) <= 6000


def test_a_single_call_larger_than_the_minute_budget_is_refused_without_sending():
    api, clock = FakeApi(), Clock()
    p, _ = provider(api, clock)
    with pytest.raises(LlmBudgetExceeded, match="per-minute"):
        p.chat("s", "x" * 30_000, max_tokens=600)
    assert api.calls == []


def test_the_daily_request_budget_is_enforced_and_survives_a_restart(tmp_path):
    api, clock = FakeApi(tokens=5), Clock()
    p, _ = provider(api, clock, tmp_path)
    for _ in range(750):
        p.chat("s", "u", max_tokens=5)
        clock.t += 3                                                                  # keep the minute window clear
    with pytest.raises(LlmBudgetExceeded, match="daily budget"):
        p.chat("s", "u", max_tokens=5)
    assert len(api.calls) == 750
    again, _ = provider(FakeApi(), clock, tmp_path)                                   # a new process reads the same ledger file
    with pytest.raises(LlmBudgetExceeded):
        again.chat("s", "u", max_tokens=5)
    clock.t += 86_400                                                                 # next day
    assert again.chat("s", "u", max_tokens=5)


def test_the_daily_token_budget_is_enforced(tmp_path):
    api, clock = FakeApi(tokens=5900), Clock()
    p, _ = provider(api, clock, tmp_path)
    sent = 0
    with pytest.raises(LlmBudgetExceeded, match="daily budget"):
        for _ in range(100):
            p.chat("s", "u", max_tokens=5900)
            sent += 5900
            clock.t += 61
    assert sent <= 150_000 and len(api.calls) == sent // 5900


def test_actual_usage_replaces_the_estimate_in_the_ledger(tmp_path):
    api, clock = FakeApi(tokens=123), Clock()
    p, ledger = provider(api, clock, tmp_path)
    p.chat("s", "u", max_tokens=600)
    assert ledger.day_totals("databricks") == (1, 123) and json.loads((tmp_path / "usage.json").read_text())["databricks"]["tokens"] == 123


def test_a_rate_limited_endpoint_falls_over_to_the_next_one():
    clock = Clock()
    ledger = Ledger(None, now=clock.now)
    bad = DatabricksProvider(ledger, FakeApi(fail="HTTP 429: slow down"), clock.sleep, endpoint="databricks-meta-llama-3-3-70b-instruct", limits=BUDGET)
    good = DatabricksProvider(ledger, FakeApi(), clock.sleep, endpoint="databricks-gpt-oss-20b", limits=BUDGET)
    bad._auth = good._auth = ("https://example.cloud.databricks.com", "t")
    client = LlmClient([bad, good])
    assert client.complete_json("s", "u") == {"ok": True} and client.last_provider == "databricks"


def test_when_the_endpoint_fails_the_client_raises_unavailable_and_never_guesses():
    clock = Clock()
    p = DatabricksProvider(Ledger(None, now=clock.now), FakeApi(fail="HTTP 500: boom"), clock.sleep, limits=BUDGET)
    p._auth = ("https://example.cloud.databricks.com", "t")
    with pytest.raises(LlmUnavailable, match="500"):
        LlmClient([p]).complete("s", "u")
    assert LlmClient([]).available is False
    with pytest.raises(LlmUnavailable, match="no LLM provider configured"):
        LlmClient([]).complete("s", "u")


def test_not_logged_in_gives_an_actionable_message(monkeypatch):
    clock = Clock()
    p = DatabricksProvider(Ledger(None, now=clock.now), FakeApi(), clock.sleep, limits=BUDGET)
    monkeypatch.setattr(DatabricksProvider, "_credentials", lambda self: None)
    assert p.available() is False
    with pytest.raises(LlmUnavailable, match="databricks auth login"):
        LlmClient([p]).complete("s", "u")


def test_only_databricks_exists_and_no_other_model_vendor_is_referenced():
    source = Path(L.__file__).read_text().lower()
    assert not hasattr(L, "GroqProvider") and "groq" not in source
    assert "api.anthropic.com" not in source and "import anthropic" not in source and "claude-" not in source


def test_json_answers_are_parsed_tolerantly():
    assert L.parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert L.parse_json_object('Sure! {"a": {"b": 2}} done') == {"a": {"b": 2}}
    assert L.parse_json_object("no json here") is None and L.parse_json_object("[1, 2]") is None
