# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd

"""LUM-955: the ``sid`` check asks about the refresh family, and is on by default.

Every test runs with ``LUMOGIS_REQUIRE_SID_REVOCATION_CHECK`` unset and the
verdict cache at its default 30 s, i.e. what an install runs.
"""

from __future__ import annotations

import auth
import pytest
from fastapi.testclient import TestClient
from tests.test_auth_phase1 import _csrf_origin_headers

from services import auth_sessions as sess
from services import users as users_svc

pytest_plugins = ("tests.test_auth_phase1",)

EMAIL = "alice@home.lan"
PW = "verylongpassword12"


@pytest.fixture(autouse=True)
def _shipped_defaults(monkeypatch):
    monkeypatch.delenv("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", raising=False)
    monkeypatch.delenv("LUMOGIS_SID_REVOCATION_CACHE_TTL_SECONDS", raising=False)
    monkeypatch.delenv("LUMOGIS_REQUIRE_TV_CLAIM", raising=False)
    auth._SID_REVOCATION_CACHE._data.clear()
    auth._TOKEN_VER_CACHE._data.clear()
    yield
    auth._SID_REVOCATION_CACHE._data.clear()
    auth._TOKEN_VER_CACHE._data.clear()


class Browser:
    """One browser: a refresh cookie shared by tabs that each hold an access token."""

    def __init__(self, app) -> None:
        self.http = TestClient(app, headers=_csrf_origin_headers())
        r = self.http.post("/api/v1/auth/login", json={"email": EMAIL, "password": PW})
        assert r.status_code == 200, r.text
        self.token = r.json()["access_token"]

    @property
    def cookie(self) -> str:
        return self.http.cookies.get("lumogis_refresh")

    def refresh(self) -> str:
        r = self.http.post("/api/v1/auth/refresh")
        assert r.status_code == 200, r.text
        return r.json()["access_token"]

    def status(self, token: str) -> int:
        return self.http.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
        ).status_code


@pytest.fixture
def app(users_store, auth_env):
    import main

    users_svc.create_user(EMAIL, PW, "admin")
    with TestClient(main.app):  # runs the lifespan once for every browser
        yield main.app


def _claims(token: str) -> dict:
    payload = auth.verify_token(token)
    assert payload is not None
    return payload


@pytest.mark.parametrize("raw", [None, "true", "1", ""])
def test_check_is_on_unless_turned_off(monkeypatch, raw):
    if raw is not None:
        monkeypatch.setenv("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", raw)
    assert auth.require_sid_revocation_check() is True


@pytest.mark.parametrize("raw", ["false", " FALSE ", "0", "no"])
def test_check_can_be_turned_off(monkeypatch, raw):
    monkeypatch.setenv("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", raw)
    assert auth.require_sid_revocation_check() is False


@pytest.mark.parametrize("cache_ttl", ["30", "0"])
def test_two_tabs_refreshing_in_turn_both_keep_working(app, monkeypatch, cache_ttl):
    monkeypatch.setenv("LUMOGIS_SID_REVOCATION_CACHE_TTL_SECONDS", cache_ttl)
    browser = Browser(app)
    tab_a = tab_b = browser.token
    for _ in range(3):
        tab_a = browser.refresh()
        assert (browser.status(tab_a), browser.status(tab_b)) == (200, 200)
        tab_b = browser.refresh()
        assert (browser.status(tab_a), browser.status(tab_b)) == (200, 200)


