# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Phone keys (LUM-978): ``lmcp_`` tokens with the ``capture:write`` scope.

Such a key saves notes and adds their photos for its owner, and does nothing
else: every other REST route and ``/mcp`` refuse it.
"""

from __future__ import annotations

import re
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
from fastapi.testclient import TestClient
from tests.captures_memory_store import CapturesMemoryMetadataStore
from tests.test_mcp_tokens_routes import _mint_jwt
from tests.test_mcp_tokens_routes import _RoutesFakeStore
from tests.test_mcp_tokens_routes import _seed

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00"
    b"\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _Store(_RoutesFakeStore):
    """Users, tokens and audit rows here; every capture statement in ``notes_store``."""

    def __init__(self) -> None:
        super().__init__()
        self.notes_store = CapturesMemoryMetadataStore()

    @staticmethod
    def _is_capture_sql(query: str) -> bool:
        return re.search(r"\b(captures|capture_\w+|notes)\b", query) is not None

    def execute(self, query, params=None):
        if self._is_capture_sql(query):
            return self.notes_store.execute(query, params)
        return super().execute(query, params)

    def fetch_one(self, query, params=None):
        if self._is_capture_sql(query):
            return self.notes_store.fetch_one(query, params)
        return super().fetch_one(query, params)

    def fetch_all(self, query, params=None):
        if self._is_capture_sql(query):
            return self.notes_store.fetch_all(query, params)
        return super().fetch_all(query, params)


@pytest.fixture
def store(monkeypatch, tmp_path):
    import auth
    import services.media_storage as mst

    import config
    from services import mcp_tokens

    s = _Store()
    config._instances["metadata_store"] = s
    mcp_tokens._LAST_STAMP_CACHE.clear()
    auth._capture_token_limiter.clear()
    monkeypatch.setattr(mst, "_CAPTURE_MEDIA_ROOT", tmp_path.resolve())
    yield s
    config._instances.pop("metadata_store", None)
    mcp_tokens._LAST_STAMP_CACHE.clear()
    auth._capture_token_limiter.clear()


@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-capture-token-access-secret-0123456789")
    monkeypatch.setenv("LUMOGIS_JWT_REFRESH_SECRET", "test-capture-token-refresh-secret-01234")
    monkeypatch.setenv("LUMOGIS_REQUIRE_TV_CLAIM", "false")
    monkeypatch.delenv("LUMOGIS_PUBLIC_ORIGIN", raising=False)
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)


@pytest.fixture
def client(store):
    import main

    with TestClient(main.app) as c:
        yield c


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _phone_key(client: TestClient, user_id: str) -> tuple[str, dict]:
    resp = client.post(
        "/api/v1/me/mcp-tokens",
        json={"label": "My iPhone", "scopes": ["capture:write"]},
        headers=_bearer(_mint_jwt(user_id, "user")),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["plaintext"], resp.json()["token"]


# --- minting -----------------------------------------------------------------


def test_a_phone_key_expires_after_a_year(auth_on, store, client):
    alice = _seed(store, email="alice@home.lan", role="user")
    _, token = _phone_key(client, alice)
    assert token["scopes"] == ["capture:write"]
    left = datetime.fromisoformat(token["expires_at"]) - datetime.now(timezone.utc)
    assert timedelta(days=364) < left <= timedelta(days=365)


def test_an_ai_app_key_still_has_no_expiry(auth_on, store, client):
    alice = _seed(store, email="alice@home.lan", role="user")
    resp = client.post(
        "/api/v1/me/mcp-tokens",
        json={"label": "Desktop"},
        headers=_bearer(_mint_jwt(alice, "user")),
    )
    assert resp.json()["token"]["expires_at"] is None


def test_capture_write_cannot_be_combined(auth_on, store, client):
    alice = _seed(store, email="alice@home.lan", role="user")
    resp = client.post(
        "/api/v1/me/mcp-tokens",
        json={"label": "both", "scopes": ["mcp:read", "capture:write"]},
        headers=_bearer(_mint_jwt(alice, "user")),
    )
    assert resp.status_code == 422
    assert store.tokens == {}


# --- what it can do ------------------------------------------------------------


def test_saves_a_note_with_a_photo_for_its_owner(auth_on, store, client):
    alice = _seed(store, email="alice@home.lan", role="user")
    key, token = _phone_key(client, alice)

    made = client.post("/api/v1/captures", json={"text": "from my phone"}, headers=_bearer(key))
    assert made.status_code == 201, made.text
    note_id = made.json()["capture_id"]
    assert store.notes_store.captures[note_id]["user_id"] == alice

    photo = client.post(
        f"/api/v1/captures/{note_id}/attachments",
        files={"file": ("photo.png", PNG, "image/png")},
        headers=_bearer(key),
    )
    assert photo.status_code == 201, photo.text
    (row,) = store.notes_store.attachments.values()
    assert (str(row["capture_id"]), row["user_id"]) == (note_id, alice)
    assert store.tokens[token["id"]]["last_used_at"] is not None


def test_cannot_send_a_note_to_family(auth_on, store, client, monkeypatch):
    """Also when its owner may: an admin always has Family access."""
    import routes.api_v1.captures as captures_route

    monkeypatch.setattr(captures_route, "require_family_access", lambda _user: None)
    admin = _seed(store, email="admin@home.lan", role="admin")
    key, _ = _phone_key(client, admin)
    body = {"text": "hi", "destination": "family"}

    refused = client.post("/api/v1/captures", json=body, headers=_bearer(key))
    assert refused.status_code == 403
    assert store.notes_store.captures == {}
    signed_in = _bearer(_mint_jwt(admin, "admin"))
    assert client.post("/api/v1/captures", json=body, headers=signed_in).status_code == 201


def test_cannot_add_a_recording(auth_on, store, client):
    alice = _seed(store, email="alice@home.lan", role="user")
    key, _ = _phone_key(client, alice)
    made = client.post("/api/v1/captures", json={"text": "hi"}, headers=_bearer(key))
    path = f"/api/v1/captures/{made.json()['capture_id']}/attachments"
    clip = {"file": ("clip.webm", b"\x1aE\xdf\xa3" + b"\x00" * 40, "audio/webm")}

    assert client.post(path, files=clip, headers=_bearer(key)).status_code == 415
    assert store.notes_store.attachments == {}
    # The member's own sign-in still can.
    signed_in = _bearer(_mint_jwt(alice, "user"))
    assert client.post(path, files=clip, headers=signed_in).status_code == 201


def test_cannot_add_a_photo_to_another_members_note(auth_on, store, client):
    alice = _seed(store, email="alice@home.lan", role="user")
    bob = _seed(store, email="bob@home.lan", role="user")
    alices, _ = _phone_key(client, alice)
    bobs, _ = _phone_key(client, bob)
    note_id = client.post("/api/v1/captures", json={"text": "x"}, headers=_bearer(alices)).json()[
        "capture_id"
    ]
    resp = client.post(
        f"/api/v1/captures/{note_id}/attachments",
        files={"file": ("photo.png", PNG, "image/png")},
        headers=_bearer(bobs),
    )
    assert resp.status_code == 404
    assert store.notes_store.attachments == {}


# --- what it cannot do -----------------------------------------------------------


def test_every_other_route_refuses_it(auth_on, store, client):
    """An admin's phone key too: walks every route in the API description."""
    import auth
    import main

    admin = _seed(store, email="admin@home.lan", role="admin")
    key, _ = _phone_key(client, admin)
    allowed = {
        ("POST", "/api/v1/captures"),
        ("POST", "/api/v1/captures/{capture_id}/attachments"),
    }
    checked = 0
    for template, operations in main.app.openapi()["paths"].items():
        path = re.sub(r"\{[^}]+\}", "x", template)
        if auth._path_is_bypassed(path):
            continue  # public by design; no credential is read there
        for method in (m.upper() for m in operations if m != "parameters"):
            if (method, template) in allowed:
                continue
            resp = client.request(method, path, headers=_bearer(key))
            assert resp.status_code == 401, f"{method} {template} -> {resp.status_code}"
            checked += 1
    assert checked > 100


