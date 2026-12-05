# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017: ``config.model_accepts_images`` and the cached Ollama ``/api/show`` probe.

The fakes copy the real client: ``httpx.post`` returns a real ``httpx.Response`` (so
``raise_for_status`` raises ``HTTPStatusError`` on a 404 exactly as it does for Ollama's
"model not found"), and a down Ollama raises ``httpx.ConnectError`` / ``ReadTimeout``.
"""

from __future__ import annotations

import httpx
import ollama_client
import pytest

import config

_URL = "http://ollama:11434/api/show"


class _Show:
    """Replaces ``ollama_client.httpx.post``; records calls, answers per model name."""

    def __init__(self, answers: dict[str, object]) -> None:
        self.answers = answers
        self.calls: list[dict] = []

    def __call__(self, url, *, json=None, timeout=None, **_kw):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        answer = self.answers[json["model"]]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):  # an HTTP status with Ollama's error body
            return httpx.Response(
                answer,
                json={"error": "model not found"},
                request=httpx.Request("POST", url),
            )
        return httpx.Response(200, json=answer, request=httpx.Request("POST", url))


@pytest.fixture(autouse=True)
def _fresh_cache():
    ollama_client.clear_capabilities_cache()
    yield
    ollama_client.clear_capabilities_cache()


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(ollama_client.time, "monotonic", lambda: now[0])
    return now


def _install(monkeypatch, answers) -> _Show:
    show = _Show(answers)
    monkeypatch.setattr(ollama_client.httpx, "post", show)
    return show


# -- ollama_client.show_capabilities ----------------------------------------------------


def test_show_capabilities_when_ollama_lists_vision_then_returns_the_set(monkeypatch):
    show = _install(monkeypatch, {"qwen2.5vl:3b": {"capabilities": ["completion", "vision"]}})
    assert ollama_client.show_capabilities("qwen2.5vl:3b") == frozenset({"completion", "vision"})
    assert show.calls[0]["url"] == _URL
    assert show.calls[0]["json"]["model"] == "qwen2.5vl:3b"
    assert show.calls[0]["timeout"] == 2.0


def test_show_capabilities_when_old_ollama_sends_no_capabilities_then_empty(monkeypatch):
    _install(monkeypatch, {"m": {"details": {"family": "llama"}}})
    assert ollama_client.show_capabilities("m") == frozenset()


def test_show_capabilities_when_called_twice_then_one_request(monkeypatch):
    show = _install(monkeypatch, {"m": {"capabilities": ["vision"]}})
    ollama_client.show_capabilities("m")
    ollama_client.show_capabilities("m")
    assert len(show.calls) == 1


def test_show_capabilities_when_ttl_passes_then_asks_again(monkeypatch, clock):
    show = _install(monkeypatch, {"m": {"capabilities": ["vision"]}})
    ollama_client.show_capabilities("m")
    clock[0] += 599
    ollama_client.show_capabilities("m")
    assert len(show.calls) == 1
    clock[0] += 2
    ollama_client.show_capabilities("m")
    assert len(show.calls) == 2


def test_show_capabilities_when_model_not_found_then_empty_and_failure_cached_60s(
    monkeypatch, clock
):
    # Ollama answers 404 (it is up, the model is gone): a failure, cached 60 s ...
    show = _install(monkeypatch, {"gone": 404, "other": {"capabilities": ["vision"]}})
    assert ollama_client.show_capabilities("gone") == frozenset()
    assert ollama_client.show_capabilities("gone") == frozenset()
    assert len(show.calls) == 1
    # ... and it is not "Ollama is down": another model is still asked.
    assert ollama_client.show_capabilities("other") == frozenset({"vision"})
    clock[0] += 61
    ollama_client.show_capabilities("gone")
    assert [c["json"]["model"] for c in show.calls] == ["gone", "other", "gone"]


def test_show_capabilities_when_connection_times_out_then_other_models_skip_the_call(
    monkeypatch, clock
):
    show = _install(
        monkeypatch,
        {"a": httpx.ReadTimeout("slow"), "b": {"capabilities": ["vision"]}},
    )
    assert ollama_client.show_capabilities("a") == frozenset()
    # B was never cached: inside the unreachable window it is answered without a call.
    assert ollama_client.show_capabilities("b") == frozenset()
    assert [c["json"]["model"] for c in show.calls] == ["a"]
    # After 60 s the window is over and B is asked (and is not remembered as failed).
    clock[0] += 61
    assert ollama_client.show_capabilities("b") == frozenset({"vision"})
    assert [c["json"]["model"] for c in show.calls] == ["a", "b"]


def test_show_capabilities_when_connect_error_then_window_opens(monkeypatch, clock):
    show = _install(
        monkeypatch,
        {"a": httpx.ConnectError("refused"), "b": {"capabilities": ["vision"]}},
    )
    ollama_client.show_capabilities("a")
    ollama_client.show_capabilities("b")
    assert len(show.calls) == 1


def test_show_capabilities_when_pull_or_delete_then_that_entry_is_cleared(monkeypatch):
    show = _install(monkeypatch, {"m": {"capabilities": ["vision"]}})
    ollama_client.show_capabilities("m")
    monkeypatch.setattr(ollama_client.httpx, "post", lambda url, **kw: _pull_ok(url, show, kw))
    # pull_model posts to /api/pull; patch only that, delegate /api/show to the fake.
    ollama_client.pull_model("m")
    ollama_client.show_capabilities("m")
    assert [c["json"]["model"] for c in show.calls] == ["m", "m"]

    monkeypatch.setattr(
        ollama_client.httpx,
        "request",
        lambda method, url, **kw: httpx.Response(200, request=httpx.Request(method, url)),
    )
    ollama_client.delete_model("m")
    ollama_client.show_capabilities("m")
    assert len(show.calls) == 3


def _pull_ok(url, show, kw):
    if url.endswith("/api/pull"):
        return httpx.Response(200, json={"status": "success"}, request=httpx.Request("POST", url))
    return show(url, **kw)


# -- config.model_accepts_images --------------------------------------------------------

_LLAMA = {"adapter": "openai", "model": "llama3.2:3b", "base_url": "http://ollama:11434/v1"}


@pytest.fixture
def catalog(monkeypatch):
    """A models.yaml in memory plus an Ollama that has pulled nothing else."""
    models = {
        "claude": {"adapter": "anthropic", "model": "claude-x", "vision": True},
        "grok": {
            "adapter": "openai",
            "model": "grok",
            "base_url": "https://api.x.ai/v1",
            "vision": False,
        },
        "vl": {**_LLAMA, "model": "qwen2.5vl:3b"},
        "llama": dict(_LLAMA),
        "tuned": {**_LLAMA, "model": "qwen2.5vl:3b", "vision": False},
        "unflagged-cloud": {
            "adapter": "openai",
            "model": "x",
            "base_url": "https://api.example.com/v1",
        },
    }
    monkeypatch.setattr(config, "_models_config", models)
    monkeypatch.setattr(ollama_client, "list_local_models", lambda timeout=5.0: [])
    return models


def test_model_accepts_images_when_yaml_vision_true_then_true_without_a_probe(monkeypatch, catalog):
    show = _install(monkeypatch, {})
    assert config.model_accepts_images("claude") is True
    assert show.calls == []


def test_model_accepts_images_when_yaml_vision_false_on_ollama_then_false_without_a_probe(
    monkeypatch, catalog
):
    show = _install(monkeypatch, {})
    assert config.model_accepts_images("tuned") is False
    assert config.model_accepts_images("grok") is False
    assert show.calls == []


def test_model_accepts_images_when_ollama_reports_vision_then_true(monkeypatch, catalog):
    show = _install(monkeypatch, {"qwen2.5vl:3b": {"capabilities": ["completion", "vision"]}})
    assert config.model_accepts_images("vl") is True
    # The probe asks for the pulled model's own name, not the alias.
    assert show.calls[0]["json"]["model"] == "qwen2.5vl:3b"


def test_model_accepts_images_when_ollama_reports_no_vision_then_false(monkeypatch, catalog):
    _install(monkeypatch, {"llama3.2:3b": {"capabilities": ["completion"]}})
    assert config.model_accepts_images("llama") is False


def test_model_accepts_images_when_probe_fails_then_false_and_not_asked_again(monkeypatch, catalog):
    show = _install(monkeypatch, {"llama3.2:3b": 500})
    assert config.model_accepts_images("llama") is False
    assert config.model_accepts_images("llama") is False
    assert len(show.calls) == 1


def test_model_accepts_images_when_cloud_model_has_no_flag_then_false_without_a_probe(
    monkeypatch, catalog
):
    show = _install(monkeypatch, {})
    assert config.model_accepts_images("unflagged-cloud") is False
    assert show.calls == []


def test_model_accepts_images_when_model_unknown_then_false(monkeypatch, catalog):
    show = _install(monkeypatch, {})
    assert config.model_accepts_images("no-such-model") is False
    assert show.calls == []


def test_model_accepts_images_when_dynamic_ollama_model_reports_vision_then_true(
    monkeypatch, catalog
):
    monkeypatch.setattr(
        ollama_client,
        "list_local_models",
        lambda timeout=5.0: [{"name": "gemma3:4b"}],
    )
    _install(monkeypatch, {"gemma3:4b": {"capabilities": ["completion", "vision"]}})
    assert config.model_accepts_images("gemma3") is True


# -- GET /api/v1/models -----------------------------------------------------------------


def test_api_models_when_listed_then_each_descriptor_carries_accepts_images(monkeypatch, catalog):
    import main
    import services.privacy_mode as privacy_mode
    from fastapi.testclient import TestClient

    _install(
        monkeypatch,
        {
            "llama3.2:3b": {"capabilities": ["completion"]},
            "qwen2.5vl:3b": {"capabilities": ["vision"]},
        },
    )
    monkeypatch.setattr(privacy_mode, "blocks_remote_models", lambda user_id: False)
    monkeypatch.setattr(config, "model_disabled_reason", lambda model, **_: None)
    with TestClient(main.app) as client:
        body = client.get("/api/v1/models").json()
    by_id = {m["id"]: m["accepts_images"] for m in body["models"]}
    assert by_id["claude"] is True
    assert by_id["grok"] is False
    assert by_id["vl"] is True
    assert by_id["llama"] is False
    assert by_id["tuned"] is False
