# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# ruff: noqa: F811 -- the fixtures of test_capture_tokens are imported
"""Browser keys (LUM-1210): ``lmcp_`` tokens with the ``browser:read`` scope.

Such a key reaches the ``/api/v1/browser`` routes (all but ``stop``) and nothing else.
"""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
from models.browser import OfferFields
from rate_limit import RequestRateLimiter
from tests.test_capture_tokens import _bearer
from tests.test_capture_tokens import _phone_key
from tests.test_capture_tokens import auth_on  # noqa: F401 -- fixture
from tests.test_capture_tokens import client  # noqa: F401 -- fixture
from tests.test_capture_tokens import store  # noqa: F401 -- fixture
from tests.test_mcp_tokens_routes import _mint_jwt
from tests.test_mcp_tokens_routes import _seed

from services import offer_reader

STATUS = "/api/v1/browser/status"
READ = "/api/v1/browser/read-offer"
OFFER = {"wish": "a bike", "title": "Bike", "text": "Red bike, $200."}
FIELDS = OfferFields(
    what_is_offered="bike",
    kind="for_sale",
    already_sold=False,
    works="yes",
    total_price=200.0,
    fits_wish=True,
    asks_payment_elsewhere=False,
    text_aimed_at_assistants=False,
)


@pytest.fixture(autouse=True)
def reader(monkeypatch):
    """The model is not under test here: who may ask it is. Records who asked."""
    import auth

    asked: list[str] = []

    def read_offer(*, user_id, **_):
        asked.append(user_id)
        return FIELDS

    monkeypatch.setattr(offer_reader, "read_offer", read_offer)
    monkeypatch.setattr(offer_reader, "model_state", lambda user_id: ("Gemma", True))
    auth._browser_token_limiter.clear()
    yield asked
    auth._browser_token_limiter.clear()


def _mint(client, user_id, scopes, role="user"):
    return client.post(
        "/api/v1/me/mcp-tokens",
        json={"label": "Laptop", "scopes": scopes},
        headers=_bearer(_mint_jwt(user_id, role)),
    )


def _browser_key(client, user_id, role="user") -> tuple[str, dict]:
    resp = _mint(client, user_id, ["browser:read"], role)
    assert resp.status_code == 201, resp.text
    return resp.json()["plaintext"], resp.json()["token"]


def _alice(store, role="user"):
    return _seed(store, email="alice@home.lan", role=role)


# --- minting -----------------------------------------------------------------


@pytest.mark.parametrize("apps", ["true", "false"])
def test_a_browser_key_expires_after_a_year_also_with_ai_apps_off(
    auth_on, store, client, monkeypatch, apps
):
    monkeypatch.setattr("config.is_mcp_enabled", lambda: apps == "true")
    _, token = _browser_key(client, _alice(store))
    assert token["scopes"] == ["browser:read"]
    left = datetime.fromisoformat(token["expires_at"]) - datetime.now(timezone.utc)
    assert timedelta(days=364) < left <= timedelta(days=365)


@pytest.mark.parametrize("other", ["mcp:read", "mcp:write", "capture:write"])
def test_browser_read_cannot_be_combined(auth_on, store, client, other):
    assert _mint(client, _alice(store), ["browser:read", other]).status_code == 422
    assert store.tokens == {}


# --- what it opens ------------------------------------------------------------


def test_the_key_opens_both_routes_for_its_owner(auth_on, store, client, reader):
    alice = _alice(store)
    key, _ = _browser_key(client, alice)

    status = client.get(STATUS, headers=_bearer(key))
    assert status.status_code == 200, status.text
    assert status.json() == {"api": 1, "model": "Gemma", "model_tested": True, "searches": True}
    read = client.post(READ, json=OFFER, headers=_bearer(key))
    assert read.status_code == 200, read.text
    assert read.json() == FIELDS.model_dump()
    assert reader == [alice]


def test_the_members_own_sign_in_opens_both_routes(auth_on, store, client, reader):
    jwt = _bearer(_mint_jwt(_alice(store), "user"))
    assert client.get(STATUS, headers=jwt).status_code == 200
    assert client.post(READ, json=OFFER, headers=jwt).status_code == 200


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/v1/documents"),
        ("POST", "/api/v1/captures"),
        ("GET", "/api/v1/captures"),
        ("GET", "/api/v1/me/mcp-tokens"),
        ("POST", "/api/v1/me/mcp-tokens"),
        ("POST", STATUS),
        ("GET", READ),
        ("GET", "/api/v1/browser/status/more"),
        ("POST", "/mcp/"),
    ],
)
def test_the_key_opens_nothing_else(auth_on, store, client, method, path):
    key, _ = _browser_key(client, _alice(store))
    resp = client.request(method, path, json={"text": "x"}, headers=_bearer(key))
    assert resp.status_code in (401, 403, 404), resp.text


def test_an_mcp_tool_call_refuses_the_key(auth_on, store, client, monkeypatch):
    monkeypatch.setattr("config.is_mcp_enabled", lambda: True)
    key, _ = _browser_key(client, _alice(store))
    assert client.post("/mcp/", json={}, headers=_bearer(key)).status_code == 401


@pytest.mark.parametrize("scopes", [["mcp:read"], ["mcp:read", "mcp:write"]])
def test_app_keys_do_not_open_the_browser_routes(auth_on, store, client, reader, scopes):
    key = _mint(client, _alice(store), scopes).json()["plaintext"]
    assert client.get(STATUS, headers=_bearer(key)).status_code == 403
    assert client.post(READ, json=OFFER, headers=_bearer(key)).status_code == 403
    assert reader == []


