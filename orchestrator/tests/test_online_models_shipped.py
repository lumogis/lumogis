# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The shipped online models: each has a dated row, none is retired, each builds as written."""

from __future__ import annotations

import datetime
import importlib.util
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

import config

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "check_online_models.py"

_spec = importlib.util.spec_from_file_location("check_online_models", SCRIPT)
script = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = script  # dataclass looks its module up here
_spec.loader.exec_module(script)

RETIRED = {
    "claude-sonnet-4-20250514",
    "gpt-4o",
    "grok-2-latest",
    "gemini-2.0-flash",
}


def _models() -> dict:
    return yaml.safe_load((REPO / "config" / "models.yaml").read_text())["models"]


def test_every_online_entry_has_a_row_with_the_same_model():
    online = {a: c["model"] for a, c in _models().items() if c.get("api_key_env")}
    assert {r.alias: r.model for r in script.MODELS} == online
    assert len(script.MODELS) == len(online)


def test_no_retired_id_ships():
    ids = [c["model"] for c in _models().values()]
    litellm = yaml.safe_load((REPO / "config" / "litellm.yaml").read_text())["model_list"]
    ids += [m["litellm_params"]["model"].split("/")[-1] for m in litellm]
    assert not RETIRED.intersection(ids)


EXPECTED = {
    "claude": {"model": "claude-sonnet-5-6", "thinking": "adaptive", "thinking_budget": 2048},
    "chatgpt": {
        "model": "gpt-6-luna",
        "thinking_room": 8192,
        "tools_reasoning_effort": "none",
    },
    "grok": {"model": "grok-4.7", "thinking_room": 8192, "tools_reasoning_effort": None},
    "perplexity": {"model": "sonar-pro", "thinking_room": 0, "tools_reasoning_effort": None},
    "gemini": {
        "model": "gemini-3.8-flash",
        "thinking_room": 8192,
        "tools_reasoning_effort": None,
    },
    "mistral": {
        "model": "mistral-large-latest",
        "thinking_room": 8192,
        "tools_reasoning_effort": None,
    },
}


@pytest.mark.parametrize("alias", EXPECTED)
def test_the_provider_is_built_as_the_entry_says(monkeypatch, alias):
    built: list[dict] = []

    class _Stub:
        def __init__(self, **kwargs):
            built.append(kwargs)

    for name, cls in (("anthropic_llm", "AnthropicLLM"), ("openai_llm", "OpenAILLM")):
        fake = types.ModuleType(f"adapters.{name}")
        setattr(fake, cls, _Stub)
        monkeypatch.setitem(sys.modules, f"adapters.{name}", fake)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(config, "_models_config", _models())
    monkeypatch.setattr("services.privacy_mode.assert_remote_allowed", lambda *a, **kw: None)
    monkeypatch.setattr("services.privacy_mode.assert_use_allowed", lambda *a, **kw: None)
    monkeypatch.setattr("services.llm_connector_map.effective_api_key", lambda *a: "k")
    monkeypatch.delitem(config._instances, f"llm:_global:{alias}", raising=False)
    try:
        config.get_llm_provider(alias)
    finally:
        config._instances.pop(f"llm:_global:{alias}", None)
    assert {k: built[0].get(k) for k in EXPECTED[alias]} == EXPECTED[alias]


# -- the date check ------------------------------------------------------------------------


def _run(today: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--today", today], capture_output=True, text=True, check=False
    )


def test_the_check_passes_today():
    result = _run("2026-12-25")
    assert result.returncode == 0, result.stderr


def test_the_check_fails_on_a_review_date_and_names_the_row():
    assert _run("2027-01-30").returncode == 0
    result = _run("2027-01-31")
    assert result.returncode == 1
    for part in ("perplexity", "sonar-pro", "2027-01-31", "https://", "config/models.yaml"):
        assert part in result.stderr
    assert "claude" not in result.stderr


def test_the_check_fails_45_days_before_an_end_date():
    ends = datetime.date(2030, 6, 1)
    row = script.OnlineModel("a", "m", ends, datetime.date(2031, 1, 1), "s")
    first = ends - datetime.timedelta(days=45)
    assert script.failing_rows((row,), first - datetime.timedelta(days=1)) == []
    (line,) = script.failing_rows((row,), first)
    assert "a (m)" in line and "2030-06-01" in line