@pytest.mark.parametrize("path", ["/api/v1/captures/a/b/attachments", "/api/v1/captures/x/y"])
def test_lookalike_paths_are_refused(auth_on, store, client, path):
    alice = _seed(store, email="alice@home.lan", role="user")
    key, _ = _phone_key(client, alice)
    assert client.post(path, headers=_bearer(key)).status_code == 401


@pytest.mark.parametrize("auth_enabled", ["true", "false"])
def test_mcp_refuses_it(auth_on, store, client, monkeypatch, auth_enabled):
    alice = _seed(store, email="alice@home.lan", role="user")
    key, _ = _phone_key(client, alice)
    monkeypatch.setenv("AUTH_ENABLED", auth_enabled)
    resp = client.post(
        "/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=_bearer(key)
    )
    assert resp.status_code == 401


@pytest.mark.parametrize("scopes", [None, ["mcp:read", "mcp:write"]])
def test_an_ai_app_key_cannot_save_notes_over_rest(auth_on, store, client, scopes):
    from services import mcp_tokens

    alice = _seed(store, email="alice@home.lan", role="user")
    _, key = mcp_tokens.mint(alice, "Desktop", scopes=scopes)
    resp = client.post("/api/v1/captures", json={"text": "x"}, headers=_bearer(key))
    assert resp.status_code == 403
    assert store.notes_store.captures == {}


