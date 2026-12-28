# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Tests for legacy global LLM API key gating in admin settings.

Plan ``llm_provider_keys_per_user_migration`` Pass 3.11 pins the
following contract on ``PUT /api/v1/admin/settings`` and on the
``api_key_status`` field returned by ``GET /api/v1/admin/settings``:

* Under ``AUTH_ENABLED=true``:
  - ``api_key_status`` is **omitted entirely** from the GET response (per
    user instruction, NOT repurposed into a household aggregate).
  - PUT with a non-empty ``api_keys`` body returns ``422`` with
    ``detail.code == "legacy_global_api_keys_disabled"`` and a message
    pointing at the per-user routes. No ``app_settings`` write happens.
  - PUT with ``api_keys: {}`` (empty dict) is a no-op (no 422), so
    clients that always include the field can save other settings.
* Under ``AUTH_ENABLED=false``:
  - ``api_key_status`` is present in the GET response and follows the key
    walk chat uses (LUM-928), not ``app_settings``.
  - PUTs with ``api_keys: {...}`` write the encrypted system tier and delete
    any plaintext ``app_settings`` copy (LUM-928); a name in ``models.yaml``
    with no ``llm_*`` connector answers 422 ``api_key_env_unmapped`` before
    anything is written.

The dashboard relies on the **absence** of ``api_key_status`` (rather
than a new flag) to decide whether to render the legacy form, so the
GET-side assertion is the contract that protects the UI.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager

import jwt
import pytest
from fastapi.testclient import TestClient
from tests._app_settings_fake import AppSettingsTiersStore

_TEST_FERNET_KEY = "OlGLYckGIbBSt54y8XVmgb441LgKJWvvYoHnpQ_cv9A="


# LUM-928: the legacy PUT writes the system tier, so the store serves the tier
# SQL as well as ``app_settings`` and the users table.
_SettingsFakeStore = AppSettingsTiersStore

_VENDOR_ENVS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "XAI_API_KEY",
    "PERPLEXITY_API_KEY",
    "GEMINI_API_KEY",
    "MISTRAL_API_KEY",
    "CUSTOM_API_KEY",
)


@pytest.fixture
def store(monkeypatch, caplog):
    import config as _config
    from services import _credential_internals as ci
    from services import connector_credentials as ccs

    caplog.set_level("DEBUG")  # so the no-secret checks see every log line
    # P1/G-cases must not pass on an env key.
    for var in _VENDOR_ENVS:
        monkeypatch.delenv(var, raising=False)
    s = _SettingsFakeStore()
    _config._instances["metadata_store"] = s
    ccs.reset_for_tests()
    ci.reset_for_tests()
    yield s
    _config._instances.pop("metadata_store", None)
    ccs.reset_for_tests()
    ci.reset_for_tests()


