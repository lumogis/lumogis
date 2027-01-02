# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1036: Ollama models count as local whatever OLLAMA_URL looks like.

On a host install (docs/guides/gpu-setup.md) OLLAMA_URL is an IP address or
host.docker.internal, with no "ollama" in it. Models found by asking Ollama, and
models.yaml entries at the OLLAMA_URL address, must still count as local, so
local-only privacy mode allows them. Cloud models and arbitrary URLs stay remote.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import config
from services import outbound_http_url
from services import privacy_mode

_CLOUD = {
    "adapter": "openai",
    "model": "gpt-4o",
    "base_url": "https://api.openai.com/v1",
    "api_key_env": "OPENAI_API_KEY",
}


def _models(ollama_url: str) -> dict:
    base = ollama_url.rstrip("/") + "/v1"
    return {
        # Built like config._dynamic_ollama_models() builds a discovered model.
        "llama3.2": {
            "adapter": "openai",
            "model": "llama3.2:3b",
            "base_url": base,
            "dynamic_ollama": True,
        },
        # A hand-written models.yaml entry pointing at the same Ollama.
        "qwen-host": {"adapter": "openai", "model": "qwen2.5:7b", "base_url": base},
        # Same IP, other port: not the configured Ollama.
        "other-port": {
            "adapter": "openai",
            "model": "x",
            "base_url": "http://192.168.1.5:8080/v1",
        },
        "gpt": dict(_CLOUD),
    }


@pytest.fixture(params=["http://192.168.1.5:11434", "http://host.docker.internal:11434"])
def host_ollama(request, monkeypatch):
    url = request.param
    models = _models(url)
    monkeypatch.setenv("OLLAMA_URL", url)

    def _get(name):
        if name not in models:
            raise ValueError(name)
        return dict(models[name])

    monkeypatch.setattr(config, "get_model_config", _get)
    return url


def test_discovered_model_is_local(host_ollama):
    assert config.is_local_model("llama3.2")


def test_yaml_entry_at_ollama_url_is_local(host_ollama):
    assert config.is_local_model("qwen-host")


def test_cloud_and_other_hosts_stay_remote(host_ollama):
    assert not config.is_local_model("gpt")
    if "192.168.1.5" in host_ollama:
        assert not config.is_local_model("other-port")
    assert not config.is_local_model("unknown-model")


def test_local_only_privacy_allows_host_ollama_and_blocks_cloud(host_ollama, monkeypatch):
    monkeypatch.setattr(privacy_mode, "blocks_remote_models", lambda _uid: True)
    assert not privacy_mode.is_remote_model("llama3.2")
    assert privacy_mode.is_remote_model("gpt")
    # Both paths of the shared privacy rule (resolved policy and per-request hint).
    assert not config._model_blocked_by_privacy("llama3.2", None, None)
    assert config._model_blocked_by_privacy("gpt", None, None)
    assert not config._model_blocked_by_privacy("llama3.2", None, True)
    assert config._model_blocked_by_privacy("gpt", None, True)


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.openai.com/v1",
        "http://192.168.1.6:11434/v1",
        "",
        "not a url",
    ],
)
def test_is_ollama_config_does_not_widen_to_arbitrary_urls(monkeypatch, base_url):
    monkeypatch.setenv("OLLAMA_URL", "http://192.168.1.5:11434")
    assert not config.is_ollama_config({"base_url": base_url})


def test_default_docker_install_unchanged(monkeypatch):
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    assert config.is_ollama_config({"base_url": "http://ollama:11434/v1"})
    assert not config.is_ollama_config(_CLOUD)


@pytest.mark.parametrize("url", ["http://ollama:11434", "http://host.docker.internal:11434"])
def test_loader_points_the_bundled_address_at_ollama_url(monkeypatch, tmp_path, url):
    path = tmp_path / "models.yaml"
    path.write_text(
        "models:\n"
        "  llama: {adapter: openai, model: a, base_url: 'http://ollama:11434/v1'}\n"
        "  slash: {adapter: openai, model: b, base_url: 'http://ollama:11434/v1/'}\n"
        "  own: {adapter: openai, model: c, base_url: 'http://ollama:11435/v1'}\n"
    )
    monkeypatch.setenv("MODELS_CONFIG", str(path))
    monkeypatch.setenv("OLLAMA_URL", url)
    monkeypatch.setattr(config, "_OLLAMA_BASE_URL", url + "/v1")
    monkeypatch.setattr(config, "_models_config", None)

    models = config._load_models_yaml()

    assert models["llama"]["base_url"] == url + "/v1"
    assert models["slash"]["base_url"] == url + "/v1"
    assert models["own"]["base_url"] == "http://ollama:11435/v1"
    assert config.is_local_model("llama")


# ── an "ollama" address is at home only when it leads there ──────────────────

_PUBLIC = ["93.184.216.34"]


