# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-974: the Ollama planning ceiling in get_budget()."""

from __future__ import annotations

import logging

import pytest
from tests._task_models_support import CLOUD
from tests._task_models_support import install

import config
from services import context_budget

_DYNAMIC = {
    "qwen": {
        "adapter": "openai",
        "model": "qwen:7b",
        "base_url": "http://ollama:11434/v1",
        "tools": False,
        "dynamic_ollama": True,
    }
}
_BIG_OLLAMA = {
    "adapter": "openai",
    "model": "big",
    "base_url": "http://ollama:11434/v1",
    "context_budget": 32768,
}


def test_get_budget_caps_ollama_at_ceiling(monkeypatch) -> None:
    install(monkeypatch, models={"big": dict(_BIG_OLLAMA)})  # factor 1.0, env unset
    assert context_budget.get_budget("big") == 8192
    monkeypatch.setenv("OLLAMA_CONTEXT_LENGTH", "16384")
    assert context_budget.get_budget("big") == 16384


def test_get_budget_ollama_below_ceiling_kept(monkeypatch) -> None:
    install(monkeypatch, models={"small": {**_BIG_OLLAMA, "context_budget": 4096}})
    assert context_budget.get_budget("small") == 4096


def test_get_budget_dynamic_ollama_gets_ceiling_without_warning(monkeypatch, caplog) -> None:
    install(monkeypatch, models=dict(_DYNAMIC))
    with caplog.at_level(logging.WARNING):
        assert context_budget.get_budget("qwen") == 8192
    assert not any("No context_budget" in r.getMessage() for r in caplog.records)


def test_get_budget_cloud_unchanged(monkeypatch, caplog) -> None:
    install(monkeypatch, models={"cloud": {**CLOUD, "context_budget": 100000}})
    assert context_budget.get_budget("cloud") == 100000
    install(
        monkeypatch, models={"cloud2": {k: v for k, v in CLOUD.items() if k != "context_budget"}}
    )
    with caplog.at_level(logging.WARNING):
        assert context_budget.get_budget("cloud2") == 2048
    assert any("No context_budget" in r.getMessage() for r in caplog.records)


def test_get_budget_applies_planning_factor(monkeypatch) -> None:
    install(monkeypatch, models={"big": dict(_BIG_OLLAMA), "cloud": dict(CLOUD)})
    monkeypatch.setattr(config, "_OLLAMA_PLANNING_FACTOR", 0.75)
    assert context_budget.get_budget("big") == 6144
    assert context_budget.get_budget("cloud") == CLOUD["context_budget"]


def test_shipped_planning_factor_matches_pass0_ratio() -> None:
    # Pass 0 step 3 measured estimate/real = 0.8499 (< 0.85) -> 0.75.
    assert config._OLLAMA_PLANNING_FACTOR == 0.75
    assert pytest.approx(config.get_ollama_planning_ceiling()) == 6144