@pytest.fixture
def auth_on_env(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-admin-settings-legacy-disabled-access")
    monkeypatch.setenv(
        "LUMOGIS_JWT_REFRESH_SECRET",
        "test-admin-settings-legacy-disabled-refresh",
    )
    monkeypatch.setenv("ACCESS_TOKEN_TTL_SECONDS", "900")
    monkeypatch.setenv("REFRESH_TOKEN_TTL_SECONDS", "3600")
    monkeypatch.setenv("LUMOGIS_REFRESH_COOKIE_SECURE", "false")
    monkeypatch.delenv("LUMOGIS_PUBLIC_ORIGIN", raising=False)
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("LUMOGIS_CREDENTIAL_KEY", _TEST_FERNET_KEY)
    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEYS", raising=False)
    yield
    from routes.auth import _reset_rate_limit_for_tests

    _reset_rate_limit_for_tests()


@pytest.fixture
def auth_off_env(monkeypatch):
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    monkeypatch.setenv("LUMOGIS_CREDENTIAL_KEY", _TEST_FERNET_KEY)
    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEYS", raising=False)
    yield


def _mint_admin_jwt(user_id: str) -> str:
    return jwt.encode(
        {
            "sub": user_id,
            "typ": "access",
            "role": "admin",
            "iat": int(time.time()),
            "exp": int(time.time()) + 600,
        },
        os.environ["AUTH_SECRET"],
        algorithm="HS256",
    )


@contextmanager
def _client():
    import main

    with TestClient(main.app) as client:
        yield client


def _seed_admin(store) -> str:
    import services.users as users_svc

    if users_svc.get_user_by_email("admin@home.lan") is None:
        users_svc.create_user("admin@home.lan", "verylongpassword12", "admin")
    user = users_svc.get_user_by_email("admin@home.lan")
    assert user is not None
    return user.id


# ---------------------------------------------------------------------------
# Auth-on: GET omits api_key_status; PUT api_keys={...} → 422; no write happens
# ---------------------------------------------------------------------------


def test_get_settings_under_auth_on_omits_api_key_status(store, auth_on_env):
    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.get("/settings", headers=hdr)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "api_key_status" not in body, (
        "api_key_status MUST be omitted under AUTH_ENABLED=true so the "
        "dashboard knows to render the per-user 'My LLM keys' panel "
        "instead of the legacy global form (per Pass 3.11 contract)."
    )
    assert "models" in body  # other fields unchanged
    assert "default_model" in body
    assert "filesystem_root" not in body
    assert "ingest_paths" in body


def test_put_settings_with_api_keys_under_auth_on_returns_422(store, auth_on_env):
    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=hdr,
            json={"api_keys": {"ANTHROPIC_API_KEY": "sk-test-secret"}},
        )
    assert resp.status_code == 422, resp.text
    body = resp.json()
    detail = body.get("detail")
    assert isinstance(detail, dict), f"expected dict detail, got {detail!r}"
    assert detail.get("code") == "legacy_global_api_keys_disabled"
    assert "AUTH_ENABLED=true" in detail.get("message", "")
    assert "/api/v1/me/connector-credentials/" in detail.get("message", "")
    # No app_settings write should have happened — assert the key is not
    # in the in-memory store. (FakeUsersStore.app_settings starts empty.)
    assert "ANTHROPIC_API_KEY" not in store.app_settings


def test_put_settings_with_empty_api_keys_under_auth_on_is_no_op(store, auth_on_env):
    """Empty ``api_keys: {}`` must NOT trigger 422 — clients send other fields."""
    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=hdr,
            json={"api_keys": {}, "default_model": "llama"},
        )
    # Either 200 (with default_model accepted) or 400 (model unknown to YAML)
    # — what we assert is "NOT a 422 with legacy_global_api_keys_disabled".
    assert resp.status_code != 422 or (
        resp.json().get("detail", {}).get("code") != "legacy_global_api_keys_disabled"
    ), resp.text


def test_put_settings_omitted_api_keys_under_auth_on_is_no_op(store, auth_on_env):
    """``api_keys`` field omitted entirely must not trigger 422."""
    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=hdr,
            json={"reranker_enabled": False},
        )
    assert resp.status_code != 422 or (
        resp.json().get("detail", {}).get("code") != "legacy_global_api_keys_disabled"
    ), resp.text


# ---------------------------------------------------------------------------
# Auth-off: legacy behaviour preserved
# ---------------------------------------------------------------------------


def test_get_settings_under_auth_off_includes_api_key_status(store, auth_off_env):
    with _client() as client:
        resp = client.get("/settings")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "api_key_status" in body, (
        "api_key_status MUST remain present under AUTH_ENABLED=false so "
        "the legacy single-user dashboard form keeps working."
    )
    assert isinstance(body["api_key_status"], dict)