def _entry(base_url: str, **extra) -> dict:
    return {"adapter": "openai", "model": "qwen2.5:7b", "base_url": base_url, **extra}


def _resolves(monkeypatch, answer) -> list[str]:
    """Every name lookup gives ``answer`` (addresses, or an exception to raise)."""
    asked: list[str] = []

    def lookup(host):
        asked.append(host)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(outbound_http_url, "_resolved_ips", lookup)
    return asked


def _is_local(monkeypatch, cfg: dict) -> bool:
    monkeypatch.setattr(config, "get_model_config", lambda name: cfg)
    return config.is_local_model("far")


@pytest.mark.parametrize(
    "answer",
    [
        _PUBLIC,
        ["100.101.102.103"],  # Tailscale
        OSError("no such name"),
        RuntimeError("the egress guard refused the lookup"),
    ],
    ids=["public", "tailscale", "unknown", "lookup-blocked"],
)
def test_an_ollama_name_that_does_not_lead_home_is_online(monkeypatch, answer):
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    monkeypatch.delenv("EMAIL_LLM_ALLOWLIST", raising=False)
    _resolves(monkeypatch, answer)
    assert _is_local(monkeypatch, _entry("https://ollama.example.com/v1")) is False


@pytest.mark.parametrize(
    "cfg,env",
    [
        (_entry("http://ollama:11434/v1"), {}),
        (_entry("http://ollama.example.com/v1", dynamic_ollama=True), {}),
        (_entry("http://ollama.example.com/v1"), {"OLLAMA_URL": "http://ollama.example.com"}),
        (
            _entry("http://ollama.example.com/v1"),
            {"EMAIL_LLM_ALLOWLIST": "ollama.example.com"},
        ),
    ],
    ids=["bundled", "discovered", "ollama-url", "allowlisted"],
)
def test_the_households_own_ollama_needs_no_lookup(monkeypatch, cfg, env):
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    monkeypatch.delenv("EMAIL_LLM_ALLOWLIST", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    asked = _resolves(monkeypatch, _PUBLIC)
    assert _is_local(monkeypatch, cfg) is True
    assert asked == []


@pytest.mark.parametrize(
    "url,address",
    [
        ("http://192.168.1.20/ollama/v1", "192.168.1.20"),
        ("http://ollama.lan:11434/v1", "10.0.0.7"),
    ],
)
def test_an_ollama_on_the_home_network_is_local(monkeypatch, url, address):
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    _resolves(monkeypatch, [address])
    assert _is_local(monkeypatch, _entry(url)) is True


def test_the_shipped_models_stay_at_home_without_a_lookup(monkeypatch):
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    shipped_file = Path(__file__).resolve().parents[2] / "config" / "models.yaml"
    monkeypatch.setenv("MODELS_CONFIG", str(shipped_file))
    monkeypatch.setattr(config, "_models_config", None)
    asked = _resolves(monkeypatch, AssertionError("no lookup"))
    shipped = [c for c in config._load_models_yaml().values() if config.is_ollama_config(c)]
    assert shipped and all(config.is_local_config(c) for c in shipped)
    assert asked == []


def test_a_blocked_member_is_told_what_to_do(monkeypatch):
    from routes.chat import _privacy_mode_blocked_response

    monkeypatch.delenv("OLLAMA_URL", raising=False)
    _resolves(monkeypatch, _PUBLIC)
    models = {"far": _entry("https://ollama.example.com/v1"), "gpt": dict(_CLOUD)}
    monkeypatch.setattr(config, "get_model_config", lambda name: models[name])

    far = _privacy_mode_blocked_response("far").body.decode()
    assert "If that computer is your own, an admin can set" in far
    assert "OLLAMA_URL" in far and "EMAIL_LLM_ALLOWLIST" in far
    assert "ollama.example.com" not in far
    assert "OLLAMA_URL" not in _privacy_mode_blocked_response("gpt").body.decode()


def test_start_up_warns_once_per_ollama_outside_the_home(monkeypatch, caplog):
    from services import task_models

    monkeypatch.delenv("OLLAMA_URL", raising=False)
    _resolves(monkeypatch, _PUBLIC)
    models = {
        "far": _entry("https://ollama.example.com/v1"),
        "near": _entry("http://ollama:11434/v1"),
        "service": {"adapter": "openai", "model": "x", "base_url": "https://ollama.com/v1"},
        "gpt": dict(_CLOUD),
    }
    monkeypatch.setattr(config, "_load_models_yaml", lambda: models)
    monkeypatch.setattr(task_models, "check_tasks_at_boot", lambda: None)
    with caplog.at_level("WARNING"):
        config._check_background_model_defaults()
    (line,) = [r.getMessage() for r in caplog.records if "outside_home" in r.getMessage()]
    assert "far" in line and "example.com" not in line
    assert "If that computer is your own, set" in line
