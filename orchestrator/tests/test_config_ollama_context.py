# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-974: OLLAMA_CONTEXT_LENGTH parsing, the Ollama predicate, the boot line."""

from __future__ import annotations

import logging

import pytest

import config


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv("OLLAMA_CONTEXT_LENGTH", raising=False)
    monkeypatch.setattr(config, "_ollama_context_warned", set())


@pytest.mark.parametrize(
    ("raw", "expected", "code"),
    [
        (None, 8192, None),
        ("", 8192, None),
        ("  ", 8192, None),
        ("16384", 16384, None),
        ("1024", 1024, "ollama_context_length_small"),
        ("8k", 4096, "ollama_context_length_invalid"),
        ("-1", 4096, "ollama_context_length_invalid"),
        ("0", 4096, "ollama_context_length_invalid"),
        ("8192.5", 4096, "ollama_context_length_invalid"),
    ],
)
def test_get_ollama_context_length(monkeypatch, caplog, raw, expected, code) -> None:
    if raw is not None:
        monkeypatch.setenv("OLLAMA_CONTEXT_LENGTH", raw)
    with caplog.at_level(logging.WARNING, logger=config.__name__):
        assert config.get_ollama_context_length() == expected
    codes = [r.getMessage().split(":")[0] for r in caplog.records]
    assert codes == ([code] if code else [])


def test_invalid_value_warned_once(monkeypatch, caplog) -> None:
    with caplog.at_level(logging.WARNING, logger=config.__name__):
        monkeypatch.setenv("OLLAMA_CONTEXT_LENGTH", "8k")
        for _ in range(3):
            config.get_ollama_context_length()
        assert len(caplog.records) == 1
        monkeypatch.setenv("OLLAMA_CONTEXT_LENGTH", "9k")
        config.get_ollama_context_length()
        assert len(caplog.records) == 2


def test_long_invalid_value_is_cut_in_the_log(monkeypatch, caplog) -> None:
    monkeypatch.setenv("OLLAMA_CONTEXT_LENGTH", "x" * 500)
    with caplog.at_level(logging.WARNING, logger=config.__name__):
        config.get_ollama_context_length()
    assert len(caplog.text) < 400


def test_is_ollama_config() -> None:
    assert config.is_ollama_config({"base_url": "http://ollama:11434/v1"})
    assert config.is_ollama_config(
        {"base_url": "http://192.168.1.20:11434/v1", "dynamic_ollama": True}
    )
    assert not config.is_ollama_config({"base_url": "https://api.openai.com/v1"})
    assert not config.is_ollama_config({})


def test_dynamic_models_carry_ceiling(monkeypatch) -> None:
    import ollama_client

    monkeypatch.setattr(config, "_models_config", {})
    monkeypatch.setattr(ollama_client, "list_local_models", lambda: [{"name": "qwen:7b"}])
    entry = config._dynamic_ollama_models()["qwen"]
    assert entry["context_budget"] == 8192
    monkeypatch.setenv("OLLAMA_CONTEXT_LENGTH", "16384")
    assert config._dynamic_ollama_models()["qwen"]["context_budget"] == 16384


def test_log_ollama_context_length_line(caplog) -> None:
    with caplog.at_level(logging.INFO, logger=config.__name__):
        config.log_ollama_context_length()
    (msg,) = [r.getMessage() for r in caplog.records if "ollama_context_length" in r.getMessage()]
    assert "8192" in msg and str(config.get_ollama_planning_ceiling()) in msg


def test_boot_check_logs_context_length_and_survives_failure(monkeypatch, caplog) -> None:
    from services import task_models

    monkeypatch.setattr(task_models, "check_tasks_at_boot", lambda: None)
    with caplog.at_level(logging.INFO, logger=config.__name__):
        config._check_background_model_defaults()
    assert any(r.getMessage().startswith("ollama_context_length:") for r in caplog.records)

    def boom():
        raise RuntimeError("nope")

    monkeypatch.setattr(config, "log_ollama_context_length", boom)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=config.__name__):
        config._check_background_model_defaults()  # must not raise
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_get_llm_provider_passes_is_ollama(monkeypatch) -> None:
    entry = {
        "adapter": "openai",
        "model": "qwen:7b",
        "base_url": "http://192.168.1.20:11434/v1",
        "dynamic_ollama": True,
        "tools": False,
    }
    monkeypatch.setattr(
        config,
        "_models_config",
        {"qwen": entry, "qwen-proxied": {**entry, "proxy_url": "http://litellm:4000"}},
    )
    monkeypatch.setattr(config, "_instances", {})
    from services import privacy_mode

    monkeypatch.setattr(privacy_mode, "assert_remote_allowed", lambda *a, **k: None)
    built = {}

    from adapters import openai_llm

    real_init = openai_llm.OpenAILLM.__init__

    def spy(self, *a, **k):
        real_init(self, *a, **k)
        built[k["model"] + str(k.get("base_url"))] = self._is_ollama

    monkeypatch.setattr(openai_llm.OpenAILLM, "__init__", spy)
    config.get_llm_provider("qwen")
    config.get_llm_provider("qwen-proxied")
    assert built["qwen:7bhttp://192.168.1.20:11434/v1"] is True
    assert built["qwen:7bhttp://litellm:4000"] is False
