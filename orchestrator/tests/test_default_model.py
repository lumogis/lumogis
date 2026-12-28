# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``services.default_model`` — the one household default model rule (LUM-1061).

The real ``config`` enablement rules run (keys per person under sign-in, privacy
mode); only the model list, the store and the credential lookup are faked.
"""

from __future__ import annotations

import json

import pytest
from tests.test_privacy_mode import PrivacyFakeStore

import config
from services import default_model as dm

_MODELS = {
    "claude": {"adapter": "anthropic", "api_key_env": "ANTHROPIC_API_KEY"},
    "llama": {"adapter": "openai", "base_url": "http://ollama:11434/v1", "model": "llama3.2:3b"},
}


class Store(PrivacyFakeStore):
    pass


@pytest.fixture
def store(monkeypatch):
    s = Store()
    monkeypatch.setitem(config._instances, "metadata_store", s)
    models = dict(_MODELS)
    monkeypatch.setattr(config, "get_all_models_config", lambda: dict(models))
    monkeypatch.setattr(config, "get_model_config", lambda name: dict(models[name]))
    monkeypatch.setattr(
        config,
        "is_local_model",
        lambda name: "ollama" in (models.get(name, {}).get("base_url") or "").lower(),
    )
    # The env var, not a patched function: modules imported later bind `auth_enabled` itself.
    monkeypatch.setenv("AUTH_ENABLED", "true")
    s.models = models
    s.keys = set()  # user ids holding an Anthropic key

    from services import llm_connector_map

    monkeypatch.setattr(
        llm_connector_map, "_stored_tier", lambda uid, c: "user" if uid in s.keys else "none"
    )
    audit: list = []
    s.audit = audit

    def fake_write_audit(entry, reverse_token=None):
        audit.append(entry)
        return 1

    monkeypatch.setattr("actions.audit.write_audit", fake_write_audit)
    return s


# ── household_default_model ──────────────────────────────────────────


def test_stored_configured_default_wins(store) -> None:
    store.app_settings["default_model"] = "llama"
    assert dm.household_default_model() == "llama"


def test_stored_online_default_kept_under_auth_on(store) -> None:
    # No user holds a key for "no user": claude reads no_credentials for user_id=None,
    # which the old rule took as "fall back". It is still the household default.
    assert config.model_disabled_reason("claude", user_id=None) == "no_credentials"
    store.app_settings["default_model"] = "claude"
    assert dm.household_default_model() == "claude"


def test_stored_unknown_default_falls_back_to_first_enabled(store) -> None:
    store.app_settings["default_model"] = "gone"
    assert dm.household_default_model() == "llama"


def test_empty_stored_default_is_unset(store) -> None:
    store.app_settings["default_model"] = ""
    assert dm.household_default_model() == "llama"
    assert dm.household_default_model(fallback=False) is None


def test_no_stored_default_first_enabled(store) -> None:
    assert dm.household_default_model() == "llama"


def test_nothing_enabled_first_configured(store) -> None:
    store.models.pop("llama")
    assert dm.household_default_model() == "claude"


def test_no_models_none(store) -> None:
    store.models.clear()
    assert dm.household_default_model() is None


def test_fallback_false_returns_none_without_a_stored_default(store, monkeypatch) -> None:
    monkeypatch.setattr(dm, "_safe_is_enabled", lambda n: pytest.fail("walked enablement"))
    assert dm.household_default_model(fallback=False) is None


def test_given_model_map_is_used_not_reloaded(store, monkeypatch) -> None:
    monkeypatch.setattr(config, "get_all_models_config", lambda: pytest.fail("reloaded"))
    store.app_settings["default_model"] = "x"
    assert dm.household_default_model({"x": {}}, fallback=False) == "x"


# ── validate / set ───────────────────────────────────────────────────


def test_validate_unknown_raises_unknown_model(store) -> None:
    with pytest.raises(dm.DefaultModelError) as e:
        dm.validate_default_model("nope", admin_user_id="admin")
    assert e.value.code == "unknown_model"


def test_validate_disabled_for_admin_raises_model_disabled_with_reason(store) -> None:
    with pytest.raises(dm.DefaultModelError) as e:
        dm.validate_default_model("claude", admin_user_id="admin")
    assert (e.value.code, e.value.reason) == ("model_disabled", "no_credentials")


def test_validate_enabled_for_admin_passes(store) -> None:
    store.keys.add("admin")
    store.app_settings["privacy_mode"] = "allow_cloud"
    assert dm.validate_default_model("claude", admin_user_id="admin") == "claude"


def test_validate_strips_whitespace(store) -> None:
    assert dm.validate_default_model("  llama ", admin_user_id="admin") == "llama"


def test_set_writes_setting_and_one_audit_row(store) -> None:
    store.app_settings["default_model"] = "claude"
    assert dm.set_household_default_model("llama", actor_user_id="admin") == "llama"
    assert store.app_settings["default_model"] == "llama"
    assert len(store.audit) == 1
    row = store.audit[0]
    assert row.action_name == "household_default_model.changed"
    assert row.user_id == "admin"
    assert row.connector == "admin" and row.mode == "system"
    assert json.loads(row.input_summary) == {"model_id": "llama", "previous": "claude"}


def test_set_refused_writes_nothing(store) -> None:
    with pytest.raises(dm.DefaultModelError):
        dm.set_household_default_model("claude", actor_user_id="admin")
    assert "default_model" not in store.app_settings
    assert store.audit == []


def test_set_audit_failure_does_not_fail_the_write(store, monkeypatch) -> None:
    def boom(entry, reverse_token=None):
        raise RuntimeError("audit down")

    monkeypatch.setattr("actions.audit.write_audit", boom)
    assert dm.set_household_default_model("llama", actor_user_id="admin") == "llama"
    assert store.app_settings["default_model"] == "llama"


# ── one rule for every reader ────────────────────────────────────────


def test_admin_ollama_and_legacy_settings_use_the_same_rule(store, monkeypatch) -> None:
    import main
    from fastapi.testclient import TestClient

    from services import admin_ollama

    monkeypatch.setattr(dm, "household_default_model", lambda *a, **k: "patched-default")
    monkeypatch.setattr("ollama_client.list_local_models", lambda: [])
    monkeypatch.setattr("ollama_client.fetch_catalog", lambda: [])
    assert admin_ollama.build_ollama_discovery()["default_model"] == "patched-default"

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-default-model-legacy-settings-secret")
    from auth import mint_access_token

    hdr = {"Authorization": f"Bearer {mint_access_token('admin', 'admin')}"}
    monkeypatch.setattr(config, "get_effective_ingest_paths_host", lambda: [])
    monkeypatch.setattr(config, "get_pending_ingest_paths", lambda store: [])
    with TestClient(main.app) as c:
        r = c.get("/settings", headers=hdr)
    assert r.status_code == 200, r.text
    assert r.json()["default_model"] == "patched-default"


# ── Remove clears a default that names the model ─────────────────────


def _delete(monkeypatch, tag: str):
    from services import admin_ollama

    monkeypatch.setattr("services.standard_model.is_standard_tag", lambda tag: False)
    monkeypatch.setattr("ollama_client.delete_model", lambda name: None)
    monkeypatch.setattr("routes.admin._sync_librechat_config", lambda: None)
    return admin_ollama.delete_model(tag, actor_user_id="admin")


def test_delete_clears_household_default_when_it_names_the_model(store, monkeypatch) -> None:
    store.app_settings["default_model"] = "llama"  # alias whose model is llama3.2:3b
    _delete(monkeypatch, "llama3.2:3b")
    assert store.app_settings["default_model"] == ""
    assert dm.household_default_model(fallback=False) is None
    assert len(store.audit) == 1
    assert json.loads(store.audit[0].input_summary) == {
        "model_id": None,
        "previous": "llama",
        "reason": "model_removed",
    }


def test_delete_clears_a_default_stored_as_the_tag(store, monkeypatch) -> None:
    store.app_settings["default_model"] = "qwen3:4b"
    _delete(monkeypatch, "qwen3:4b")
    assert store.app_settings["default_model"] == ""


def test_delete_latest_matches_an_untagged_yaml_model(store, monkeypatch) -> None:
    # models.yaml `model: mistral` and Ollama's `mistral:latest` are one model.
    store.models["mistral"] = {
        "adapter": "openai",
        "base_url": "http://ollama:11434/v1",
        "model": "mistral",
    }
    store.app_settings["default_model"] = "mistral"
    _delete(monkeypatch, "mistral:latest")
    assert store.app_settings["default_model"] == ""


def test_delete_other_model_keeps_default(store, monkeypatch) -> None:
    store.app_settings["default_model"] = "llama"
    _delete(monkeypatch, "qwen3:4b")
    assert store.app_settings["default_model"] == "llama"
    assert store.audit == []


def test_failed_delete_keeps_default(store, monkeypatch) -> None:
    from fastapi import HTTPException

    from services import admin_ollama

    def boom(name):
        raise RuntimeError("ollama down")

    store.app_settings["default_model"] = "llama"
    monkeypatch.setattr("services.standard_model.is_standard_tag", lambda tag: False)
    monkeypatch.setattr("ollama_client.delete_model", boom)
    with pytest.raises(HTTPException):
        admin_ollama.delete_model("llama3.2:3b", actor_user_id="admin")
    assert store.app_settings["default_model"] == "llama"


def test_delete_succeeds_when_clearing_the_default_fails(store, monkeypatch, caplog) -> None:
    # verify-plan LUM-1061: the model is already gone, so a failed clear logs and
    # the delete still reports success (no 502 for a delete that happened).
    def boom(**kwargs):
        raise RuntimeError("settings store down")

    store.app_settings["default_model"] = "llama"
    monkeypatch.setattr(dm, "clear_household_default", boom)
    with caplog.at_level("WARNING"):
        out = _delete(monkeypatch, "llama3.2:3b")
    assert out == {"status": "deleted", "name": "llama3.2:3b"}
    assert "could not clear the household default — RuntimeError" in caplog.text