_MODELS = {
    "claude": {"adapter": "anthropic", "api_key_env": "ANTHROPIC_API_KEY"},
    "chatgpt": {"adapter": "openai", "api_key_env": "OPENAI_API_KEY"},
    "grok": {"adapter": "openai", "api_key_env": "XAI_API_KEY"},
    "custom": {
        "adapter": "openai",
        "base_url": "https://c.example/v1",
        "api_key_env": "CUSTOM_API_KEY",
    },
    "llama": {"adapter": "openai", "base_url": "http://ollama:11434/v1"},
}


@pytest.fixture
def models(monkeypatch):
    import config as _config

    monkeypatch.setattr(_config, "get_all_models_config", lambda: dict(_MODELS))
    monkeypatch.setattr(_config, "_models_config", dict(_MODELS))


def _system(connector="llm_anthropic"):
    from services import credential_tiers as ct

    return ct.system_get_payload(connector)


def _no_secret_logged(caplog, *secrets):
    for secret in secrets:
        assert secret not in caplog.text, secret


def test_put_settings_with_api_keys_under_auth_off_writes_the_system_tier(
    store, auth_off_env, caplog
):
    """P1, P2, P9 — LUM-928: the key lands encrypted; no plaintext copy survives."""
    with _client() as client:
        # Seeded after start-up, so the boot move does not take it first.
        store.app_settings["ANTHROPIC_API_KEY"] = "sk-stale-copy"
        resp = client.put("/settings", json={"api_keys": {"ANTHROPIC_API_KEY": "sk-legacy-test"}})
        system = _system()
    assert resp.status_code == 200, resp.text
    assert system == {"api_key": "sk-legacy-test"}
    assert "ANTHROPIC_API_KEY" not in store.app_settings
    assert resp.json()["api_key_status"]["ANTHROPIC_API_KEY"] == "set"
    audit = [a for a in store.audit_log_rows if '"tier": "system"' in a["input_summary"]][-1]
    assert '"actor": "admin:default"' in audit["input_summary"]
    _no_secret_logged(caplog, "sk-legacy-test", "sk-stale-copy")


def test_put_settings_blank_key_deletes_the_system_key(store, auth_off_env, caplog):
    """P3."""
    with _client() as client:
        client.put("/settings", json={"api_keys": {"ANTHROPIC_API_KEY": "sk-legacy-test"}})
        resp = client.put("/settings", json={"api_keys": {"ANTHROPIC_API_KEY": ""}})
        system = _system()
    assert resp.status_code == 200, resp.text
    assert system is None
    assert resp.json()["api_key_status"]["ANTHROPIC_API_KEY"] == "not_set"
    _no_secret_logged(caplog, "sk-legacy-test")


def test_put_settings_unmapped_key_is_refused_and_nothing_applies(
    store, auth_off_env, models, caplog
):
    """P4 — a vendor with no encrypted home: 422, and the rest of the body is not applied."""
    with _client() as client:
        resp = client.put(
            "/settings",
            json={"api_keys": {"CUSTOM_API_KEY": "sk-custom"}, "default_model": "claude"},
        )
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "api_key_env_unmapped"
    assert detail["api_key_env"] == "CUSTOM_API_KEY"
    assert "default_model" not in store.app_settings
    assert "CUSTOM_API_KEY" not in store.app_settings
    assert store.system == {}
    _no_secret_logged(caplog, "sk-custom")


def test_put_settings_ignores_a_name_not_in_models_yaml(store, auth_off_env, models):
    """P5 — unchanged behaviour."""
    with _client() as client:
        resp = client.put("/settings", json={"api_keys": {"NOT_A_MODEL_KEY": "x"}})
    assert resp.status_code == 200, resp.text
    assert store.system == {} and "NOT_A_MODEL_KEY" not in store.app_settings