# --- ending it --------------------------------------------------------------------


@pytest.mark.parametrize("auth_enabled", ["true", "false"])
def test_a_revoked_key_stops_at_once(auth_on, store, client, monkeypatch, auth_enabled):
    alice = _seed(store, email="alice@home.lan", role="user")
    key, token = _phone_key(client, alice)
    note = {"json": {"text": "x"}, "headers": _bearer(key)}
    assert client.post("/api/v1/captures", **note).status_code == 201
    gone = client.delete(
        f"/api/v1/me/mcp-tokens/{token['id']}", headers=_bearer(_mint_jwt(alice, "user"))
    )
    assert gone.status_code == 200
    monkeypatch.setenv("AUTH_ENABLED", auth_enabled)
    assert client.post("/api/v1/captures", **note).status_code == 401


def test_an_expired_key_is_refused(auth_on, store, client):
    alice = _seed(store, email="alice@home.lan", role="user")
    key, token = _phone_key(client, alice)
    store.tokens[token["id"]]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    resp = client.post("/api/v1/captures", json={"text": "x"}, headers=_bearer(key))
    assert resp.status_code == 401


def test_each_key_has_its_own_rate_limit(auth_on, store, client, monkeypatch):
    import auth
    from rate_limit import RequestRateLimiter

    monkeypatch.setattr(
        auth, "_capture_token_limiter", RequestRateLimiter(max_requests=2, window_seconds=60.0)
    )
    alice = _seed(store, email="alice@home.lan", role="user")
    first, _ = _phone_key(client, alice)
    second, _ = _phone_key(client, alice)
    codes = [
        client.post("/api/v1/captures", json={"text": "x"}, headers=_bearer(first)).status_code
        for _ in range(3)
    ]
    assert codes == [201, 201, 429]
    other = client.post("/api/v1/captures", json={"text": "x"}, headers=_bearer(second))
    assert other.status_code == 201


# --- next to the speaker token (LUM-907) -------------------------------------


@pytest.mark.parametrize("auth_enabled", ["true", "false"])
def test_a_phone_key_is_not_a_speaker_token(auth_on, store, client, monkeypatch, auth_enabled):
    import auth

    key, _ = _phone_key(client, _seed(store, email="alice@home.lan", role="user"))
    monkeypatch.setenv("AUTH_ENABLED", auth_enabled)
    for path in auth.SPEAKER_PATHS:
        assert client.post(path, json={}, headers=_bearer(key)).status_code == 401


def test_a_speaker_token_cannot_save_notes(auth_on, store, client, monkeypatch):
    """Even a valid one: the note routes never ask the speaker token check."""
    from services.speaker import tokens as speaker_tokens

    monkeypatch.setattr(
        speaker_tokens, "verify", lambda _t: pytest.fail("speaker check ran on a note route")
    )
    bearer = _bearer("lspk_" + "a" * 45)
    for path in ("/api/v1/captures", "/api/v1/captures/x/attachments"):
        assert client.post(path, json={"text": "hi"}, headers=bearer).status_code == 401