def _logout_all(browser: Browser, token: str) -> None:
    r = browser.http.post("/api/v1/me/logout-all", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 204, r.text


def _change_password(browser: Browser, token: str) -> None:
    r = browser.http.post(
        "/api/v1/me/password",
        headers={"Authorization": f"Bearer {token}"},
        json={"current_password": PW, "new_password": "brandnewpassword12"},
    )
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("end_everything", [_logout_all, _change_password])
def test_account_wide_sign_out_ends_every_token_on_the_next_request(
    app, monkeypatch, end_everything
):
    laptop, phone = Browser(app), Browser(app)
    tokens = [laptop.token, laptop.refresh(), phone.token, phone.refresh()]
    assert [laptop.status(t) for t in tokens] == [200] * 4  # verdicts are now cached

    end_everything(laptop, tokens[1])

    assert [laptop.status(t) for t in tokens] == [401] * 4
    # The sid check rejects them by itself, not only through ``tv``.
    monkeypatch.setattr(auth, "resolve_current_token_version", lambda _u: 1)
    assert [laptop.status(t) for t in tokens] == [401] * 4


def test_refresh_token_reuse_ends_every_token_of_the_family(app):
    laptop, phone = Browser(app), Browser(app)
    stolen = laptop.cookie
    first, second = laptop.token, laptop.refresh()
    assert laptop.status(first) == laptop.status(second) == 200

    laptop.http.cookies.clear()
    replay = laptop.http.post("/api/v1/auth/refresh", cookies={"lumogis_refresh": stolen})

    assert replay.status_code == 401
    assert laptop.status(first) == laptop.status(second) == 401
    assert phone.status(phone.token) == 200


def test_sign_out_ends_the_other_tabs_and_not_the_other_devices(app):
    laptop, phone = Browser(app), Browser(app)
    tab_a, tab_b = laptop.token, laptop.refresh()
    assert laptop.status(tab_a) == laptop.status(tab_b) == 200

    assert laptop.http.post("/api/v1/auth/logout").status_code == 200

    assert laptop.status(tab_a) == laptop.status(tab_b) == 401
    assert phone.status(phone.token) == 200


def _revoke_as_member(uid: str, sid: str):
    return sess.revoke_session_for_user(session_id=sid, user_id=uid)


def _revoke_as_admin(uid: str, sid: str):
    return sess.revoke_session_admin(target_user_id=uid, session_id=sid, admin_user_id="boss")


@pytest.mark.parametrize("revoke", [_revoke_as_member, _revoke_as_admin])
def test_revoking_a_row_a_refresh_has_replaced_still_ends_the_device(app, revoke):
    """A session list loaded before the device's last refresh names the old row."""
    laptop = Browser(app)
    listed = _claims(laptop.token)
    current = laptop.refresh()

    assert revoke(listed["sub"], listed["sid"]) is not None

    assert laptop.status(current) == 401
    assert laptop.http.post("/api/v1/auth/refresh").status_code == 401


def test_revoking_an_ended_session_again_is_quiet(app, monkeypatch):
    laptop = Browser(app)
    c = _claims(laptop.token)
    audits: list[str] = []
    monkeypatch.setattr(sess, "_emit_audit", lambda action, **_k: audits.append(action))
    assert _revoke_as_member(c["sub"], c["sid"]) is not None
    assert _revoke_as_member(c["sub"], c["sid"]) is not None
    assert audits == [sess.ACTION_SESSION_REVOKED]


def test_a_foreign_session_id_revokes_nothing(app):
    laptop = Browser(app)
    assert _revoke_as_member("someone-else", _claims(laptop.token)["sid"]) is None
    assert laptop.status(laptop.token) == 200


def test_a_lookup_overtaken_by_a_revoke_is_not_cached(app, monkeypatch):
    """The lookup reads "live", the revoke commits and clears the cache, the lookup returns."""
    laptop = Browser(app)
    c = _claims(laptop.token)
    real = sess.session_family_state

    def overtaken(sid, uid):
        state = real(sid, uid)
        monkeypatch.setattr(sess, "session_family_state", real)
        _revoke_as_member(uid, sid)
        return state

    monkeypatch.setattr(sess, "session_family_state", overtaken)
    assert auth.jwt_revocation_failure_reason(c) is None  # it raced the revoke
    assert auth.jwt_revocation_failure_reason(c) == "invalid token"