def test_put_settings_without_a_credential_key_is_503_and_nothing_applies(
    store, auth_off_env, monkeypatch, caplog
):
    """P7."""
    from services import _credential_internals as ci

    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEY", raising=False)
    ci.reset_for_tests()
    with _client() as client:
        resp = client.put(
            "/settings",
            json={"api_keys": {"ANTHROPIC_API_KEY": "sk-legacy-test"}, "default_model": "claude"},
        )
    assert resp.status_code == 503, resp.text
    assert resp.json()["detail"] == {"code": "credential_unavailable"}
    assert store.system == {}
    assert "default_model" not in store.app_settings
    _no_secret_logged(caplog, "sk-legacy-test")


def test_put_settings_drops_a_cached_adapter(store, auth_off_env):
    """P8."""
    import config as _config

    with _client() as client:
        _config._instances["llm:_global:claude"] = object()
        resp = client.put("/settings", json={"api_keys": {"ANTHROPIC_API_KEY": "sk-legacy-test"}})
    assert resp.status_code == 200, resp.text
    assert "llm:_global:claude" not in _config._instances


def test_put_settings_second_key_failure_leaves_the_first_saved(store, auth_off_env, monkeypatch):
    """P10 — keys are written one at a time; there is no transaction across them."""
    from services import credential_tiers as ct

    real_put = ct.system_put_payload

    def put(connector, payload, *, actor):
        if connector == "llm_openai":
            raise RuntimeError("boom")
        return real_put(connector, payload, actor=actor)

    monkeypatch.setattr(ct, "system_put_payload", put)
    import main

    with TestClient(main.app, raise_server_exceptions=False) as client:
        resp = client.put(
            "/settings",
            json={"api_keys": {"ANTHROPIC_API_KEY": "sk-a-test", "OPENAI_API_KEY": "sk-o-test"}},
        )
        system = _system()
    assert resp.status_code == 500
    assert system == {"api_key": "sk-a-test"}
    assert "ANTHROPIC_API_KEY" not in store.app_settings
    assert "OPENAI_API_KEY" not in store.app_settings


def _status(client) -> dict:
    resp = client.get("/settings")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_api_key_status_follows_the_key_walk(store, auth_off_env, models, monkeypatch):
    """G1–G4 — system, env and household keys count; a plaintext row does not."""
    from services import credential_tiers as ct

    with _client() as client:
        store.app_settings["ANTHROPIC_API_KEY"] = "sk-plain"  # G4 (after start-up)
        assert _status(client)["api_key_status"]["ANTHROPIC_API_KEY"] == "not_set"
        ct.system_put_payload("llm_anthropic", {"api_key": "sk-s"}, actor="admin:root")
        assert _status(client)["api_key_status"]["ANTHROPIC_API_KEY"] == "set"  # G1
        monkeypatch.setenv("OPENAI_API_KEY", "sk-env")
        assert _status(client)["api_key_status"]["OPENAI_API_KEY"] == "set"  # G2
        ct.household_put_payload("llm_xai", {"api_key": "sk-h"}, actor="admin:root")
        status = _status(client)["api_key_status"]
    assert status["XAI_API_KEY"] == "set"  # G3


def test_setup_needed_sees_a_system_key(store, auth_off_env):
    """G5 — ``status_page`` derives ``setup_needed`` from this same field."""
    from auth import UserContext
    from routes.admin import _get_settings_response

    from services import credential_tiers as ct

    with _client():
        before = _get_settings_response(UserContext())["api_key_status"]
        assert not any(v == "set" for v in before.values())
        ct.system_put_payload("llm_anthropic", {"api_key": "sk-s"}, actor="admin:root")
        after = _get_settings_response(UserContext())["api_key_status"]
    assert after["ANTHROPIC_API_KEY"] == "set"


