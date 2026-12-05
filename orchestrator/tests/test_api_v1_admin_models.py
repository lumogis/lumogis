# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``PUT /api/v1/admin/models/default`` — the household default model (LUM-1061)."""

from __future__ import annotations

import json

import pytest
from csrf import require_same_origin
from fastapi.testclient import TestClient
from tests.test_default_model import store  # noqa: F401 - fixture

URL = "/api/v1/admin/models/default"


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


def _hdr(monkeypatch: pytest.MonkeyPatch, user: str = "admin-1", role: str = "admin") -> dict:
    monkeypatch.setenv("AUTH_SECRET", "test-admin-models-default-secret-do-not-use")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token(user, role)}"}


def test_admin_sets_default(client, monkeypatch, store) -> None:  # noqa: F811
    r = client.put(URL, json={"model_id": "llama"}, headers=_hdr(monkeypatch))
    assert r.status_code == 200, r.text
    assert r.json() == {"default_model_id": "llama"}
    assert store.app_settings["default_model"] == "llama"
    assert [a.user_id for a in store.audit] == ["admin-1"]


def test_auth_off_writes_as_default_user(client, monkeypatch, store) -> None:  # noqa: F811
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr("auth.auth_enabled", lambda: False)
    r = client.put(URL, json={"model_id": "llama"})
    assert r.status_code == 200, r.text
    assert [a.user_id for a in store.audit] == ["default"]


def test_member_gets_403(client, monkeypatch, store) -> None:  # noqa: F811
    r = client.put(URL, json={"model_id": "llama"}, headers=_hdr(monkeypatch, "bob", "user"))
    assert r.status_code == 403
    assert "default_model" not in store.app_settings


def test_no_session_401(client, monkeypatch) -> None:
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-admin-models-401-secret-do-not-use")
    assert client.put(URL, json={"model_id": "llama"}).status_code == 401


def test_cross_origin_403(client) -> None:
    """Bearer calls skip the Origin check by design (csrf.py), so the dependency is
    checked on the module's own router, as the knowledge-graph write tests do."""
    from routes import admin_models

    route = next(r for r in admin_models.router.routes if r.path == URL)
    assert require_same_origin in {d.call for d in route.dependant.dependencies}


def test_unknown_model_422_code(client, monkeypatch, store) -> None:  # noqa: F811
    r = client.put(URL, json={"model_id": "nope"}, headers=_hdr(monkeypatch))
    assert r.status_code == 422
    assert r.json()["detail"] == {"code": "unknown_model"}


def test_disabled_model_422_code_and_reason(client, monkeypatch, store) -> None:  # noqa: F811
    r = client.put(URL, json={"model_id": "claude"}, headers=_hdr(monkeypatch))
    assert r.status_code == 422
    assert r.json()["detail"] == {"code": "model_disabled", "reason": "no_credentials"}
    assert store.audit == []


@pytest.mark.parametrize(
    "body",
    [{"model_id": "llama", "extra": 1}, {"model_id": ""}, {"model_id": "x" * 201}, {}],
)
def test_invalid_body_422(client, monkeypatch, store, body) -> None:  # noqa: F811
    r = client.put(URL, json=body, headers=_hdr(monkeypatch))
    assert r.status_code == 422
    assert "default_model" not in store.app_settings


def test_admin_sets_default_and_models_reflects_it(client, monkeypatch, store) -> None:  # noqa: F811
    assert client.put(URL, json={"model_id": "llama"}, headers=_hdr(monkeypatch)).status_code == 200
    r = client.get("/api/v1/models", headers=_hdr(monkeypatch, "bob", "user"))
    assert r.status_code == 200
    assert r.json()["default_model_id"] == "llama"
    assert json.loads(store.audit[0].input_summary)["model_id"] == "llama"
