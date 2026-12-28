# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Connected AI apps switched off, the product default (LUM-1192).

``tests/conftest.py`` turns ``LUMOGIS_MCP_ENABLED`` on for the rest of the suite,
so every test here sets or removes the variable itself.
"""

from __future__ import annotations

import pytest
from tests.test_capture_tokens import _bearer
from tests.test_capture_tokens import _phone_key
from tests.test_mcp_server import _mcp_initialize_payload
from tests.test_mcp_server import _mcp_post
from tests.test_mcp_tokens_routes import _mint_jwt
from tests.test_mcp_tokens_routes import _seed

import config
from tests import test_capture_tokens as capture_tokens

# The same fixtures as the phone-key tests: real app, fake token and note store.
auth_on = capture_tokens.auth_on
client = capture_tokens.client
store = capture_tokens.store

FLAG = "LUMOGIS_MCP_ENABLED"
MINT = "/api/v1/me/mcp-tokens"


@pytest.fixture(autouse=True)
def _off(monkeypatch):
    """The product default: the variable is not set at all."""
    monkeypatch.delenv(FLAG, raising=False)


def _on(monkeypatch) -> None:
    monkeypatch.setenv(FLAG, "true")


def _signed_in(user_id: str, role: str = "user") -> dict[str, str]:
    return _bearer(_mint_jwt(user_id, role))


def _app_key(client, monkeypatch, user_id: str, scopes: list[str]) -> tuple[str, str]:
    """A key made while the setting was on; returns (plaintext, id) with the setting off."""
    _on(monkeypatch)
    resp = client.post(
        MINT, json={"label": "Desktop", "scopes": scopes}, headers=_signed_in(user_id)
    )
    assert resp.status_code == 201, resp.text
    monkeypatch.delenv(FLAG)
    return resp.json()["plaintext"], resp.json()["token"]["id"]


# --- the setting ---------------------------------------------------------------


def test_unset_is_off():
    assert config.is_mcp_enabled() is False


@pytest.mark.parametrize("value", ["", "false", "0", "maybe"])
def test_anything_else_is_off(monkeypatch, value):
    monkeypatch.setenv(FLAG, value)
    assert config.is_mcp_enabled() is False


@pytest.mark.parametrize("value", ["true", " TRUE ", "1", "yes", "on"])
def test_values_that_turn_it_on(monkeypatch, value):
    monkeypatch.setenv(FLAG, value)
    assert config.is_mcp_enabled() is True


# --- /mcp ----------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/mcp/", "/mcp", "/mcp/x"])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_every_mcp_request_is_404(auth_on, store, client, monkeypatch, method, path):
    from services import mcp_tokens

    alice = _seed(store, email="alice@home.lan", role="user")
    key, _ = _app_key(client, monkeypatch, alice, ["mcp:read", "mcp:write"])

    def _never(*_a, **_kw):
        raise AssertionError("the token store was asked while switched off")

    monkeypatch.setattr(mcp_tokens, "verify", _never)
    for headers in (
        {},
        _bearer(key),
        _signed_in(alice),
        {"Origin": "https://evil.example"},
    ):
        resp = client.request(method, path, headers=headers, follow_redirects=False)
        assert resp.status_code == 404, (method, path, headers)
        assert resp.json() == {"error": "Connected AI apps are switched off on this Lumogis."}


def test_core_starts_without_the_session_manager(client):
    assert client.app.state.mcp_run_cm is None


def test_the_session_manager_starts_when_on(monkeypatch):
    import main
    from fastapi.testclient import TestClient

    _on(monkeypatch)
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    with TestClient(main.app) as c:
        assert c.app.state.mcp_run_cm is not None
        assert _mcp_post(c, _mcp_initialize_payload()).status_code == 200


# --- keys ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"scopes": None},
        {"scopes": ["mcp:read"]},
        {"scopes": ["mcp:read", "mcp:write"]},
    ],
)
def test_no_key_for_an_ai_app(auth_on, store, client, body):
    alice = _seed(store, email="alice@home.lan", role="user")
    before = len(store.audit)
    resp = client.post(MINT, json={"label": "Desktop", **body}, headers=_signed_in(alice))
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == {
        "code": "connected_ai_apps_off",
        "message": "Connected AI apps are switched off on this Lumogis.",
    }
    assert store.tokens == {}
    assert len(store.audit) == before


def test_a_phone_key_is_still_made_and_saves_a_note(auth_on, store, client):
    alice = _seed(store, email="alice@home.lan", role="user")
    key, _ = _phone_key(client, alice)
    made = client.post("/api/v1/captures", json={"text": "from my phone"}, headers=_bearer(key))
    assert made.status_code == 201, made.text


def test_an_earlier_key_can_still_be_listed_and_removed(auth_on, store, client, monkeypatch):
    alice = _seed(store, email="alice@home.lan", role="user")
    admin = _seed(store, email="admin@home.lan", role="admin")
    _, mine = _app_key(client, monkeypatch, alice, ["mcp:read"])
    _, other = _app_key(client, monkeypatch, alice, ["mcp:read"])

    listed = client.get(MINT, headers=_signed_in(alice))
    assert {t["id"] for t in listed.json()} == {mine, other}
    assert client.delete(f"{MINT}/{mine}", headers=_signed_in(alice)).status_code == 200

    admin_path = f"/api/v1/admin/users/{alice}/mcp-tokens"
    by_admin = _signed_in(admin, "admin")
    assert other in {t["id"] for t in client.get(admin_path, headers=by_admin).json()}
    assert client.delete(f"{admin_path}/{other}", headers=by_admin).status_code == 200
    assert client.get(MINT, headers=_signed_in(alice)).json() == []


def test_an_ai_app_key_opens_no_ordinary_route(auth_on, store, client, monkeypatch):
    alice = _seed(store, email="alice@home.lan", role="user")
    key, _ = _app_key(client, monkeypatch, alice, ["mcp:read", "mcp:write"])
    assert client.get("/api/v1/captures", headers=_bearer(key)).status_code == 401


# --- what Lumogis says about itself ----------------------------------------------


def test_the_capability_manifest_offers_no_tools(client):
    manifest = client.get("/capabilities").json()
    assert manifest["tools"] == []
    assert "MCP" not in manifest["description"]


def test_status_page_and_diagnostics_say_off(client, monkeypatch):
    from services.admin_diagnostics import _mcp_flags

    assert client.get("/").json()["mcp_enabled"] is False
    assert _mcp_flags()[0] is False
    _on(monkeypatch)
    assert client.get("/").json()["mcp_enabled"] is True
    assert _mcp_flags()[0] is True


def test_the_tool_list_has_no_mcp_entries(monkeypatch):
    from services.unified_tools import build_tool_catalog

    def _mcp_entries():
        catalog = build_tool_catalog(list_actions_fn=list)
        return [e for e in catalog.entries if e.source == "mcp"]

    assert _mcp_entries() == []
    _on(monkeypatch)
    assert _mcp_entries()


def test_the_shell_flag_follows_the_setting(client, monkeypatch):
    def _flag() -> bool:
        return client.get("/api/v1/me/shell").json()["connected_apps_on"]

    assert _flag() is False
    _on(monkeypatch)
    assert _flag() is True