@pytest.mark.parametrize("auth", ["true", "false"])
def test_a_phone_key_is_no_sign_in_there(auth_on, store, client, reader, monkeypatch, auth):
    """401, as on every route but its own (``test_capture_tokens``)."""
    key, _ = _phone_key(client, _alice(store))
    monkeypatch.setenv("AUTH_ENABLED", auth)
    assert client.get(STATUS, headers=_bearer(key)).status_code == 401
    assert client.post(READ, json=OFFER, headers=_bearer(key)).status_code == 401
    assert reader == []


def test_an_unrestricted_old_key_does_not_open_them(auth_on, store, client):
    from services import mcp_tokens

    _, plaintext = mcp_tokens.mint(_alice(store), "old", scopes=None)
    assert client.get(STATUS, headers=_bearer(plaintext)).status_code == 403


@pytest.mark.parametrize("auth", ["true", "false"])
@pytest.mark.parametrize("how", ["revoked", "expired", "unknown"])
def test_a_dead_key_is_401(auth_on, store, client, reader, monkeypatch, auth, how):
    alice = _alice(store)
    key, token = _browser_key(client, alice)
    if how == "revoked":
        client.delete(
            f"/api/v1/me/mcp-tokens/{token['id']}", headers=_bearer(_mint_jwt(alice, "user"))
        )
    elif how == "expired":
        store.tokens[token["id"]]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    else:
        key = "lmcp_" + "a" * 45
    monkeypatch.setenv("AUTH_ENABLED", auth)

    assert client.get(STATUS, headers=_bearer(key)).status_code == 401
    assert client.post(READ, json=OFFER, headers=_bearer(key)).status_code == 401
    assert reader == []


def test_no_bearer_is_401(auth_on, store, client):
    assert client.get(STATUS).status_code == 401
    assert client.post(READ, json=OFFER).status_code == 401


def test_the_31st_call_in_a_minute_waits(auth_on, store, client):
    key, _ = _browser_key(client, _alice(store))
    codes = [client.get(STATUS, headers=_bearer(key)).status_code for _ in range(15)]
    codes += [client.post(READ, json=OFFER, headers=_bearer(key)).status_code for _ in range(15)]
    assert codes == [200] * 30
    late = client.post(READ, json=OFFER, headers=_bearer(key))
    assert late.status_code == 429
    assert late.headers["Retry-After"] == "60"


def test_the_limit_is_per_key(auth_on, store, client, monkeypatch):
    import auth

    monkeypatch.setattr(
        auth, "_browser_token_limiter", RequestRateLimiter(max_requests=1, window_seconds=60.0)
    )
    alice = _alice(store)
    one, two = _browser_key(client, alice)[0], _browser_key(client, alice)[0]
    assert client.get(STATUS, headers=_bearer(one)).status_code == 200
    assert client.get(STATUS, headers=_bearer(one)).status_code == 429
    assert client.get(STATUS, headers=_bearer(two)).status_code == 200


def test_an_admins_key_runs_as_a_plain_member(auth_on, store, client, monkeypatch):
    import auth

    seen = []
    real = auth._device_key_context

    def spy(request, rule):
        ctx = real(request, rule)
        seen.append(ctx.role)
        return ctx

    monkeypatch.setattr(auth, "_device_key_context", spy)
    admin = _alice(store, role="admin")
    key, _ = _browser_key(client, admin, role="admin")
    assert client.get(STATUS, headers=_bearer(key)).status_code == 200
    assert seen == ["user"]


def test_disabling_the_member_ends_the_key(auth_on, store, client):
    from services import mcp_tokens

    alice = _alice(store)
    key, _ = _browser_key(client, alice)
    mcp_tokens.cascade_revoke_for_user(alice, by_admin_user_id="admin")
    assert client.get(STATUS, headers=_bearer(key)).status_code == 401


# --- what the routes answer ---------------------------------------------------


@pytest.mark.parametrize(
    "code,status", [("no_home_model", 409), ("model_error", 502), ("model_unavailable", 503)]
)
def test_a_reading_failure_keeps_its_code(auth_on, store, client, monkeypatch, code, status):
    def fail(**_):
        raise offer_reader.OfferReadError(code)

    monkeypatch.setattr(offer_reader, "read_offer", fail)
    key, _ = _browser_key(client, _alice(store))
    resp = client.post(READ, json=OFFER, headers=_bearer(key))
    assert resp.status_code == status
    detail = resp.json()["detail"]
    assert detail["code"] == code and detail["message"]


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"wish": "   "},
        {"wish": "w" * 301},
        {"title": "t" * 301},
        {"text": ""},
        {"text": "t" * 8001},
    ],
    ids=["extra field", "blank wish", "long wish", "long title", "empty text", "long text"],
)
def test_a_bad_request_is_422(auth_on, store, client, reader, change):
    key, _ = _browser_key(client, _alice(store))
    resp = client.post(READ, json={**OFFER, **change}, headers=_bearer(key))
    assert resp.status_code == 422
    assert reader == []


def test_the_largest_request_is_taken(auth_on, store, client):
    key, _ = _browser_key(client, _alice(store))
    body = {"wish": "w" * 300, "title": "", "text": "t" * 8000}
    assert client.post(READ, json=body, headers=_bearer(key)).status_code == 200