def test_a_web_saved_key_counts_for_the_dashboard(store, auth_off_env, monkeypatch):
    """G6 — with sign-in off the dashboard looks through "default", chat's user."""
    import services.privacy_mode as privacy_mode

    from services import connector_credentials as ccs

    # Cloud models allowed: the key is under test, not privacy mode.
    monkeypatch.setattr(privacy_mode, "blocks_remote_models", lambda user_id: False)

    with _client() as client:
        ccs.put_payload("default", "llm_anthropic", {"api_key": "sk-web"}, actor="self")
        body = _status(client)
        assert body["api_key_status"]["ANTHROPIC_API_KEY"] == "set"
        assert {m["name"]: m["enabled"] for m in body["models"]}["claude"] is True
        ccs.set_enabled("default", "llm_anthropic", enabled=False, actor="self")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
        body = _status(client)
    assert body["api_key_status"]["ANTHROPIC_API_KEY"] == "not_set"
    assert {m["name"]: m["enabled"] for m in body["models"]}["claude"] is False


def test_household_default_and_librechat_count_the_web_saved_key(
    store, auth_off_env, models, monkeypatch, tmp_path
):
    """L1 — the household default and the LibreChat list see what chat can use."""
    import librechat_config
    import ollama_client
    import yaml

    from services import connector_credentials as ccs
    from services import default_model

    monkeypatch.setattr(ollama_client, "list_local_models", lambda: [])
    monkeypatch.setattr(ollama_client, "get_curated_catalog", lambda: [])
    out = tmp_path / "librechat.yaml"
    monkeypatch.setattr(librechat_config, "_LIBRECHAT_CONFIG_PATH", out)
    import services.privacy_mode as privacy_mode

    monkeypatch.setattr(privacy_mode, "blocks_remote_models", lambda user_id: False)

    def listed() -> set[str]:
        assert librechat_config.generate_librechat_yaml() is True
        specs = yaml.safe_load(out.read_text())["modelSpecs"]["list"]
        return {spec["name"] for spec in specs}

    assert default_model._safe_is_enabled("claude") is False
    assert "claude" not in listed()
    ccs.put_payload("default", "llm_anthropic", {"api_key": "sk-web"}, actor="self")
    assert default_model._safe_is_enabled("claude") is True
    assert "claude" in listed()


def test_put_settings_keys_wait_for_the_rest_of_the_body(store, auth_off_env, models):
    """P11 — a request refused for another field (400) saves no key and deletes none."""
    from services import credential_tiers as ct

    with _client() as client:
        ct.system_put_payload("llm_anthropic", {"api_key": "sk-keep-me"}, actor="admin:root")
        resp = client.put(
            "/settings",
            json={
                "api_keys": {"ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": "sk-new-test"},
                "default_model": "no-such-model",
            },
        )
        anthropic, openai = _system(), _system("llm_openai")
    assert resp.status_code == 400, resp.text
    assert anthropic == {"api_key": "sk-keep-me"}
    assert openai is None


def test_put_settings_503_deletes_nothing_either(store, auth_off_env, models, monkeypatch):
    """P12 — a blank key next to a non-blank one: the credential-key check runs first."""
    from services import _credential_internals as ci
    from services import credential_tiers as ct

    with _client() as client:
        ct.system_put_payload("llm_anthropic", {"api_key": "sk-keep-me"}, actor="admin:root")
        monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEY", raising=False)
        ci.reset_for_tests()
        resp = client.put(
            "/settings",
            json={"api_keys": {"ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": "sk-new-test"}},
        )
        record = ct.system_get_record("llm_anthropic")
    assert resp.status_code == 503, resp.text
    assert record is not None


def test_put_settings_ignores_keys_when_no_model_needs_one(store, auth_off_env, monkeypatch):
    """Review nit 4 — with no cloud model configured every key name is ignored."""
    import config as _config

    local_only = {"llama": {"adapter": "openai", "base_url": "http://ollama:11434/v1"}}
    monkeypatch.setattr(_config, "get_all_models_config", lambda: dict(local_only))
    monkeypatch.setattr(_config, "_models_config", dict(local_only))
    with _client() as client:
        resp = client.put("/settings", json={"api_keys": {"OPENAI_API_KEY": "sk-o-test"}})
        system = _system("llm_openai")
    assert resp.status_code == 200, resp.text
    assert system is None
