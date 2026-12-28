# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Account-state cascade on a real Postgres (LUM-885).

``FakeUsersStore`` does not model rollback or SQL semantics, so these are the
proof of (a) the ``mcp_tokens`` / ``user_invites`` JOINs on the real schema,
(b) the end-to-end cascades through ``TestClient``, (c) the 401 → refresh upgrade
path, and (d) atomicity: each rollback test fails the **last** helper step, so
the earlier statements must roll back for it to pass.

Skips when Postgres is unreachable (plain host without a stack). Under
``make compose-test`` Postgres is a ``depends_on`` service and these run for real.
"""

from __future__ import annotations

import time
import uuid
from contextlib import contextmanager

import jwt
import pytest
from fastapi.testclient import TestClient
from tests.integration._pgguard import require_postgres

import config

PW = "verylongpassword12"
NEW_PW = "brandnewpassword12"
ACCESS_SECRET = "cascade-live-access-secret"
MCP_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "lum885", "version": "0"},
    },
}


@pytest.fixture
def auth_env(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", ACCESS_SECRET)
    monkeypatch.setenv("LUMOGIS_JWT_REFRESH_SECRET", "cascade-live-refresh-secret")
    monkeypatch.setenv("ACCESS_TOKEN_TTL_SECONDS", "900")
    monkeypatch.setenv("REFRESH_TOKEN_TTL_SECONDS", "3600")
    monkeypatch.setenv("LUMOGIS_REFRESH_COOKIE_SECURE", "false")
    monkeypatch.delenv("LUMOGIS_PUBLIC_ORIGIN", raising=False)
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    yield
    from routes.auth import _reset_rate_limit_for_tests
    from routes.invites import _reset_limiters_for_tests

    _reset_rate_limit_for_tests()
    _reset_limiters_for_tests()


def _connect():
    """A new ``PostgresStore``. The app lifespan closes the store it was given, so
    anything that must query after the app exits (teardown) opens its own."""
    import os

    from adapters.postgres_store import PostgresStore

    return PostgresStore(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ.get("POSTGRES_USER", "lumogis"),
        password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        dbname=os.environ.get("POSTGRES_DB", "lumogis"),
    )


@pytest.fixture
def live_postgres(monkeypatch, auth_env):
    try:
        ms = _connect()
        if not ms.ping():
            raise RuntimeError("postgres ping failed")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres")

    monkeypatch.setitem(config._instances, "metadata_store", ms)
    yield ms


class Cast:
    """Users created by one test, removed (with what hangs off them) on teardown."""

    def __init__(self, ms) -> None:
        self.ms = ms
        self.ids: list[str] = []
        self.suffix = uuid.uuid4().hex[:8]

    def user(self, name: str, role: str = "user") -> tuple[str, str]:
        import services.users as users_svc

        email = f"lum885-{name}-{self.suffix}@home.lan"
        uid = users_svc.create_user(email, PW, role).id
        self.ids.append(uid)
        return uid, email

    def cleanup(self) -> None:
        self.ms = _connect()
        for uid in self.ids:
            for stmt in (
                "DELETE FROM password_reset_tokens WHERE user_id = %s",
                "DELETE FROM user_invites WHERE created_by = %s",
                "DELETE FROM mcp_tokens WHERE user_id = %s",
                "DELETE FROM speaker_tokens WHERE created_by = %s",
                "DELETE FROM auth_sessions WHERE user_id = %s",
                "DELETE FROM system_mail_outbox WHERE lower(to_addr) = "
                "(SELECT lower(email) FROM users WHERE id = %s)",
                "DELETE FROM users WHERE id = %s",
                "DELETE FROM member_erasures WHERE erased_user_id = %s",
            ):
                try:
                    self.ms.execute(stmt, (uid,))
                except Exception:
                    pass


@pytest.fixture
def cast(live_postgres):
    c = Cast(live_postgres)
    yield c
    c.cleanup()


@contextmanager
def _app():
    import main

    with TestClient(main.app) as client:
        yield client


def _login(client: TestClient, email: str, password: str = PW) -> str:
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, f"login {email}: {r.status_code} {r.text}"
    return r.json()["access_token"]


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _mint_mcp(client: TestClient, access: str) -> tuple[str, str]:
    r = client.post(
        "/api/v1/me/mcp-tokens", json={"label": "t", "scopes": ["mcp:read"]}, headers=_h(access)
    )
    assert r.status_code in (200, 201), r.text
    body = r.json()
    return body["plaintext"], body["token"]["id"]


def _mcp_status(client: TestClient, plaintext: str) -> int:
    r = client.post(
        "/mcp/",
        json=MCP_INIT,
        headers={
            "Authorization": f"Bearer {plaintext}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
    )
    return r.status_code


def _scalar(ms, sql: str, params: tuple):
    row = ms.fetch_one(sql, params)
    assert row is not None, (sql, params)
    return next(iter(row.values()))


# ---------------------------------------------------------------------------
# L1 / L2: the owner check on the real schema
# ---------------------------------------------------------------------------


def test_l1_deleted_owner_token_is_rejected(cast, live_postgres):
    ms = live_postgres
    m, m_email = cast.user("member")
    _a, a_email = cast.user("admin", "admin")
    with _app() as client:
        m_tok = _login(client, m_email)
        plaintext, token_id = _mint_mcp(client, m_tok)
        assert _mcp_status(client, plaintext) != 401  # negative control: the token works

        a_tok = _login(client, a_email)
        r = client.delete(f"/api/v1/admin/users/{m}", headers=_h(a_tok))
        assert r.status_code == 200, r.text

        assert _mcp_status(client, plaintext) == 401
    ms = _connect()  # the app lifespan closed the injected store
    assert ms.fetch_one("SELECT 1 AS x FROM mcp_tokens WHERE id = %s", (token_id,)) is None, (
        "LUM-188: a deleted member's token rows go too"
    )
    assert ms.fetch_one("SELECT id FROM users WHERE id = %s", (m,)) is None


def test_l2_backstop_rejects_when_the_cascade_was_skipped(cast, live_postgres):
    """Raw SQL bypasses the cascade: only the LEFT JOIN in verify() can catch it."""
    ms = live_postgres
    m, m_email = cast.user("member")
    n, n_email = cast.user("other")
    with _app() as client:
        p_m, _ = _mint_mcp(client, _login(client, m_email))
        p_n, _ = _mint_mcp(client, _login(client, n_email))
        assert _mcp_status(client, p_m) != 401 and _mcp_status(client, p_n) != 401

        ms.execute("UPDATE users SET disabled = TRUE WHERE id = %s", (m,))
        assert _mcp_status(client, p_m) == 401  # disabled owner

        ms.execute("DELETE FROM users WHERE id = %s", (n,))
        assert _mcp_status(client, p_n) == 401  # deleted owner (token row not revoked)
    ms = _connect()
    assert (
        ms.fetch_one(
            "SELECT 1 AS x FROM mcp_tokens WHERE user_id = %s AND revoked_at IS NULL", (n,)
        )
        is not None
    )


# ---------------------------------------------------------------------------
# L3 / L4: demotion, password change, logout-all
# ---------------------------------------------------------------------------


def test_l3_demoted_admin_cannot_repromote(cast):
    a, a_email = cast.user("admin", "admin")
    b, b_email = cast.user("admin2", "admin")
    with _app() as client_a, _app() as client_b:
        t_a = _login(client_a, a_email)
        t_old = _login(client_b, b_email)
        ok = client_b.get("/api/v1/admin/users", headers=_h(t_old))
        assert ok.status_code == 200  # negative control

        r = client_a.patch(f"/api/v1/admin/users/{b}", json={"role": "user"}, headers=_h(t_a))
        assert r.status_code == 200, r.text

        assert (
            client_b.patch(
                f"/api/v1/admin/users/{b}", json={"role": "admin"}, headers=_h(t_old)
            ).status_code
            == 401
        )
        assert client_b.post("/api/v1/auth/refresh").status_code == 401

        t_new = _login(client_b, b_email)  # signing in again works, as a member
        assert (
            client_b.patch(
                f"/api/v1/admin/users/{b}", json={"role": "admin"}, headers=_h(t_new)
            ).status_code
            == 403
        )
    del a


def _seed_push(ms, uid: str) -> int:
    """A real ``webpush_subscriptions`` row (LUM-917); returns its id."""
    row = ms.fetch_one(
        "INSERT INTO webpush_subscriptions (user_id, endpoint, p256dh, auth) "
        "VALUES (%s, %s, 'p', 'a') RETURNING id",
        (uid, f"https://push.example/{uuid.uuid4().hex}"),
    )
    assert row is not None
    return int(row["id"])


def _push_count(ms, uid: str) -> int:
    return int(
        _scalar(ms, "SELECT COUNT(*) AS n FROM webpush_subscriptions WHERE user_id = %s", (uid,))
    )


def test_l4_password_change_and_logout_all_revoke_mcp_tokens(cast, live_postgres):
    ms = live_postgres
    m, m_email = cast.user("member")
    other, _ = cast.user("other")
    with _app() as client:
        access = _login(client, m_email)
        token1, _ = _mint_mcp(client, access)
        assert _mcp_status(client, token1) != 401

        r = client.post(
            "/api/v1/me/password",
            json={"current_password": PW, "new_password": NEW_PW},
            headers=_h(access),
        )
        assert r.status_code == 200, r.text
        assert _mcp_status(client, token1) == 401

        access2 = _login(client, m_email, NEW_PW)
        token2, _ = _mint_mcp(client, access2)
        assert _mcp_status(client, token2) != 401
        # A password change leaves push rows alone; logout-all deletes them (LUM-917).
        _seed_push(ms, m)
        _seed_push(ms, m)
        _seed_push(ms, other)
        out = client.post("/api/v1/me/logout-all", headers=_h(access2))
        assert out.status_code == 204
        assert _mcp_status(client, token2) == 401
        assert _push_count(ms, m) == 0
        assert _push_count(ms, other) == 1

        # The dead token cannot re-create a row through /subscribe.
        again = client.post(
            "/api/v1/notifications/subscribe",
            json={
                "endpoint": "https://push.example/again",
                "keys": {"p256dh": "p", "auth": "a"},
            },
            headers=_h(access2),
        )
        assert again.status_code == 401, again.text
        assert _push_count(ms, m) == 0


# ---------------------------------------------------------------------------
# L5: a refresh JWT is not a Bearer, and the upgrade path is one refresh
# ---------------------------------------------------------------------------


def test_l5_refresh_as_bearer_rejected_and_typless_access_refreshes_once(cast):
    m, m_email = cast.user("member")
    with _app() as client:
        access = _login(client, m_email)
        claims = jwt.decode(access, options={"verify_signature": False})
        assert claims["typ"] == "access"
        assert client.get("/api/v1/auth/me", headers=_h(access)).status_code == 200

        cookie = client.cookies.get("lumogis_refresh")
        assert cookie, "login must set the refresh cookie"
        assert client.get("/api/v1/auth/me", headers=_h(cookie)).status_code == 401

        # An access token minted before this release: right secret, real sid/tv, no typ.
        now = int(time.time())
        typeless = jwt.encode(
            {
                "sub": m,
                "role": "user",
                "sid": claims["sid"],
                "tv": claims["tv"],
                "iat": now,
                "exp": now + 600,
            },
            ACCESS_SECRET,
            algorithm="HS256",
        )
        assert client.get("/api/v1/auth/me", headers=_h(typeless)).status_code == 401

        # The Web client's 401 -> refresh -> retry: the cookie still works,
        # and the freshly minted token carries typ.
        refreshed = client.post("/api/v1/auth/refresh")
        assert refreshed.status_code == 200, refreshed.text
        new_access = refreshed.json()["access_token"]
        assert client.get("/api/v1/auth/me", headers=_h(new_access)).status_code == 200


# ---------------------------------------------------------------------------
# L6 / L6b / L6c: atomicity. Fail the LAST helper step; everything before it
# must roll back, or the assertions below fail.
# ---------------------------------------------------------------------------


class _Boom(RuntimeError):
    pass


def _boom(*_a, **_k):
    raise _Boom("injected failure in the last helper step")


def _seed_holdings(cast, ms, uid: str) -> tuple[str, str]:
    """One active MCP token and one active session for ``uid``."""
    from services import auth_sessions as sess
    from services import mcp_tokens

    row, _plain = mcp_tokens.mint(uid, "seeded")
    sid = uuid.uuid4().hex
    ms.execute(
        "INSERT INTO auth_sessions (id, user_id, family_id, refresh_token_hash, expires_at, "
        "device_label, ip_hash, ua_hash) VALUES (%s, %s, %s, %s, NOW() + INTERVAL '1 day', "
        "%s, %s, %s)",
        (sid, uid, uuid.uuid4().hex, "r" * 64, "dev", "i" * 64, "u" * 64),
    )
    del sess
    return row.id, sid


def _assert_nothing_changed(ms, uid, token_id, sid, tv0):
    assert _scalar(ms, "SELECT token_version FROM users WHERE id = %s", (uid,)) == tv0
    assert ms.fetch_one(
        "SELECT 1 AS x FROM mcp_tokens WHERE id = %s AND revoked_at IS NULL", (token_id,)
    )
    assert ms.fetch_one(
        "SELECT 1 AS x FROM auth_sessions WHERE id = %s AND revoked_at IS NULL", (sid,)
    )


def test_l6_demotion_rolls_back_when_the_last_step_fails(cast, live_postgres, monkeypatch):
    import services.users as users_svc

    ms = live_postgres
    a, _ = cast.user("admin", "admin")
    b, _ = cast.user("admin2", "admin")
    token_id, sid = _seed_holdings(cast, ms, b)
    tv0 = _scalar(ms, "SELECT token_version FROM users WHERE id = %s", (b,))

    monkeypatch.setattr("services.user_invites.revoke_unredeemed_for_creator_in_transaction", _boom)
    with pytest.raises(_Boom):
        users_svc.update_role(b, "user", by_admin_user_id=a)

    assert _scalar(ms, "SELECT role FROM users WHERE id = %s", (b,)) == "admin"
    _assert_nothing_changed(ms, b, token_id, sid, tv0)


@pytest.mark.parametrize("path", ["change_own_password", "email_reset_redeem"])
def test_l6b_password_paths_roll_back_when_the_last_step_fails(
    cast, live_postgres, monkeypatch, path
):
    import services.users as users_svc

    from services import password_reset

    ms = live_postgres
    m, _ = cast.user("member")
    token_id, sid = _seed_holdings(cast, ms, m)
    tv0 = _scalar(ms, "SELECT token_version FROM users WHERE id = %s", (m,))
    hash0 = _scalar(ms, "SELECT password_hash FROM users WHERE id = %s", (m,))
    reset_plain = password_reset.mint(ms, m).plaintext if path == "email_reset_redeem" else None

    monkeypatch.setattr("services.auth_sessions.revoke_all_active_in_transaction_for_user", _boom)
    with pytest.raises(_Boom):
        if reset_plain is None:
            users_svc.change_own_password(m, PW, NEW_PW)
        else:
            password_reset.redeem(reset_plain, NEW_PW)

    assert _scalar(ms, "SELECT password_hash FROM users WHERE id = %s", (m,)) == hash0
    _assert_nothing_changed(ms, m, token_id, sid, tv0)
    if reset_plain is not None:
        assert (
            _scalar(
                ms,
                "SELECT COUNT(*) AS n FROM password_reset_tokens "
                "WHERE user_id = %s AND used_at IS NULL",
                (m,),
            )
            == 1
        ), "the reset link must not be burned by a rolled-back redeem"


def test_l6c_delete_rolls_back_when_the_last_step_fails(cast, live_postgres, monkeypatch):
    import services.users as users_svc

    ms = live_postgres
    a, _ = cast.user("admin", "admin")
    m, _ = cast.user("member")
    token_id, sid = _seed_holdings(cast, ms, m)
    tv0 = _scalar(ms, "SELECT token_version FROM users WHERE id = %s", (m,))

    monkeypatch.setattr("services.auth_sessions.revoke_all_active_in_transaction_for_user", _boom)
    with pytest.raises(_Boom):
        users_svc.delete_user(m, by_admin_user_id=a)

    assert ms.fetch_one("SELECT id FROM users WHERE id = %s", (m,)) is not None
    _assert_nothing_changed(ms, m, token_id, sid, tv0)


def test_l6d_logout_all_rolls_back_push_delete_when_it_fails(cast, live_postgres, monkeypatch):
    """LUM-917: the push delete is the LAST helper step; failing it (or failing after it ran)
    must roll back token_version, sessions, MCP tokens and the push row itself."""
    import services.users as users_svc

    from services import webpush

    ms = live_postgres
    m, _ = cast.user("member")
    token_id, sid = _seed_holdings(cast, ms, m)
    _seed_push(ms, m)
    tv0 = _scalar(ms, "SELECT token_version FROM users WHERE id = %s", (m,))

    real_delete = webpush.delete_all_for_user_in_transaction
    monkeypatch.setattr("services.webpush.delete_all_for_user_in_transaction", _boom)
    with pytest.raises(_Boom):
        users_svc.revoke_all_credentials(m)
    _assert_nothing_changed(ms, m, token_id, sid, tv0)
    assert _push_count(ms, m) == 1

    def delete_then_fail(user_id):
        assert real_delete(user_id) == 1
        raise _Boom("fail after the real delete ran")

    monkeypatch.setattr("services.webpush.delete_all_for_user_in_transaction", delete_then_fail)
    with pytest.raises(_Boom):
        users_svc.revoke_all_credentials(m)
    _assert_nothing_changed(ms, m, token_id, sid, tv0)
    assert _push_count(ms, m) == 1


# ---------------------------------------------------------------------------
# L7: an invite is valid only while its creator is an active admin
# ---------------------------------------------------------------------------


def test_l7_invite_of_a_demoted_creator_cannot_be_redeemed(cast, live_postgres):
    ms = live_postgres
    a, a_email = cast.user("admin", "admin")
    _b, b_email = cast.user("admin2", "admin")
    invitee = f"lum885-invitee-{cast.suffix}@home.lan"
    with _app() as client_a, _app() as client_b:
        t_a = _login(client_a, a_email)
        t_b = _login(client_b, b_email)

        def mint():
            r = client_a.post(
                "/api/v1/admin/users/invites", json={"role": "admin"}, headers=_h(t_a)
            )
            assert r.status_code == 201, r.text
            return r.json()["token"], r.json()["invite"]["id"]

        token1, id1 = mint()
        token2, id2 = mint()
        assert client_a.get(f"/api/v1/invites/{token1}").status_code == 200  # negative control

        r = client_b.patch(f"/api/v1/admin/users/{a}", json={"role": "user"}, headers=_h(t_b))
        assert r.status_code == 200, r.text

        # The cascade revoked the unredeemed invites ...
        assert client_a.get(f"/api/v1/invites/{token1}").status_code == 404
        redeem = client_a.post(
            f"/api/v1/invites/{token1}/redeem", json={"email": invitee, "password": PW}
        )
        assert redeem.status_code == 404
        assert _scalar(ms, "SELECT revoked_at FROM user_invites WHERE id = %s", (id1,)) is not None
        assert (
            ms.fetch_one("SELECT id FROM users WHERE lower(email) = lower(%s)", (invitee,)) is None
        )

        # ... and the redeem-time backstop holds on real SQL when the cascade was skipped.
        ms.execute("UPDATE user_invites SET revoked_at = NULL WHERE id = %s", (id2,))
        assert client_a.get(f"/api/v1/invites/{token2}").status_code == 404
        redeem2 = client_a.post(
            f"/api/v1/invites/{token2}/redeem", json={"email": invitee, "password": PW}
        )
        assert redeem2.status_code == 404
        assert (
            ms.fetch_one("SELECT id FROM users WHERE lower(email) = lower(%s)", (invitee,)) is None
        )


def test_l7b_consume_rechecks_the_creator_after_the_lookup(cast, live_postgres, monkeypatch):
    """A demotion that commits between the lookup and the consume still wins.

    The lookup is pinned to the row it saw while the creator was an admin; the
    creator is then demoted, so only the creator predicate inside the consume
    ``UPDATE`` can refuse the redeem.
    """
    from models.user_invite import InviteInvalidError

    from services import user_invites

    ms = live_postgres
    a, _ = cast.user("admin", "admin")
    invitee = f"lum885-race-{cast.suffix}@home.lan"
    internal, plaintext = user_invites.mint_invite(role="admin", allows_shared=True, created_by=a)

    prefix = plaintext[len("linv_") :][:16]
    stale_row = user_invites._lookup_active_by_prefix(prefix)
    assert stale_row is not None  # negative control: live while the creator is an admin

    ms.execute("UPDATE users SET role = 'user' WHERE id = %s", (a,))
    monkeypatch.setattr(user_invites, "_lookup_active_by_prefix", lambda _p: stale_row)

    with pytest.raises(InviteInvalidError):
        user_invites.redeem_invite(plaintext, invitee, PW)

    assert ms.fetch_one("SELECT id FROM users WHERE lower(email) = lower(%s)", (invitee,)) is None
    assert _scalar(ms, "SELECT used_at FROM user_invites WHERE id = %s", (internal.id,)) is None


# ---------------------------------------------------------------------------
# L8: a refresh racing a password change or "log out everywhere" (LUM-896)
# ---------------------------------------------------------------------------

_RACE_WAIT_S = 10


def _revoke(path: str, uid: str) -> None:
    import services.users as users_svc

    if path == "change_own_password":
        users_svc.change_own_password(uid, PW, NEW_PW)
    else:
        users_svc.revoke_all_credentials(uid)


def _live_sessions(ms, uid: str) -> int:
    return _scalar(
        ms,
        "SELECT COUNT(*) AS n FROM auth_sessions WHERE user_id = %s AND revoked_at IS NULL",
        (uid,),
    )


def _rotate_in_thread(uid: str, cookie: str, out: dict):
    import threading

    from services import auth_sessions as sess

    jti = jwt.decode(cookie, options={"verify_signature": False})["jti"]

    def run():
        try:
            out["result"] = sess.rotate_refresh(
                user_id=uid, jti=jti, refresh_jwt=cookie, refresh_ttl_seconds=3600
            )
        except Exception as exc:  # noqa: BLE001 - the test inspects it
            out["error"] = exc

    return threading.Thread(target=run, name="lum896-rotate", daemon=True)


def _wait_for_lock_waiter(ms) -> bool:
    """True once some backend on this database is waiting on a row lock."""
    deadline = time.monotonic() + _RACE_WAIT_S
    while time.monotonic() < deadline:
        n = _scalar(
            ms,
            "SELECT COUNT(*) AS n FROM pg_stat_activity "
            "WHERE datname = current_database() AND wait_event_type = 'Lock'",
            (),
        )
        if n:
            return True
        time.sleep(0.05)
    return False


def _in_rotation_thread() -> bool:
    import threading

    return threading.current_thread().name == "lum896-rotate"


@pytest.mark.parametrize("path", ["change_own_password", "revoke_all_credentials"])
def test_l8a_revoke_committing_after_the_preread_wins(cast, live_postgres, monkeypatch, path):
    """The revoke commits between the rotation's first read and its transaction.

    Before LUM-896 the rotation's ``UPDATE`` of the old row matched 0 rows, the
    ``INSERT`` still ran, and the new session outlived the password change.
    """
    import threading

    import auth as auth_mod
    from services.auth_sessions import RefreshError

    ms = live_postgres
    m, m_email = cast.user("member")
    with _app() as client:
        _login(client, m_email)
        cookie = client.cookies.get("lumogis_refresh")
        assert cookie

        paused, release = threading.Event(), threading.Event()
        real_mint = auth_mod.mint_refresh_token

        def mint_then_wait(*a, **k):
            # Called after the pre-read and before ``ms.transaction()``.
            if _in_rotation_thread():
                paused.set()
                assert release.wait(_RACE_WAIT_S), "test never released the rotation"
            return real_mint(*a, **k)

        monkeypatch.setattr(auth_mod, "mint_refresh_token", mint_then_wait)
        out: dict = {}
        t = _rotate_in_thread(m, cookie, out)
        t.start()
        assert paused.wait(_RACE_WAIT_S), "rotation never reached the window"

        _revoke(path, m)
        release.set()
        t.join(_RACE_WAIT_S)
        assert not t.is_alive()

        assert isinstance(out.get("error"), RefreshError), out
        assert _live_sessions(ms, m) == 0
        monkeypatch.setattr(auth_mod, "mint_refresh_token", real_mint)
        assert client.post("/api/v1/auth/refresh").status_code == 401


@pytest.mark.parametrize("path", ["change_own_password", "revoke_all_credentials"])
def test_l8b_revoke_starting_inside_the_rotation_transaction_wins(
    cast, live_postgres, monkeypatch, path
):
    """The revoke starts while the rotation transaction is open, after its INSERT.

    Before LUM-896 the revoke could not see the uncommitted row and left it
    alive. Now the rotation's ``FOR SHARE`` on ``users`` makes the revoke wait
    for its commit, and the revoke then revokes the new row too.
    """
    import threading

    ms = live_postgres
    m, m_email = cast.user("member")
    with _app() as client:
        _login(client, m_email)
        cookie = client.cookies.get("lumogis_refresh")
        assert cookie

        inserted, release = threading.Event(), threading.Event()
        real_execute = ms.execute

        def execute_then_wait(query, params=None):
            real_execute(query, params)
            if _in_rotation_thread() and query.startswith("INSERT INTO auth_sessions"):
                inserted.set()
                assert release.wait(_RACE_WAIT_S), "test never released the rotation"

        monkeypatch.setattr(ms, "execute", execute_then_wait)
        out: dict = {}
        t = _rotate_in_thread(m, cookie, out)
        t.start()
        assert inserted.wait(_RACE_WAIT_S), "rotation never inserted"

        revoke_out: dict = {}

        def run_revoke():
            try:
                _revoke(path, m)
            except Exception as exc:  # noqa: BLE001
                revoke_out["error"] = exc

        r = threading.Thread(target=run_revoke, daemon=True)
        r.start()
        # The revoke must queue behind the rotation's FOR SHARE on ``users``.
        assert _wait_for_lock_waiter(ms), "the revoke never waited on the rotation's lock"
        release.set()
        t.join(_RACE_WAIT_S)
        r.join(_RACE_WAIT_S)
        assert not t.is_alive() and not r.is_alive()
        assert "error" not in revoke_out, revoke_out
        assert "error" not in out, out  # the rotation committed first

        assert _live_sessions(ms, m) == 0, "the rotated-in session survived the revoke"
        monkeypatch.setattr(ms, "execute", real_execute)
        _new_sid, new_refresh, _tv = out["result"]
        assert client.post("/api/v1/auth/refresh").status_code == 401  # the presented cookie
        client.cookies.clear()
        again = client.post("/api/v1/auth/refresh", cookies={"lumogis_refresh": new_refresh})
        assert again.status_code == 401  # nor the rotated-in one


# ---------------------------------------------------------------------------
# L9: the family check and single-device revoke (LUM-955)
# ---------------------------------------------------------------------------


def test_l9a_family_state_follows_rotation_and_revoke(cast, live_postgres):
    from services import auth_sessions as sess

    m, m_email = cast.user("member")
    other, _ = cast.user("other")
    with _app() as client:
        first = _login(client, m_email)
        second = client.post("/api/v1/auth/refresh").json()["access_token"]
        sid1, sid2 = (
            jwt.decode(t, options={"verify_signature": False})["sid"] for t in (first, second)
        )
        assert sid1 != sid2
        assert sess.session_family_state(sid1, m) == (sid1, True)
        assert sess.session_family_state(sid2, m) == (sid1, True)
        assert sess.session_family_state(sid2, other) == (None, False)
        assert sess.session_family_state("no-such-row", m) == (None, False)
        for tok in (first, second):
            assert client.get("/api/v1/auth/me", headers=_h(tok)).status_code == 200

        assert client.post("/api/v1/auth/logout").status_code == 200

        assert sess.session_family_state(sid1, m) == (sid1, False)
        for tok in (first, second):
            assert client.get("/api/v1/auth/me", headers=_h(tok)).status_code == 401


def test_l9b_device_revoke_inside_the_rotation_transaction_wins(cast, live_postgres, monkeypatch):
    """A device revoke during that device's refresh ends the rotated-in session too.

    Revoking only the named row left the new one alive. Without the ``users``
    lock in ``_revoke_family`` the revoke cannot see the uncommitted row.
    """
    import threading

    from services import auth_sessions as sess

    ms = live_postgres
    m, m_email = cast.user("member")
    with _app() as client:
        sid = jwt.decode(_login(client, m_email), options={"verify_signature": False})["sid"]
        cookie = client.cookies.get("lumogis_refresh")
        inserted, release = threading.Event(), threading.Event()
        real_execute = ms.execute

        def execute_then_wait(query, params=None):
            real_execute(query, params)
            if _in_rotation_thread() and query.startswith("INSERT INTO auth_sessions"):
                inserted.set()
                assert release.wait(_RACE_WAIT_S), "test never released the rotation"

        monkeypatch.setattr(ms, "execute", execute_then_wait)
        out: dict = {}
        t = _rotate_in_thread(m, cookie, out)
        t.start()
        assert inserted.wait(_RACE_WAIT_S), "rotation never inserted"

        r = threading.Thread(
            target=lambda: out.update(
                revoked=sess.revoke_session_for_user(session_id=sid, user_id=m)
            ),
            daemon=True,
        )
        r.start()
        assert _wait_for_lock_waiter(ms), "the revoke never waited on the rotation's lock"
        release.set()
        t.join(_RACE_WAIT_S)
        r.join(_RACE_WAIT_S)
        assert "error" not in out and out.get("revoked") is not None, out
        assert _live_sessions(ms, m) == 0, "the rotated-in session survived the revoke"


# ---------------------------------------------------------------------------
# L10: taking an account over from the shell (LUM-31)
# ---------------------------------------------------------------------------


def test_l10_shell_takeover_ends_the_previous_owners_ways_back(cast, live_postgres):
    ms = live_postgres
    uid, email = cast.user("stranger", "admin")
    mine = f"lum31-owner-{cast.suffix}@home.lan"
    from services.speaker import tokens as speaker_tokens

    from services import users as users_svc

    with _app() as client:
        access = _login(client, email)
        r = client.post("/api/v1/admin/users/invites", json={"role": "admin"}, headers=_h(access))
        assert r.status_code == 201, r.text
        invite = r.json()["token"]
        assert client.get(f"/api/v1/invites/{invite}").status_code == 200  # negative control
        _, speaker = speaker_tokens.mint("Kitchen", actor_user_id=uid)
        users_svc.cli_reset_password(email=email, user_id=None, new_password=PW)
        assert speaker_tokens.verify(speaker) is not None  # a forgotten password keeps it

        users_svc.cli_reset_password(email=email, user_id=None, new_password=NEW_PW, new_email=mine)

        assert client.get(f"/api/v1/invites/{invite}").status_code == 404
        assert speaker_tokens.verify(speaker) is None
        old = client.post("/api/v1/auth/login", json={"email": email, "password": NEW_PW})
        assert old.status_code == 401
        _login(client, mine, NEW_PW)
        assert _scalar(ms, "SELECT email FROM users WHERE id = %s", (uid,)) == mine


# ---------------------------------------------------------------------------
# L11: speaker tokens end with the admin who made them (LUM-1149)
# ---------------------------------------------------------------------------

_CHECK = "/api/v1/house/speaker/check"


@pytest.fixture
def notes(monkeypatch):
    from services.notifications import dispatcher

    sent: list = []
    monkeypatch.setattr(dispatcher, "emit", sent.append)
    return sent


def _speaker_token(uid: str, label: str = "Kitchen") -> str:
    from services.speaker import tokens

    return tokens.mint(label, actor_user_id=uid)[1]


def _revoked_row(ms, plaintext: str) -> dict:
    row = ms.fetch_one(
        "SELECT revoked_at, revoked_by FROM speaker_tokens WHERE token_prefix = %s",
        (plaintext[5:21],),
    )
    assert row is not None
    return row


def _admin_change(client, access: str, uid: str, change: str) -> None:
    if change == "delete":
        r = client.delete(f"/api/v1/admin/users/{uid}", headers=_h(access))
    else:
        body = {"role": "user"} if change == "demote" else {"disabled": True}
        r = client.patch(f"/api/v1/admin/users/{uid}", json=body, headers=_h(access))
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("change", ["delete", "demote", "disable"])
def test_l11_speaker_token_ends_when_its_admin_goes(cast, live_postgres, notes, change):
    ms = live_postgres
    a, a_email = cast.user("admin", "admin")
    b, _ = cast.user("admin2", "admin")
    with _app() as client:
        theirs = _speaker_token(b, "Hall")
        mine = _speaker_token(a)
        assert client.get(_CHECK, headers=_h(theirs)).status_code == 200  # negative control

        _admin_change(client, _login(client, a_email), b, change)

        assert client.get(_CHECK, headers=_h(theirs)).status_code == 401
        assert client.get(_CHECK, headers=_h(mine)).status_code == 200
    ms = _connect()  # the app lifespan closed the injected store
    # The owner check alone would answer 401: the row shows the cascade ran.
    row = _revoked_row(ms, theirs)
    assert row["revoked_at"] is not None and row["revoked_by"] == a
    assert _revoked_row(ms, mine)["revoked_at"] is None
    told = [n.user_id for n in notes if n.notification_type.value == "speaker_token_ended"]
    assert a in told and b not in told


@pytest.mark.parametrize("change", ["disable", "demote"])
def test_l11b_ended_tokens_do_not_come_back(cast, live_postgres, notes, change):
    a, a_email = cast.user("admin", "admin")
    b, _ = cast.user("admin2", "admin")
    with _app() as client:
        theirs = _speaker_token(b)
        access = _login(client, a_email)
        _admin_change(client, access, b, change)
        back = {"disabled": False} if change == "disable" else {"role": "admin"}
        r = client.patch(f"/api/v1/admin/users/{b}", json=back, headers=_h(access))
        assert r.status_code == 200, r.text
        assert client.get(_CHECK, headers=_h(theirs)).status_code == 401
    assert a


def test_l11c_self_delete_ends_the_token_and_tells_the_others(cast, live_postgres, notes):
    import services.users as users_svc

    a, _ = cast.user("admin", "admin")
    b, _ = cast.user("admin2", "admin")
    with _app() as client:
        theirs = _speaker_token(b)
        assert users_svc.delete_user(b) is True
        assert client.get(_CHECK, headers=_h(theirs)).status_code == 401
    # No audit row is looked for: rows under the erased id go with the account.
    assert _revoked_row(_connect(), theirs)["revoked_at"] is not None
    told = [n.user_id for n in notes if n.notification_type.value == "speaker_token_ended"]
    assert a in told and b not in told


def test_l11d_the_token_keeps_working_when_the_disable_rolls_back(
    cast, live_postgres, monkeypatch, notes
):
    import services.users as users_svc
    from services.speaker import tokens as speaker_tokens

    ms = live_postgres
    a, _ = cast.user("admin", "admin")
    b, _ = cast.user("admin2", "admin")
    theirs = _speaker_token(b)
    real = ms.execute

    def fail_the_flag(sql, params=None):
        if sql.startswith("UPDATE users SET disabled = TRUE"):
            raise _Boom("the statement after the helper")
        return real(sql, params)

    monkeypatch.setattr(ms, "execute", fail_the_flag)
    with pytest.raises(_Boom):
        users_svc.set_disabled(b, True, by_admin_user_id=a)

    assert speaker_tokens.verify(theirs) is not None
    assert _revoked_row(ms, theirs)["revoked_at"] is None
    assert notes == []


# ---------------------------------------------------------------------------
# L12: a password-reset link and its waiting mail die with a sign-out (LUM-1173)
# ---------------------------------------------------------------------------


@pytest.fixture
def reset_links(monkeypatch):
    """Turn the request route on without SMTP or proof of work; collect the mailed tokens."""
    from routes import password_reset as routes

    tokens: list[str] = []

    def _url(plaintext: str) -> str:
        tokens.append(plaintext)
        return f"https://home.example/reset-password?token={plaintext}"

    monkeypatch.setattr("services.system_mail.email_reset_enabled", lambda: True)
    monkeypatch.setattr("services.altcha_challenge.verify", lambda _solution: True)
    monkeypatch.setattr("services.password_reset.build_reset_url", _url)
    routes._reset_limiters_for_tests()
    yield tokens
    routes._reset_limiters_for_tests()


def _waiting_mail(ms, email: str) -> int:
    return _scalar(
        ms,
        "SELECT COUNT(*) AS n FROM system_mail_outbox "
        "WHERE sent_at IS NULL AND lower(to_addr) = lower(%s)",
        (email,),
    )


def _open_links(ms, uid: str) -> int:
    return _scalar(
        ms,
        "SELECT COUNT(*) AS n FROM password_reset_tokens WHERE user_id = %s AND used_at IS NULL",
        (uid,),
    )


def _ask_for_link(client: TestClient, email: str) -> None:
    r = client.post("/api/v1/password-reset/request", json={"email": email, "altcha": "x"})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("change", ["sign_out_everywhere", "disable_then_enable"])
def test_l12a_reset_link_and_waiting_mail_die_with_the_sign_out(
    cast, live_postgres, reset_links, change
):
    ms = live_postgres
    m, m_email = cast.user("member")
    other, other_email = cast.user("other")
    _a, a_email = cast.user("admin", "admin")
    with _app() as client:
        _ask_for_link(client, m_email)
        _ask_for_link(client, other_email)
        token = reset_links[0]
        assert _open_links(ms, m) == 1 and _waiting_mail(ms, m_email) == 1

        if change == "sign_out_everywhere":
            access = _login(client, m_email)
            assert client.post("/api/v1/me/logout-all", headers=_h(access)).status_code == 204
        else:
            admin = _login(client, a_email)
            for disabled in (True, False):
                r = client.patch(
                    f"/api/v1/admin/users/{m}", json={"disabled": disabled}, headers=_h(admin)
                )
                assert r.status_code == 200, r.text

        assert _open_links(ms, m) == 0 and _waiting_mail(ms, m_email) == 0
        assert _open_links(ms, other) == 1 and _waiting_mail(ms, other_email) == 1
        r = client.post(
            "/api/v1/password-reset/redeem", json={"token": token, "new_password": NEW_PW}
        )
        assert r.status_code == 404, r.text
        _login(client, m_email)  # the old password still works


def _thread(fn, out: dict):
    import threading

    def run() -> None:
        try:
            out["result"] = fn()
        except Exception as exc:  # noqa: BLE001 - asserted on by the test
            out["error"] = exc

    return threading.Thread(target=run, daemon=True)


def _race(monkeypatch, ms, *, target: str, first, second) -> tuple[dict, dict]:
    """Run ``first`` up to its call of ``target``, start ``second``, then let both finish."""
    import importlib
    import threading

    module_name, attr = target.rsplit(".", 1)
    real = getattr(importlib.import_module(module_name), attr)
    paused, release = threading.Event(), threading.Event()

    def pause_then_call(*args, **kwargs):
        if not paused.is_set():
            paused.set()
            assert release.wait(_RACE_WAIT_S), "test never released the first change"
        return real(*args, **kwargs)

    monkeypatch.setattr(target, pause_then_call)
    out1: dict = {}
    out2: dict = {}
    t1, t2 = _thread(first, out1), _thread(second, out2)
    t1.start()
    assert paused.wait(_RACE_WAIT_S), "the first change never reached the pause"
    t2.start()
    assert _wait_for_lock_waiter(ms), "the second change never waited on a lock"
    release.set()
    t1.join(_RACE_WAIT_S)
    t2.join(_RACE_WAIT_S)
    assert not t1.is_alive() and not t2.is_alive()
    return out1, out2


def test_l12b_redeem_waiting_on_a_sign_out_finds_the_link_dead(cast, live_postgres, monkeypatch):
    """The sign-out holds the ``users`` row; the redeem queues behind it. No deadlock."""
    import services.users as users_svc

    from services import password_reset

    ms = live_postgres
    m, _ = cast.user("member")
    token = password_reset.mint(ms, m).plaintext
    hash0 = _scalar(ms, "SELECT password_hash FROM users WHERE id = %s", (m,))

    # Pauses after the sign-out's token_version bump, before it reaches the reset tables.
    signed_out, redeemed = _race(
        monkeypatch,
        ms,
        target="services.password_reset.invalidate_for_user",
        first=lambda: users_svc.revoke_all_credentials(m),
        second=lambda: password_reset.redeem(token, NEW_PW),
    )

    assert "error" not in signed_out, signed_out
    assert isinstance(redeemed.get("error"), password_reset.ResetTokenInvalidError), redeemed
    assert _scalar(ms, "SELECT password_hash FROM users WHERE id = %s", (m,)) == hash0


def test_l12c_sign_out_waiting_on_a_redeem_succeeds_after_it(cast, live_postgres, monkeypatch):
    """The redeem holds the ``users`` row and wins; the sign-out then runs. No deadlock."""
    import services.users as users_svc

    from services import password_reset

    ms = live_postgres
    m, _ = cast.user("member")
    token = password_reset.mint(ms, m).plaintext
    tv0 = _scalar(ms, "SELECT token_version FROM users WHERE id = %s", (m,))

    # Pauses with the link consumed and the password not yet written.
    redeemed, signed_out = _race(
        monkeypatch,
        ms,
        target="services.users.apply_new_password_in_transaction",
        first=lambda: password_reset.redeem(token, NEW_PW),
        second=lambda: users_svc.revoke_all_credentials(m),
    )

    assert redeemed.get("result") == m, redeemed
    assert "error" not in signed_out, signed_out
    assert _scalar(ms, "SELECT token_version FROM users WHERE id = %s", (m,)) == tv0 + 2


def test_l12d_a_request_waiting_on_an_address_change_sends_no_link(
    cast, live_postgres, monkeypatch
):
    """The request looked the account up under its old address, then queues behind the
    change. Without the second look the old address gets a link that works."""
    import routes.password_reset as reset_routes
    import services.users as users_svc

    monkeypatch.setenv("LUMOGIS_PUBLIC_ORIGIN", "https://lumogis.example")
    ms = live_postgres
    m, _ = cast.user("member")
    old = users_svc.get_user_by_id(m).email
    new = f"new-{old}"

    # Pauses with the new address written and not yet committed.
    changed, _requested = _race(
        monkeypatch,
        ms,
        target="services.users.apply_new_password_in_transaction",
        first=lambda: users_svc._apply_new_password(m, NEW_PW, new_email=new),
        second=lambda: reset_routes._dispatch_or_pad(old),
    )

    assert "error" not in changed, changed
    assert users_svc.get_user_by_id(m).email == new
    assert _open_links(ms, m) == 0 and _waiting_mail(ms, old) == 0
