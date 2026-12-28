# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1047: ``GET /api/v1/models`` carries ``subscription`` from ``models.yaml``.

Display grouping only: the flag must never change ``enabled`` or ``disabled_reason``.
The model catalog is in memory; availability runs through the real
``config.model_disabled_reason`` (keyless remote ``base_url`` models are usable, so
privacy mode is the only thing that can switch them off here).
"""

from __future__ import annotations

import ollama_client
import pytest

import config

_REMOTE = {"adapter": "openai", "model": "x", "base_url": "https://api.example.com/v1"}
_LOCAL = {"adapter": "openai", "model": "llama3.2:3b", "base_url": "http://ollama:11434/v1"}


@pytest.fixture
def catalog(monkeypatch):
    models = {
        "sub": {**_REMOTE, "label": "Claude Sub", "subscription": True},
        "quoted": {**_REMOTE, "label": "Quoted", "subscription": "true"},
        "online": {**_REMOTE, "label": "Online"},
        "local-sub": {**_LOCAL, "label": "Local Sub", "subscription": True},
    }
    monkeypatch.setattr(config, "_models_config", models)
    monkeypatch.setattr(ollama_client, "list_local_models", lambda timeout=5.0: [])
    return models


def _models(monkeypatch, *, blocks_remote: bool) -> dict[str, dict]:
    import main
    import services.privacy_mode as privacy_mode
    from fastapi.testclient import TestClient

    monkeypatch.setattr(privacy_mode, "blocks_remote_models", lambda user_id: blocks_remote)
    with TestClient(main.app) as client:
        res = client.get("/api/v1/models")
    assert res.status_code == 200
    return {m["id"]: m for m in res.json()["models"]}


def test_api_models_when_yaml_subscription_true_then_descriptor_subscription_true(
    monkeypatch, catalog
):
    by_id = _models(monkeypatch, blocks_remote=False)
    assert by_id["sub"]["subscription"] is True
    assert by_id["sub"]["enabled"] is True
    # Only YAML ``true`` counts: a quoted string is not a boolean.
    assert by_id["quoted"]["subscription"] is False


def test_api_models_when_key_absent_then_subscription_false(monkeypatch, catalog):
    by_id = _models(monkeypatch, blocks_remote=False)
    assert by_id["online"]["subscription"] is False


def test_api_models_when_local_model_has_subscription_then_false(monkeypatch, catalog):
    by_id = _models(monkeypatch, blocks_remote=False)
    assert by_id["local-sub"]["is_local"] is True
    assert by_id["local-sub"]["subscription"] is False


def test_api_models_when_subscription_model_blocked_by_privacy_then_reason_unchanged(
    monkeypatch, catalog
):
    by_id = _models(monkeypatch, blocks_remote=True)
    sub = by_id["sub"]
    assert (sub["enabled"], sub["disabled_reason"], sub["subscription"]) == (
        False,
        "privacy_mode",
        True,
    )
    # Positive control: the same flag on a local model leaves it usable under privacy mode.
    assert by_id["local-sub"]["enabled"] is True
