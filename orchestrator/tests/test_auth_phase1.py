# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Phase 1 (auth foundation) tests for family-LAN multi-user.

Covers:

* :class:`UserContext` role parsing (dev mode = admin; AUTH_ENABLED=true
  reads the JWT ``role`` claim; missing claim defaults to ``user``;
  invalid role -> 401).
* JWT round-trip (mint + verify) for both access and refresh tokens.
* :func:`services.users.bootstrap_if_empty` semantics.
* :func:`main._enforce_auth_consistency` refusal modes.
* ``/api/v1/auth/login`` end-to-end with rate limiting and timing-attack
  floor on the unknown-email path.
* ``/api/v1/auth/refresh`` rotation via ``auth_sessions`` reuse detection.
* ``/api/v1/auth/logout`` revokes server-side refresh session row.
* ``/api/v1/auth/me`` for both dev mode and authenticated mode.
"""

from __future__ import annotations

import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import jwt
import pytest
from fastapi.testclient import TestClient
from tests._auth_session_fake import family_state_row
from tests._auth_session_fake import is_family_state_query


def _csrf_origin_headers() -> dict[str, str]:
    """Match browser behaviour when LUMOGIS_PUBLIC_ORIGIN is set (Caddy/compose)."""
    o = os.environ.get("LUMOGIS_PUBLIC_ORIGIN", "").strip()
    return {"Origin": o} if o else {}


# ---------------------------------------------------------------------------
# Lightweight in-memory users-table mock
# ---------------------------------------------------------------------------


class FakeUsersStore:
    """Tiny in-memory MetadataStore: ``users``, ``auth_sessions``, ``app_settings``,
    plus MCP tokens, invites and ``webpush_subscriptions`` (LUM-917)."""

    def __init__(self):
        self.rows: dict[str, dict] = {}
        self.auth_sessions: dict[str, dict] = {}
        self.settings: dict[str, str] = {}
        self.exec_log: list[tuple[str, tuple]] = []
        # Every statement, in order, across execute / fetch_one / fetch_all
        # (LUM-885: lets a test assert the revocation helper's statement order).
        self.stmt_log: list[str] = []
        self.sid_revoked_lookup_calls = 0
        # LUM-885: MCP tokens and user invites, so the account-state cascade
        # can be asserted without a real database.
        self.mcp_tokens: dict[str, dict] = {}
        self.invites: dict[str, dict] = {}
        # LUM-917: Web Push subscriptions, keyed by row id.
        self.webpush_subscriptions: dict[int, dict] = {}
        # LUM-1149: speaker tokens, keyed by id. They have a maker, not a ``user_id``.
        self.speaker_tokens: dict[str, dict] = {}

    def ping(self) -> bool:
        return True

    def execute(self, query: str, params: tuple | None = None) -> None:
        self.exec_log.append((query, params or ()))
        q = " ".join(query.split()).lower()
        self.stmt_log.append(q)
        p = params or ()

        if q.startswith("insert into users"):
            if len(p) >= 5:
                uid, email, pw_hash, role, allows_shared = p[0], p[1], p[2], p[3], p[4]
            else:
                uid, email, pw_hash, role = p[:4]
                allows_shared = True
            self.rows[uid] = {
                "id": uid,
                "email": email,
                "password_hash": pw_hash,
                "role": role,
                "disabled": False,
                "created_at": datetime.now(timezone.utc),
                "last_login_at": None,
                "token_version": 1,
                "allows_shared": allows_shared,
            }
            return
        if q.startswith("insert into app_settings"):
            key, val = p[0], p[1]
            if key not in self.settings:
                self.settings[key] = val
            return
        if q.startswith("insert into auth_sessions"):
            sid, uid, fam, hsh, exp, dlab, ih, uh = (
                p[0],
                p[1],
                p[2],
                p[3],
                p[4],
                p[5],
                p[6],
                p[7],
            )
            now = datetime.now(timezone.utc)
            self.auth_sessions[sid] = {
                "id": sid,
                "user_id": uid,
                "family_id": fam,
                "refresh_token_hash": hsh,
                "created_at": now,
                "last_used_at": None,
                "expires_at": exp,
                "revoked_at": None,
                "device_label": dlab,
                "ip_hash": ih,
                "ua_hash": uh,
            }
            return

        if q.startswith("update users set email ="):
            email, uid = params
            if uid in self.rows:
                self.rows[uid]["email"] = email
            return

        if q.startswith("update users set role ="):
            self.rows[p[1]]["role"] = p[0]
            return

        # LUM-885: the token_version bump moved into the revocation helper
        # (a separate ``UPDATE … RETURNING token_version``), so this is the flag only.
        if "update users set disabled = true" in q:
            uid = str(p[-1])
            row = self.rows.get(uid)
            if row:
                row["disabled"] = True
            return

        if q.startswith("update users set disabled = false where id ="):
            self.rows[p[0]]["disabled"] = False
            return
        if q.startswith("update users set last_login_at = now()"):
            self.rows[p[0]]["last_login_at"] = datetime.now(timezone.utc)
            return

        # Password change — `_apply_new_password` (the token_version bump is the
        # revocation helper's, LUM-885).
        if "update users set password_hash" in q:
            self.rows[p[1]]["password_hash"] = p[0]
            return

        if q.startswith("delete from auth_sessions where user_id ="):
            uid = str(p[0])
            self.auth_sessions = {
                k: v for k, v in self.auth_sessions.items() if v["user_id"] != uid
            }
            return

        if q.startswith("delete from users where id ="):
            self.rows.pop(p[0], None)
            uid_del = str(p[0])
            self.auth_sessions = {
                k: v for k, v in self.auth_sessions.items() if v["user_id"] != uid_del
            }
            return

        # auth_sessions revocation (logout / reuse / revoke-one)
        if "update auth_sessions set revoked_at" in q:
            now = datetime.now(timezone.utc)
            if "where family_id =" in q:
                fid = str(p[0])
                for srow in list(self.auth_sessions.values()):
                    if srow["family_id"] == fid and srow["revoked_at"] is None:
                        srow["revoked_at"] = now
                return
            if "where id =" in q and "user_id" not in q:
                sid = str(p[0])
                srow = self.auth_sessions.get(sid)
                if srow and srow["revoked_at"] is None:
                    srow["revoked_at"] = now
                return

    def fetch_one(self, query: str, params: tuple | None = None) -> dict | None:
        q = " ".join(query.split()).lower()
        self.stmt_log.append(q)
        p = params or ()
        # LUM-188: the erasure deletes every per-user table with one statement shape.
        if q.startswith("with gone as (delete from "):
            rows = getattr(self, q.split()[5], None)
            if not isinstance(rows, dict):
                return {"n": 0}
            gone = [k for k, v in rows.items() if v["user_id"] == str(p[0])]
            for k in gone:
                del rows[k]
            return {"n": len(gone)}
        # LUM-885 row locks used by update_role / delete_user.
        if q.startswith("select role from users where id = %s for update"):
            row = self.rows.get(str(p[0]))
            return {"role": row["role"]} if row else None
        if q.startswith("select id from users where id = %s for update"):
            return {"id": str(p[0])} if str(p[0]) in self.rows else None
        # LUM-885 mcp_tokens.verify(): token LEFT JOIN its owner row.
        if q.startswith("select t.*, u.id as owner_id, u.disabled as owner_disabled"):
            for tok in self.mcp_tokens.values():
                if tok["token_prefix"] == p[0] and tok.get("revoked_at") is None:
                    owner = self.rows.get(tok["user_id"])
                    return {
                        **tok,
                        "owner_id": owner["id"] if owner else None,
                        "owner_disabled": owner["disabled"] if owner else None,
                    }
            return None
        if q.startswith("select id from users where lower(email) ="):
            target = p[0].lower()
            for row in self.rows.values():
                if row["email"].lower() == target:
                    return {"id": row["id"]}
            return None
        if q.startswith("select * from users where id ="):
            return dict(self.rows.get(p[0])) if p[0] in self.rows else None
        if q.startswith("select * from users where lower(email) ="):
            target = p[0].lower()
            for row in self.rows.values():
                if row["email"].lower() == target:
                    return dict(row)
            return None
        if q.startswith("select count(*) as n from users where role = 'admin'"):
            n = sum(1 for r in self.rows.values() if r["role"] == "admin" and not r["disabled"])
            return {"n": n}
        if q.startswith("select count(*) as n from users"):
            return {"n": len(self.rows)}
        if q.startswith("select id from users where role = 'admin'"):
            admins = sorted(
                (r for r in self.rows.values() if r["role"] == "admin" and not r["disabled"]),
                key=lambda r: r["created_at"],
            )
            return {"id": admins[0]["id"]} if admins else None
        if "select token_version from users where id =" in q:
            row = self.rows.get(str(p[0]))
            if not row:
                return None
            return {"token_version": int(row.get("token_version") or 1)}
        if q.startswith("select allows_shared from users where id ="):
            row = self.rows.get(str(p[0]))
            if not row:
                return None
            return {"allows_shared": row.get("allows_shared", True)}
        if "select value from app_settings where key =" in q:
            key = str(p[0])
            if key not in self.settings:
                return None
            return {"value": self.settings[key]}
        if (
            "update users set token_version = token_version + 1" in q
            and "returning token_version" in q
        ):
            uid = str(p[0])
            row = self.rows.get(uid)
            if not row:
                return None
            row["token_version"] = int(row.get("token_version") or 1) + 1
            return {"token_version": row["token_version"]}

        if "select * from auth_sessions where id =" in q and len(p) == 2:
            sid, uid = str(p[0]), str(p[1])
            srow = self.auth_sessions.get(sid)
            if not srow or srow["user_id"] != uid:
                return None
            return dict(srow)

        # LUM-896: rotate_refresh consumes the presented row inside its transaction.
        if (
            "update auth_sessions set revoked_at" in q
            and "where id =" in q
            and "revoked_at is null returning id" in q
        ):
            srow = self.auth_sessions.get(str(p[0]))
            if not srow or srow["revoked_at"] is not None:
                return None
            srow["revoked_at"] = datetime.now(timezone.utc)
            return {"id": srow["id"]}

        if "select * from auth_sessions where id =" in q and len(p) == 1:
            sid = str(p[0])
            srow = self.auth_sessions.get(sid)
            if not srow:
                return None
            return dict(srow)

        if is_family_state_query(q):
            self.sid_revoked_lookup_calls += 1
            return family_state_row(self.auth_sessions, p)

        return None

    def fetch_all(self, query: str, params: tuple | None = None) -> list[dict]:
        q = " ".join(query.split()).lower()
        self.stmt_log.append(q)
        p = params or ()
        if q.startswith("select * from users order by created_at"):
            return sorted((dict(r) for r in self.rows.values()), key=lambda r: r["created_at"])

        if (
            "select * from auth_sessions" in q
            and "where user_id =" in q
            and "revoked_at is null" in q
        ):
            uid = str(p[0])
            rows = [
                dict(srow)
                for srow in self.auth_sessions.values()
                if str(srow["user_id"]) == uid and srow["revoked_at"] is None
            ]
            rows.sort(key=lambda r: r["created_at"], reverse=True)
            return rows[:100]

        if q.startswith("delete from webpush_subscriptions where user_id = %s returning id"):
            uid = str(p[0])
            gone = [i for i, row in self.webpush_subscriptions.items() if row["user_id"] == uid]
            for i in gone:
                del self.webpush_subscriptions[i]
            return [{"id": i} for i in gone]

        if q.startswith("select id from auth_sessions where user_id ="):
            uid = str(p[0])
            return [
                {"id": sid} for sid, srow in self.auth_sessions.items() if srow["user_id"] == uid
            ]

        now = datetime.now(timezone.utc)
        if "update auth_sessions set revoked_at" in q and "where user_id" in q and "returning" in q:
            uid = str(p[0])
            out = []
            for srow in list(self.auth_sessions.values()):
                if srow["user_id"] != uid:
                    continue
                if srow["revoked_at"] is None:
                    srow["revoked_at"] = now
                    out.append(dict(srow))
            return out
        if (
            "update auth_sessions set revoked_at" in q
            and "where family_id" in q
            and "returning" in q
        ):
            fid = str(p[0])
            out = []
            for srow in list(self.auth_sessions.values()):
                if srow["family_id"] != fid:
                    continue
                if srow["revoked_at"] is None:
                    srow["revoked_at"] = now
                    out.append(dict(srow))
            return out
        if "update mcp_tokens set revoked_at" in q and "returning" in q:
            uid = str(p[0])
            out = []
            for tok in self.mcp_tokens.values():
                if tok["user_id"] == uid and tok.get("revoked_at") is None:
                    tok["revoked_at"] = now
                    out.append(dict(tok))
            return out
        if q.startswith("update speaker_tokens set revoked_at") and "returning" in q:
            by, maker = p
            out = []
            for tok in self.speaker_tokens.values():
                if tok["created_by"] == str(maker) and tok["revoked_at"] is None:
                    tok.update(revoked_at=now, revoked_by=by)
                    out.append({"id": tok["id"], "label": tok["label"]})
            return out
        if "update user_invites set revoked_at" in q and "where created_by" in q:
            out = []
            for inv in self.invites.values():
                if (
                    inv["created_by"] == str(p[0])
                    and inv.get("used_at") is None
                    and inv.get("revoked_at") is None
                ):
                    inv["revoked_at"] = now
                    out.append({"id": inv["id"]})
            return out

        return []

    def close(self) -> None:
        pass

    def isolated_transaction(self):
        """Yield ``self`` as the bound handle (LUM-65).

        The real adapter runs this on a dedicated connection so a request path
        or scheduler job never touches the process-wide one. A fake has no
        connections, so what it can honestly model is the *shape* — callers
        write through the yielded handle — and nothing more.

        Read that limitation plainly: this fake cannot fail the way production
        failed. Every LUM-65 P0 lived in the gap between a no-op fake
        transaction and a real shared connection, so the behaviour is proved in
        ``tests/integration/test_postgres_store_concurrency_live.py`` against a
        real Postgres, and deliberately not asserted here.
        """
        from contextlib import contextmanager

        @contextmanager
        def _yield_self():
            yield self

        return _yield_self()

    def transaction(self):
        # Plan ``mcp_token_user_map`` D7 made ``services.users.set_disabled``
        # wrap the user UPDATE + ``mcp_tokens.cascade_revoke_for_user`` in a
        # ``ms.transaction()`` block so partial failures cannot leave a
        # disabled user with live MCP bearers. The fake doesn't model
        # rollback (every ``execute`` mutation lands in ``self.rows``
        # immediately), so the transaction is a no-op CM. The cascade
        # ``UPDATE mcp_tokens … RETURNING *`` falls through to the default
        # ``fetch_all → []`` branch, which is the correct shape (no MCP
        # tokens exist in this fake's universe).
        from contextlib import contextmanager

        @contextmanager
        def _noop():
            yield

        return _noop()


@pytest.fixture
def users_store(monkeypatch):
    import config as _config
    from services import auth_sessions as _asn

    _asn.invalidate_instance_salt_cache_for_tests()
    store = FakeUsersStore()
    _config._instances["metadata_store"] = store
    yield store
    _config._instances.pop("metadata_store", None)
    _asn.invalidate_instance_salt_cache_for_tests()


@pytest.fixture
def auth_env(monkeypatch):
    """Family-LAN mode with deterministic secrets and short TTLs."""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-access-secret-do-not-use-in-prod")
    monkeypatch.setenv("LUMOGIS_JWT_REFRESH_SECRET", "test-refresh-secret-do-not-use-in-prod")
    monkeypatch.setenv("ACCESS_TOKEN_TTL_SECONDS", "900")
    monkeypatch.setenv("REFRESH_TOKEN_TTL_SECONDS", "3600")
    monkeypatch.setenv("LUMOGIS_REFRESH_COOKIE_SECURE", "false")
    # Real (deterministic) Fernet key so `_enforce_auth_consistency`'s
    # post-AUTH_SECRET LUMOGIS_CREDENTIAL_KEY[S] gate passes for every
    # AUTH_ENABLED=true test in this file. The placeholder-refusal
    # tests below override this with monkeypatch on a per-test basis.
    # Generated once with `Fernet.generate_key().decode()` and pinned;
    # the value is not security-sensitive (test-only).
    monkeypatch.setenv(
        "LUMOGIS_CREDENTIAL_KEY",
        "OlGLYckGIbBSt54y8XVmgb441LgKJWvvYoHnpQ_cv9A=",
    )
    yield
    # Reset rate limit state between tests so the per-IP bucket from one
    # test doesn't bleed into the next.
    from routes.auth import _reset_rate_limit_for_tests

    _reset_rate_limit_for_tests()


@pytest.fixture
def dev_env(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    yield


# ---------------------------------------------------------------------------
# Unit: UserContext / role / JWT round-trip
# ---------------------------------------------------------------------------


def test_user_context_default_is_admin_in_dev_mode(dev_env):
    import auth

    ctx = auth.UserContext()
    assert ctx.user_id == "default"
    assert ctx.role == "admin"
    assert ctx.is_authenticated is False


def test_mint_and_verify_access_token_round_trip(auth_env):
    import auth

    token = auth.mint_access_token("user-abc", "admin")
    payload = auth.verify_token(token)
    assert payload is not None
    assert payload["sub"] == "user-abc"
    assert payload["role"] == "admin"
    assert payload["exp"] > payload["iat"]
    assert "sid" not in payload and "tv" not in payload

    tok2 = auth.mint_access_token(
        "user-abc",
        "admin",
        session_id="s1",
        token_version=2,
    )
    p2 = auth.verify_token(tok2)
    assert p2 is not None and p2["sid"] == "s1" and p2["tv"] == 2


def test_mint_access_token_rejects_partial_session_claims(auth_env):
    import auth

    with pytest.raises(ValueError, match="together"):
        auth.mint_access_token("user-abc", "admin", session_id="s1")
    with pytest.raises(ValueError, match="together"):
        auth.mint_access_token("user-abc", "admin", token_version=1)


def test_mint_and_verify_refresh_token_round_trip(auth_env):
    import auth

    jti = uuid.uuid4().hex
    token = auth.mint_refresh_token("user-abc", jti)
    payload = auth.verify_refresh_token(token)
    assert payload is not None
    assert payload["sub"] == "user-abc"
    assert payload["jti"] == jti


def test_verify_token_returns_none_on_bad_signature(auth_env, monkeypatch):
    import auth

    token = auth.mint_access_token("user-abc", "admin")
    monkeypatch.setenv("AUTH_SECRET", "different-secret")
    assert auth.verify_token(token) is None


def test_invalid_role_in_jwt_returns_401(auth_env, users_store):
    import jwt

    bad = jwt.encode(
        {
            "typ": "access",
            "sub": "alice",
            "role": "superuser",
            "iat": 0,
            "exp": int(time.time()) + 60,
        },
        os.environ["AUTH_SECRET"],
        algorithm="HS256",
    )
    with _client_with_admin(users_store) as client:
        resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {bad}"})
    assert resp.status_code == 401


def test_missing_role_claim_defaults_to_user(auth_env, users_store):
    """Legacy access tokens without a ``role`` claim must be honoured as ``user``."""
    import jwt
    import services.users as users_svc

    user = users_svc.create_user("alice@home.lan", "verylongpassword12", "user")
    legacy = jwt.encode(
        {"typ": "access", "sub": user.id, "iat": 0, "exp": int(time.time()) + 60},
        os.environ["AUTH_SECRET"],
        algorithm="HS256",
    )
    import main

    with TestClient(main.app) as client:
        resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {legacy}"})
    assert resp.status_code == 200
    assert resp.json()["role"] == "user"


# ---------------------------------------------------------------------------
# Unit: services.users
# ---------------------------------------------------------------------------


def test_create_user_password_hash_round_trip(users_store):
    import services.users as users_svc

    u = users_svc.create_user("alice@home.lan", "verylongpassword12", "user")
    assert u.email == "alice@home.lan"
    assert u.role == "user"
    assert u.password_hash.startswith("$argon2")

    found = users_svc.verify_credentials("alice@home.lan", "verylongpassword12")
    assert found is not None and found.id == u.id

    assert users_svc.verify_credentials("alice@home.lan", "wrongpassword") is None


def test_create_user_duplicate_email_raises(users_store):
    import services.users as users_svc

    users_svc.create_user("bob@home.lan", "verylongpassword12", "user")
    with pytest.raises(ValueError):
        users_svc.create_user("bob@home.lan", "anotherlongpassword", "user")


def test_count_users_and_count_admins(users_store):
    import services.users as users_svc

    assert users_svc.count_users() == 0
    users_svc.create_user("a@home.lan", "verylongpassword12", "admin")
    users_svc.create_user("u@home.lan", "verylongpassword12", "user")
    assert users_svc.count_users() == 2
    assert users_svc.count_admins() == 1


def test_set_disabled_revokes_sessions_and_bumps_token_version(users_store, auth_env):
    import services.users as users_svc
    from auth import mint_refresh_token

    from services import auth_sessions as asn_svc

    u = users_svc.create_user("alice@home.lan", "verylongpassword12", "admin")
    asn_svc.ensure_instance_salt()
    session_id = uuid.uuid4().hex
    jwt = mint_refresh_token(u.id, session_id)
    asn_svc.insert_login_session(
        session_id=session_id,
        user_id=u.id,
        refresh_jwt=jwt,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=3600),
        device_label="Test · 20990101-0000",
        ip_hash="0" * 64,
        ua_hash="1" * 64,
    )
    assert len(asn_svc.list_active_sessions_for_user(u.id)) == 1

    users_svc.set_disabled(u.id, True)

    refreshed = users_svc.get_user_by_id(u.id)
    assert refreshed is not None and refreshed.disabled is True
    assert int(refreshed.token_version) == 2
    assert asn_svc.list_active_sessions_for_user(u.id) == []


def test_verify_credentials_disabled_user_returns_none(users_store):
    import services.users as users_svc

    u = users_svc.create_user("alice@home.lan", "verylongpassword12", "user")
    users_svc.set_disabled(u.id, True)
    assert users_svc.verify_credentials("alice@home.lan", "verylongpassword12") is None


def test_bootstrap_if_empty_creates_admin_when_env_set(users_store, monkeypatch):
    import services.users as users_svc

    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", "verylongpassword12")
    admin = users_svc.bootstrap_if_empty()
    assert admin is not None and admin.role == "admin"
    assert users_svc.count_users() == 1


def test_bootstrap_if_empty_noop_when_users_exist(users_store, monkeypatch):
    import services.users as users_svc

    users_svc.create_user("existing@home.lan", "verylongpassword12", "admin")
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", "verylongpassword12")
    assert users_svc.bootstrap_if_empty() is None
    assert users_svc.count_users() == 1


def test_bootstrap_if_empty_refuses_short_password(users_store, monkeypatch):
    import services.users as users_svc

    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", "short")
    assert users_svc.bootstrap_if_empty() is None
    assert users_svc.count_users() == 0


def test_b2_bootstrap_if_empty_with_no_env_and_auth_on_logs_info_not_critical(
    users_store, auth_env, monkeypatch, caplog
):
    """LUM-981: nothing is wrong, the first visitor creates the admin."""
    import logging

    import services.users as users_svc

    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD_FILE", raising=False)
    with caplog.at_level(logging.INFO, logger="services.users"):
        assert users_svc.bootstrap_if_empty() is None
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert "wait for the first visitor" in caplog.text


def test_b2_a_half_set_bootstrap_env_still_logs_critical(
    users_store, auth_env, monkeypatch, caplog
):
    """An email without a password is a misconfiguration, not "waiting for setup"."""
    import logging

    import services.users as users_svc

    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD_FILE", raising=False)
    with caplog.at_level(logging.INFO, logger="services.users"):
        assert users_svc.bootstrap_if_empty() is None
    assert [r for r in caplog.records if r.levelno == logging.CRITICAL]


def test_b2_bootstrap_if_empty_with_no_env_and_auth_off_stays_critical(
    users_store, dev_env, monkeypatch, caplog
):
    import logging

    import services.users as users_svc

    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD_FILE", raising=False)
    with caplog.at_level(logging.INFO, logger="services.users"):
        assert users_svc.bootstrap_if_empty() is None
    assert [r for r in caplog.records if r.levelno == logging.CRITICAL]


def test_bootstrap_if_empty_refuses_reserved_tld_email(users_store, monkeypatch):
    import services.users as users_svc

    monkeypatch.setenv(
        "LUMOGIS_BOOTSTRAP_ADMIN_EMAIL",
        "ci-web-e2e-smoke@github-actions.lumogis.test",
    )
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", "verylongpassword12")
    assert users_svc.bootstrap_if_empty() is None
    assert users_svc.count_users() == 0


# ── LUM-548: bootstrap-admin password via 0600 temp-file (_FILE transport) ──


def _set_pw_file(tmp_path, monkeypatch, contents, *, mode=0o600):
    """Write a 0600 password file, point _FILE at it, clear the raw env var."""
    import os

    pw_file = tmp_path / "bootstrap-admin-pw"
    pw_file.write_text(contents, encoding="utf-8")
    os.chmod(pw_file, mode)
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD_FILE", str(pw_file))
    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    return pw_file


def test_bootstrap_reads_password_from_file_and_unlinks(users_store, monkeypatch, tmp_path):
    import services.users as users_svc

    pw_file = _set_pw_file(tmp_path, monkeypatch, "verylongpassword12")
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    admin = users_svc.bootstrap_if_empty()
    assert admin is not None and admin.role == "admin"
    assert users_svc.count_users() == 1
    # Read-and-unlink: the file must be gone after a successful read.
    assert not pw_file.exists()


def test_bootstrap_file_takes_precedence_over_env(users_store, monkeypatch, tmp_path):
    import services.users as users_svc

    # _FILE and the raw env var hold DIFFERENT passwords.
    _set_pw_file(tmp_path, monkeypatch, "filepassword1234")
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", "envpassword12345")
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    admin = users_svc.bootstrap_if_empty()
    assert admin is not None
    # The FILE value was stored, not the env value (precedence proven via the
    # store's own credential check — no HTTP client needed).
    assert users_svc.verify_credentials("admin@home.lan", "filepassword1234") is not None
    assert users_svc.verify_credentials("admin@home.lan", "envpassword12345") is None


def test_bootstrap_falls_back_to_env_when_file_unset(users_store, monkeypatch):
    import services.users as users_svc

    # No _FILE → Docker/CI raw-env path (no-regression).
    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD_FILE", raising=False)
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", "verylongpassword12")
    admin = users_svc.bootstrap_if_empty()
    assert admin is not None and admin.role == "admin"


def test_bootstrap_password_read_verbatim_no_trim(users_store, monkeypatch, tmp_path):
    import services.users as users_svc

    # A trailing space is a valid password character — it must NOT be trimmed.
    _set_pw_file(tmp_path, monkeypatch, "trailingspace12 ")
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    assert users_svc.bootstrap_if_empty() is not None
    assert users_svc.verify_credentials("admin@home.lan", "trailingspace12 ") is not None
    # The trimmed variant must NOT authenticate (proves verbatim storage).
    assert users_svc.verify_credentials("admin@home.lan", "trailingspace12") is None


def test_bootstrap_file_symlink_is_refused(users_store, monkeypatch, tmp_path):
    import services.users as users_svc

    # _FILE points at a SYMLINK to a valid password; raw env UNSET.
    target = tmp_path / "secret"
    target.write_text("verylongpassword12", encoding="utf-8")
    link = tmp_path / "pw-link"
    link.symlink_to(target)
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD_FILE", str(link))
    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    # O_NOFOLLOW refuses the symlink → no password → no admin created.
    assert users_svc.bootstrap_if_empty() is None
    assert users_svc.count_users() == 0
    # The symlink target must NOT have been read or unlinked.
    assert target.exists()


def test_bootstrap_guard_fail_falls_through_to_env(users_store, monkeypatch, tmp_path):
    import services.users as users_svc

    # _FILE is a symlink (guard fires) AND the raw env var IS set: the helper
    # must fall through to the env value, not silently return "".
    target = tmp_path / "secret"
    target.write_text("ignoredfilepw123", encoding="utf-8")
    link = tmp_path / "pw-link"
    link.symlink_to(target)
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD_FILE", str(link))
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", "envfallback12345")
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    admin = users_svc.bootstrap_if_empty()
    assert admin is not None
    # The ENV value was used (fall-through), not the symlinked file value.
    assert users_svc.verify_credentials("admin@home.lan", "envfallback12345") is not None
    assert target.exists()


def test_bootstrap_short_password_via_file_refused(users_store, monkeypatch, tmp_path):
    import services.users as users_svc

    # File-sourced passwords are validated identically to env-sourced ones.
    _set_pw_file(tmp_path, monkeypatch, "short")
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    assert users_svc.bootstrap_if_empty() is None
    assert users_svc.count_users() == 0


def test_bootstrap_file_missing_falls_back_to_env(users_store, monkeypatch, tmp_path):
    import services.users as users_svc

    # _FILE points at a nonexistent path, raw env unset → no creds → None.
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD_FILE", str(tmp_path / "does-not-exist"))
    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    assert users_svc.bootstrap_if_empty() is None
    assert users_svc.count_users() == 0


def test_bootstrap_file_missing_but_env_set_uses_env(users_store, monkeypatch, tmp_path):
    import services.users as users_svc

    # _FILE points at a nonexistent path (ENOENT) AND raw env IS set → the open
    # fails, the helper falls through to the env value (not "").
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD_FILE", str(tmp_path / "does-not-exist"))
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD", "envwhenfilegone1")
    monkeypatch.setenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "admin@home.lan")
    admin = users_svc.bootstrap_if_empty()
    assert admin is not None
    assert users_svc.verify_credentials("admin@home.lan", "envwhenfilegone1") is not None


def test_create_user_rejects_reserved_tld_email(users_store):
    import services.users as users_svc

    with pytest.raises(ValueError, match="email must satisfy Lumogis auth validation"):
        users_svc.create_user(
            "ci-web-e2e-smoke@github-actions.lumogis.test",
            "verylongpassword12",
            "admin",
        )
    assert users_svc.count_users() == 0


# ---------------------------------------------------------------------------
# Unit: lifespan refusal gates
# ---------------------------------------------------------------------------


@pytest.fixture
def no_skip_consistency(monkeypatch):
    """Disable the conftest-wide test escape hatch so we can assert the gate."""
    monkeypatch.setenv(
        "_LUMOGIS_TEST_SKIP_AUTH_CONSISTENCY_DO_NOT_SET_IN_PRODUCTION",
        "false",
    )


def test_enforce_auth_consistency_refuses_dev_mode_with_multiple_users(
    users_store, dev_env, no_skip_consistency
):
    import main
    import services.users as users_svc

    users_svc.create_user("a@home.lan", "verylongpassword12", "admin")
    users_svc.create_user("b@home.lan", "verylongpassword12", "user")
    with pytest.raises(RuntimeError, match="AUTH_ENABLED=false"):
        main._enforce_auth_consistency()


@pytest.fixture
def boot_state(monkeypatch):
    """Force the setup boot state the gate sees (G-tests), with no users."""
    import services.instance_setup as setup
    import services.users as users_svc

    monkeypatch.setattr(users_svc, "count_users", lambda: 0)

    def force(state):
        monkeypatch.setattr(setup, "evaluate_boot_state", lambda: state)

    yield force
    setup._reset_for_tests()


def test_enforce_auth_consistency_opens_setup_on_empty_install(
    users_store, auth_env, no_skip_consistency, boot_state
):
    """G1 (LUM-981): sign-in on, no users, no bootstrap env is no longer a refusal."""
    import main
    from services.instance_setup import BootState

    boot_state(BootState.OPEN)
    main._enforce_auth_consistency()  # no raise


@pytest.mark.parametrize(
    ("state_name", "message"),
    [
        (
            "BLOCKED_NO_MIGRATION",
            "The instance_setup table is missing: database "
            "migration 085 did not apply. Check the migration lines above, fix the "
            "cause, and restart.",
        ),
        (
            "BLOCKED_SETUP_DONE_NO_USERS",
            "Setup was completed on this install, but no user account remains. Set "
            "LUMOGIS_BOOTSTRAP_ADMIN_EMAIL and LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD in "
            ".env to create a new admin, then restart.",
        ),
    ],
)
def test_enforce_auth_consistency_refuses_blocked_setup_states(
    users_store, auth_env, no_skip_consistency, boot_state, state_name, message
):
    """G2: a missing migration and a completed-but-empty install each refuse, exactly."""
    import main
    from services.instance_setup import BootState

    boot_state(BootState[state_name])
    with pytest.raises(RuntimeError) as exc:
        main._enforce_auth_consistency()
    assert str(exc.value) == message


def test_enforce_auth_consistency_refuses_when_bootstrap_env_set_but_no_user(
    users_store, auth_env, no_skip_consistency, boot_state
):
    """G3: the bootstrap env was set and produced no user; the message is today's, minus
    the "set AUTH_ENABLED=false" clause (Lumogis Web does not work with sign-in off)."""
    import main
    from services.instance_setup import BootState

    boot_state(BootState.BLOCKED_BOOTSTRAP_FAILED)
    with pytest.raises(RuntimeError, match="The users table is empty") as exc:
        main._enforce_auth_consistency()
    assert "LUMOGIS_BOOTSTRAP_ADMIN_EMAIL" in str(exc.value)
    assert "AUTH_ENABLED=false" not in str(exc.value)


def test_enforce_auth_consistency_evaluates_setup_state_for_a_populated_install(
    users_store, auth_env, no_skip_consistency, monkeypatch
):
    """With users present the gate still sets the setup state (NOT_APPLICABLE)."""
    import main
    import services.instance_setup as setup
    import services.users as users_svc

    users_svc.create_user("a@home.lan", "verylongpassword12", "admin")
    setup._reset_for_tests(setup.BootState.OPEN)
    main._enforce_auth_consistency()
    assert setup.is_open() is False


def test_enforce_auth_consistency_passes_dev_mode_one_user(
    users_store, dev_env, no_skip_consistency
):
    import main
    import services.users as users_svc

    users_svc.create_user("a@home.lan", "verylongpassword12", "admin")
    main._enforce_auth_consistency()


def test_enforce_auth_consistency_passes_true_mode_with_admin(
    users_store, auth_env, no_skip_consistency
):
    import main
    import services.users as users_svc

    users_svc.create_user("a@home.lan", "verylongpassword12", "admin")
    main._enforce_auth_consistency()


# --- LUM-885: refresh-secret boot gate -------------------------------------


def _seed_admin_and_gate(users_store):
    import main
    import services.users as users_svc

    users_svc.create_user("a@home.lan", "verylongpassword12", "admin")
    main._enforce_auth_consistency()


def test_enforce_auth_consistency_refuses_missing_refresh_secret(
    users_store, auth_env, no_skip_consistency, monkeypatch
):
    monkeypatch.delenv("LUMOGIS_JWT_REFRESH_SECRET", raising=False)
    monkeypatch.delenv("JWT_REFRESH_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="refresh secret"):
        _seed_admin_and_gate(users_store)


@pytest.mark.parametrize("placeholder", ["change-me-in-production", "__GENERATE_ME__"])
@pytest.mark.parametrize("var", ["LUMOGIS_JWT_REFRESH_SECRET", "JWT_REFRESH_SECRET"])
def test_enforce_auth_consistency_refuses_placeholder_refresh_secret(
    users_store, auth_env, no_skip_consistency, monkeypatch, placeholder, var
):
    monkeypatch.delenv("LUMOGIS_JWT_REFRESH_SECRET", raising=False)
    monkeypatch.delenv("JWT_REFRESH_SECRET", raising=False)
    monkeypatch.setenv(var, placeholder)
    with pytest.raises(RuntimeError, match=var):
        _seed_admin_and_gate(users_store)


def test_enforce_auth_consistency_refuses_refresh_secret_equal_to_auth_secret(
    users_store, auth_env, no_skip_consistency, monkeypatch
):
    shared = "shared-secret-value-that-must-not-leak-into-the-message"
    monkeypatch.setenv("AUTH_SECRET", shared)
    monkeypatch.setenv("LUMOGIS_JWT_REFRESH_SECRET", shared)
    with pytest.raises(RuntimeError, match="equals AUTH_SECRET") as exc:
        _seed_admin_and_gate(users_store)
    assert shared not in str(exc.value)


def test_enforce_auth_consistency_placeholder_message_holds_no_secret(
    users_store, auth_env, no_skip_consistency, monkeypatch
):
    monkeypatch.setenv("LUMOGIS_JWT_REFRESH_SECRET", "change-me-in-production")
    with pytest.raises(RuntimeError) as exc:
        _seed_admin_and_gate(users_store)
    assert "test-access-secret-do-not-use-in-prod" not in str(exc.value)


def test_enforce_auth_consistency_passes_distinct_refresh_secret(
    users_store, auth_env, no_skip_consistency
):
    _seed_admin_and_gate(users_store)


def test_auth_off_ignores_refresh_secret(users_store, dev_env, no_skip_consistency, monkeypatch):
    monkeypatch.delenv("LUMOGIS_JWT_REFRESH_SECRET", raising=False)
    monkeypatch.delenv("JWT_REFRESH_SECRET", raising=False)
    _seed_admin_and_gate(users_store)


# ---------------------------------------------------------------------------
# Unit: non-loopback exposure guard (LUM-473 Chunk A)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host,expected",
    [
        ("127.0.0.1", True),
        ("127.0.0.5", True),
        ("::1", True),
        ("localhost", True),
        ("", True),  # unset → launcher defaults to loopback
        ("0.0.0.0", False),
        ("192.168.1.10", False),  # private LAN IP must count as exposed
        ("10.0.0.4", False),
        ("169.254.1.1", False),  # link-local
        ("203.0.113.7", False),  # public
        ("myhost", False),  # single-label hostname → cannot prove loopback → fail safe
        ("server.lan", False),
        ("::ffff:192.168.1.10", False),  # IPv4-mapped private must classify by v4
        ("::ffff:127.0.0.1", True),  # IPv4-mapped loopback must de-map to loopback
    ],
)
def test_bind_host_is_loopback_classification(host, expected):
    import main

    assert main._bind_host_is_loopback(host) is expected


def test_enforce_auth_consistency_refuses_nonloopback_bind_auth_off(dev_env, monkeypatch):
    """0.0.0.0 + AUTH_ENABLED=false → refuse to boot (the core LUM-473 invariant)."""
    import main

    monkeypatch.setenv("LUMOGIS_BIND_HOST", "0.0.0.0")
    with pytest.raises(RuntimeError, match="non-loopback"):
        main._enforce_auth_consistency()


def test_enforce_auth_consistency_refuses_private_ip_bind_auth_off(dev_env, monkeypatch):
    """A private LAN IP is still 'exposed' and must mandate auth."""
    import main

    monkeypatch.setenv("LUMOGIS_BIND_HOST", "192.168.1.10")
    with pytest.raises(RuntimeError, match="non-loopback"):
        main._enforce_auth_consistency()


def test_enforce_auth_consistency_loopback_bind_auth_off_boots(dev_env, monkeypatch):
    """Loopback bind + AUTH_ENABLED=false → no raise from the guard."""
    import main

    monkeypatch.setenv("LUMOGIS_BIND_HOST", "127.0.0.1")
    # The conftest autouse escape hatch lets this return before the users gate.
    main._enforce_auth_consistency()


def test_enforce_auth_consistency_bind_host_unset_auth_off_boots(dev_env, monkeypatch):
    """No-regression: LUMOGIS_BIND_HOST unset (Docker case) + auth off → boots."""
    import main

    monkeypatch.delenv("LUMOGIS_BIND_HOST", raising=False)
    main._enforce_auth_consistency()


def test_enforce_auth_consistency_nonloopback_bind_auth_on_passes_guard(auth_env, monkeypatch):
    """0.0.0.0 + AUTH_ENABLED=true → the guard does not raise (auth satisfies it).

    Isolates the guard: the conftest escape hatch returns before the users-table
    gate, so this exercises only the bind/auth combination.
    """
    import main

    monkeypatch.setenv("LUMOGIS_BIND_HOST", "0.0.0.0")
    main._enforce_auth_consistency()


def test_exposure_guard_fires_even_with_test_skip_set(dev_env, monkeypatch):
    """The exposure guard MUST run before the test escape hatch (security invariant).

    Pins the ordering (LUM-473 review R2 P3): even with the consistency-skip env set
    to 'true', a non-loopback bind + AUTH_ENABLED=false must still refuse to boot. If
    a refactor ever moved the guard after the skip check, this fails cleanly as a
    security regression instead of silently bypassing.
    """
    import main

    monkeypatch.setenv("_LUMOGIS_TEST_SKIP_AUTH_CONSISTENCY_DO_NOT_SET_IN_PRODUCTION", "true")
    monkeypatch.setenv("LUMOGIS_BIND_HOST", "0.0.0.0")
    with pytest.raises(RuntimeError, match="non-loopback"):
        main._enforce_auth_consistency()


@pytest.mark.parametrize(
    "secret_value",
    ["", "   ", "change-me-in-production", "__GENERATE_ME__"],
)
def test_enforce_auth_consistency_refuses_placeholder_auth_secret(
    users_store, auth_env, no_skip_consistency, monkeypatch, secret_value
):
    """AUTH_ENABLED=true + placeholder/empty AUTH_SECRET → refuse to boot.

    Post-/verify-plan hardening: tokens minted with `change-me-in-production`
    would be trivially forgeable across every Lumogis install on the planet.
    The lifespan gate must catch this *before* uvicorn starts serving traffic
    even if the operator has otherwise seeded a real admin user.
    """
    import main
    import services.users as users_svc

    users_svc.create_user("admin@home.lan", "verylongpassword12", "admin")
    monkeypatch.setenv("AUTH_SECRET", secret_value)
    with pytest.raises(RuntimeError, match="AUTH_SECRET"):
        main._enforce_auth_consistency()


def test_enforce_auth_consistency_accepts_real_auth_secret(
    users_store, auth_env, no_skip_consistency
):
    """Same setup as above but with a real-looking secret → boots cleanly.

    `auth_env` already sets AUTH_SECRET to a non-placeholder value; this test
    pins that contract so a future change to `auth_env` cannot silently make
    the placeholder-refusal test above pass for the wrong reason.
    """
    import main
    import services.users as users_svc

    users_svc.create_user("admin@home.lan", "verylongpassword12", "admin")
    main._enforce_auth_consistency()


def test_enforce_auth_consistency_ignores_auth_secret_in_dev_mode(
    users_store, dev_env, no_skip_consistency, monkeypatch
):
    """AUTH_ENABLED=false → AUTH_SECRET is not consulted (no JWTs are minted)."""
    import main
    import services.users as users_svc

    users_svc.create_user("solo@home.lan", "verylongpassword12", "admin")
    monkeypatch.setenv("AUTH_SECRET", "change-me-in-production")
    main._enforce_auth_consistency()


# ---------------------------------------------------------------------------
# Unit: lifespan refusal gate — LUMOGIS_CREDENTIAL_KEY[S]
#
# Mirrors the AUTH_SECRET block above. Validates that
# `_enforce_auth_consistency()` refuses to boot when the per-user connector
# credential subsystem has no usable Fernet key under AUTH_ENABLED=true,
# and is silent in dev mode. See per_user_connector_credentials.plan.md
# §Modified files → main.py.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key_value",
    ["", "   ", "change-me-in-production", "__GENERATE_ME__"],
)
def test_enforce_auth_consistency_refuses_placeholder_credential_key(
    users_store, auth_env, no_skip_consistency, monkeypatch, key_value
):
    """AUTH_ENABLED=true + placeholder/empty LUMOGIS_CREDENTIAL_KEY[S] → refuse to boot.

    Per-user connector credentials sealed with a placeholder key would either
    be unrecoverable (decrypt fails on first GET because the placeholder
    isn't a valid Fernet key) or — worse — would all be encrypted with the
    SAME widely-known string across every Lumogis install. The lifespan gate
    must catch this before uvicorn starts serving traffic.
    """
    import main
    import services.users as users_svc

    users_svc.create_user("admin@home.lan", "verylongpassword12", "admin")
    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEYS", raising=False)
    monkeypatch.setenv("LUMOGIS_CREDENTIAL_KEY", key_value)
    with pytest.raises(RuntimeError, match="LUMOGIS_CREDENTIAL_KEY"):
        main._enforce_auth_consistency()


def test_enforce_auth_consistency_refuses_when_both_credential_envs_unset(
    users_store, auth_env, no_skip_consistency, monkeypatch
):
    """Neither LUMOGIS_CREDENTIAL_KEY nor LUMOGIS_CREDENTIAL_KEYS set → refuse.

    Distinct from the placeholder-string case: this asserts the *unset* path
    (both env vars deleted) also refuses, mirroring how the entrypoint's
    `${LUMOGIS_CREDENTIAL_KEYS:-${LUMOGIS_CREDENTIAL_KEY:-}}` substitution
    falls back to empty when both are missing.
    """
    import main
    import services.users as users_svc

    users_svc.create_user("admin@home.lan", "verylongpassword12", "admin")
    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEYS", raising=False)
    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEY", raising=False)
    with pytest.raises(RuntimeError, match="LUMOGIS_CREDENTIAL_KEY"):
        main._enforce_auth_consistency()


def test_enforce_auth_consistency_accepts_keys_csv_when_single_key_unset(
    users_store, auth_env, no_skip_consistency, monkeypatch
):
    """LUMOGIS_CREDENTIAL_KEYS (CSV) honoured even when LUMOGIS_CREDENTIAL_KEY unset.

    Mirrors `_load_keys()`'s precedence rule: KEYS overrides KEY when set.
    A common rotation midpoint will have KEY unset (or stale) and KEYS
    holding the new+old pair — that must boot cleanly.
    """
    import main
    import services.users as users_svc

    users_svc.create_user("admin@home.lan", "verylongpassword12", "admin")
    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEY", raising=False)
    monkeypatch.setenv(
        "LUMOGIS_CREDENTIAL_KEYS",
        "OlGLYckGIbBSt54y8XVmgb441LgKJWvvYoHnpQ_cv9A=,OlGLYckGIbBSt54y8XVmgb441LgKJWvvYoHnpQ_cv9A=",
    )
    main._enforce_auth_consistency()


def test_enforce_auth_consistency_ignores_credential_key_in_dev_mode(
    users_store, dev_env, no_skip_consistency, monkeypatch
):
    """AUTH_ENABLED=false → LUMOGIS_CREDENTIAL_KEY[S] not consulted.

    Single-user dev installs are allowed to ship without per-user crypto
    configured at all; the credential subsystem will raise on first request
    if the operator actually tries to use it (route returns 503), but boot
    must not refuse.
    """
    import main
    import services.users as users_svc

    users_svc.create_user("solo@home.lan", "verylongpassword12", "admin")
    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEYS", raising=False)
    monkeypatch.setenv("LUMOGIS_CREDENTIAL_KEY", "change-me-in-production")
    main._enforce_auth_consistency()


def test_skip_consistency_env_var_bypasses_gate(users_store, auth_env, monkeypatch):
    """Test escape hatch must work — empty users table, AUTH_ENABLED=true,
    escape-hatch env var set → the gate is a no-op."""
    monkeypatch.setenv(
        "_LUMOGIS_TEST_SKIP_AUTH_CONSISTENCY_DO_NOT_SET_IN_PRODUCTION",
        "true",
    )
    import main

    main._enforce_auth_consistency()


@pytest.fixture(autouse=True)
def clear_sid_revocation_lru_between_tests():
    """LUM-243: bounded LRU is module-global — wipe between tests."""
    import auth as auth_mod

    auth_mod._SID_REVOCATION_CACHE._data.clear()
    yield
    auth_mod._SID_REVOCATION_CACHE._data.clear()


# ---------------------------------------------------------------------------
# Integration: /api/v1/auth/* endpoints
# ---------------------------------------------------------------------------


@contextmanager
def _client_with_admin(users_store):
    import main
    import services.users as users_svc

    if users_svc.get_user_by_email("alice@home.lan") is None:
        users_svc.create_user("alice@home.lan", "verylongpassword12", "admin")
    with TestClient(main.app) as client:
        yield client


def test_login_returns_access_token_and_sets_refresh_cookie(users_store, auth_env):
    with _client_with_admin(users_store) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]
    assert body["expires_in"] == 900
    assert body["user"]["role"] == "admin"
    cookie_jar = resp.cookies
    assert "lumogis_refresh" in cookie_jar


def test_login_bad_password_returns_401(users_store, auth_env):
    with _client_with_admin(users_store) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "wronglongpassword"},
        )
    assert resp.status_code == 401


def test_login_unknown_email_returns_401_same_shape(users_store, auth_env):
    with _client_with_admin(users_store) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "ghost@home.lan", "password": "verylongpassword12"},
        )
    assert resp.status_code == 401
    assert resp.json()["detail"] == "invalid credentials"


def test_login_disabled_user_returns_401_same_as_unknown(users_store, auth_env):
    import services.users as users_svc

    user = users_svc.create_user("alice@home.lan", "verylongpassword12", "admin")
    users_svc.set_disabled(user.id, True)
    import main

    with TestClient(main.app) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
    assert resp.status_code == 401
    assert resp.json()["detail"] == "invalid credentials"


def test_login_unknown_email_takes_at_least_argon2_floor(users_store, auth_env):
    """Timing-attack floor: unknown-email path takes within an order of
    magnitude of the known-email path. Direct service call avoids per-test
    HTTP overhead (which dominates argon2 cost on fast hosts).
    """
    import services.users as users_svc

    users_svc.create_user("alice@home.lan", "verylongpassword12", "admin")

    samples = 5

    def _time_calls(email: str, password: str) -> float:
        total = 0.0
        for _ in range(samples):
            t0 = time.monotonic()
            users_svc.verify_credentials(email, password)
            total += time.monotonic() - t0
        return total / samples

    known_avg = _time_calls("alice@home.lan", "wronglongpassword")
    unknown_avg = _time_calls("ghost@home.lan", "wronglongpassword")

    # Both paths must hit argon2; ratios within 5x are acceptable. A bug
    # that returns instantly on unknown-email shows up as ratio >> 100.
    assert unknown_avg >= 0.001, (
        f"unknown-email path is suspiciously fast ({unknown_avg * 1000:.2f} ms)"
    )
    ratio = max(known_avg, unknown_avg) / max(min(known_avg, unknown_avg), 1e-6)
    assert ratio < 5.0, (
        f"timing diverges between known/unknown email paths "
        f"(known={known_avg * 1000:.2f} ms, unknown={unknown_avg * 1000:.2f} ms, ratio={ratio:.1f})"
    )


def test_login_short_password_returns_422(users_store, auth_env):
    with _client_with_admin(users_store) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "short"},
        )
    assert resp.status_code == 422


def test_login_rate_limit_per_ip(users_store, auth_env):
    with _client_with_admin(users_store) as client:
        for _ in range(5):
            r = client.post(
                "/api/v1/auth/login",
                json={"email": "alice@home.lan", "password": "wronglongpassword"},
            )
            assert r.status_code == 401
        # Sixth attempt — bucket full.
        r = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "wronglongpassword"},
        )
        assert r.status_code == 429
        assert r.headers.get("Retry-After") == "60"


def test_login_in_dev_mode_returns_503(users_store, dev_env):
    import main

    with TestClient(main.app) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
    assert resp.status_code == 503


def test_me_in_dev_mode_returns_synthesised_admin(users_store, dev_env):
    """Lumogis Web's single-user probe (LUM-853) depends on this and on
    ``test_me_without_bearer_in_true_mode_returns_401``."""
    import main

    with TestClient(main.app) as client:
        resp = client.get("/api/v1/auth/me")
    assert resp.status_code == 200
    body = resp.json()
    assert body["role"] == "admin"
    assert body["id"] == "default"


def test_me_with_bearer_returns_user(users_store, auth_env):
    with _client_with_admin(users_store) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        token = login.json()["access_token"]
        resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["email"] == "alice@home.lan"
    assert body["role"] == "admin"


def test_me_without_bearer_in_true_mode_returns_401(users_store, auth_env):
    """Lumogis Web's single-user probe (LUM-853) depends on this and on
    ``test_me_in_dev_mode_returns_synthesised_admin``."""
    with _client_with_admin(users_store) as client:
        resp = client.get("/api/v1/auth/me")
    assert resp.status_code == 401


def test_me_with_refresh_cookie_but_no_bearer_in_true_mode_returns_401(users_store, auth_env):
    """A stale ``lumogis_refresh`` cookie rides along with Lumogis Web's unauthenticated
    single-user probe (LUM-853); the middleware reads only ``Authorization``, so the answer
    must still be 401. The probe depends on this and on
    ``test_me_in_dev_mode_returns_synthesised_admin``."""
    with _client_with_admin(users_store) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        assert login.status_code == 200, login.text
        assert client.cookies.get("lumogis_refresh")
        resp = client.get("/api/v1/auth/me")  # cookie held, no Authorization header
    assert resp.status_code == 401


def test_refresh_rotates_jti_and_evicts_old_cookie(users_store, auth_env):
    with _client_with_admin(users_store) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        first_cookie = login.cookies.get("lumogis_refresh")
        assert first_cookie

        client.cookies.clear()
        r1 = client.post(
            "/api/v1/auth/refresh",
            cookies={"lumogis_refresh": first_cookie},
            headers=_csrf_origin_headers(),
        )
        assert r1.status_code == 200, r1.text
        rotated = r1.cookies.get("lumogis_refresh")
        assert rotated and rotated != first_cookie

        # Replaying the FIRST cookie → reuse cascade for that device family → 401.
        client.cookies.clear()
        r2 = client.post(
            "/api/v1/auth/refresh",
            cookies={"lumogis_refresh": first_cookie},
            headers=_csrf_origin_headers(),
        )
        assert r2.status_code == 401


def test_refresh_with_disabled_user_returns_401(users_store, auth_env):
    import services.users as users_svc

    with _client_with_admin(users_store) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        cookie = login.cookies.get("lumogis_refresh")

        user = users_svc.get_user_by_email("alice@home.lan")
        assert user is not None
        users_svc.set_disabled(user.id, True)

        client.cookies.clear()
        resp = client.post(
            "/api/v1/auth/refresh",
            cookies={"lumogis_refresh": cookie},
            headers=_csrf_origin_headers(),
        )
    assert resp.status_code == 401


def test_refresh_without_cookie_returns_401(users_store, auth_env):
    with _client_with_admin(users_store) as client:
        resp = client.post("/api/v1/auth/refresh", headers=_csrf_origin_headers())
    assert resp.status_code == 401


def test_logout_revokes_refresh_row(users_store, auth_env):
    with _client_with_admin(users_store) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        cookie = login.cookies.get("lumogis_refresh")
        assert cookie
        client.post("/api/v1/auth/logout")

        replay = client.post(
            "/api/v1/auth/refresh",
            cookies={"lumogis_refresh": cookie},
            headers=_csrf_origin_headers(),
        )
        assert replay.status_code == 401


def test_second_login_keeps_prior_device_refresh(users_store, auth_env):
    """LUM-29: concurrent ``auth_sessions`` rows — neither login evicts the other."""
    with _client_with_admin(users_store) as client:
        first = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        first_cookie = first.cookies.get("lumogis_refresh")
        assert first_cookie

        second = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        assert second.status_code == 200
        second_cookie = second.cookies.get("lumogis_refresh")
        assert second_cookie and second_cookie != first_cookie

        client.cookies.clear()
        refresh_first = client.post(
            "/api/v1/auth/refresh",
            cookies={"lumogis_refresh": first_cookie},
            headers=_csrf_origin_headers(),
        )
        assert refresh_first.status_code == 200, refresh_first.text

        client.cookies.clear()
        refresh_second = client.post(
            "/api/v1/auth/refresh",
            cookies={"lumogis_refresh": second_cookie},
            headers=_csrf_origin_headers(),
        )
        assert refresh_second.status_code == 200, refresh_second.text


# ---------------------------------------------------------------------------
# LUM-1215 — "Keep me signed in" and the lifetime of the refresh cookie
# ---------------------------------------------------------------------------

_MONTH = 30 * 24 * 3600
_DAY = 24 * 3600


@pytest.fixture
def month_env(auth_env, monkeypatch):
    """The default refresh lifetime, so the 24 h cap of an unticked sign-in shows."""
    monkeypatch.setenv("REFRESH_TOKEN_TTL_SECONDS", str(_MONTH))


def _sign_in(client, **extra):
    client.cookies.clear()
    body = {"email": "alice@home.lan", "password": "verylongpassword12", **extra}
    return client.post("/api/v1/auth/login", json=body)


def _renew(client, token):
    client.cookies.clear()
    return client.post(
        "/api/v1/auth/refresh",
        cookies={"lumogis_refresh": token},
        headers=_csrf_origin_headers(),
    )


def _cookie(resp):
    """(refresh token, lower-cased attributes) of the response's ``Set-Cookie``."""
    pair, *attrs = [part.strip() for part in resp.headers["set-cookie"].split(";")]
    name, _, value = pair.partition("=")
    assert name == "lumogis_refresh"
    return value.strip('"'), {k.lower(): v for k, _, v in (a.partition("=") for a in attrs)}


def _claims(token):
    return jwt.decode(token, options={"verify_signature": False})


def _assert_session_only(users_store, resp):
    token, attrs = _cookie(resp)
    assert "max-age" not in attrs and "expires" not in attrs
    assert "httponly" in attrs
    assert attrs["samesite"].lower() == "strict"
    assert attrs["path"] == "/api/v1/auth"
    claims = _claims(token)
    assert claims["keep"] is False
    assert claims["exp"] - claims["iat"] == _DAY
    stored = users_store.auth_sessions[claims["jti"]]["expires_at"]
    assert abs(stored.timestamp() - claims["exp"]) < 5
    return token


def _assert_kept(resp):
    token, attrs = _cookie(resp)
    assert attrs["max-age"] == str(_MONTH)
    assert "keep" not in _claims(token)
    return token


@pytest.mark.parametrize("extra", [{}, {"keep_signed_in": True}])
def test_login_when_kept_signed_in_then_cookie_has_the_lifetime(users_store, month_env, extra):
    with _client_with_admin(users_store) as client:
        resp = _sign_in(client, **extra)
    assert resp.status_code == 200
    _assert_kept(resp)


def test_refresh_when_unticked_then_every_renewal_stays_session_only(users_store, month_env):
    with _client_with_admin(users_store) as client:
        resp = _sign_in(client, keep_signed_in=False)
        assert resp.status_code == 200
        token = _assert_session_only(users_store, resp)
        for _ in range(3):
            resp = _renew(client, token)
            assert resp.status_code == 200, resp.text
            token = _assert_session_only(users_store, resp)


def test_refresh_when_ticked_or_minted_before_the_claim_then_cookie_has_the_lifetime(
    users_store, month_env
):
    with _client_with_admin(users_store) as client:
        token = _assert_kept(_sign_in(client))
        resp = _renew(client, token)
        assert resp.status_code == 200, resp.text
        claims = _claims(_assert_kept(resp))

        # A token from before this change carries no ``keep`` claim.
        old = jwt.encode(
            {k: claims[k] for k in ("sub", "jti", "iat", "exp", "typ")},
            os.environ["LUMOGIS_JWT_REFRESH_SECRET"],
            algorithm="HS256",
        )
        import hashlib

        users_store.auth_sessions[claims["jti"]]["refresh_token_hash"] = hashlib.sha256(
            old.encode()
        ).hexdigest()
        resp = _renew(client, old)
        assert resp.status_code == 200, resp.text
        _assert_kept(resp)


def test_refresh_lifetime_when_configured_below_a_day_then_both_kinds_use_it(users_store, auth_env):
    # ``auth_env`` sets REFRESH_TOKEN_TTL_SECONDS=3600.
    with _client_with_admin(users_store) as client:
        for keep in (True, False):
            token, _ = _cookie(_sign_in(client, keep_signed_in=keep))
            assert _claims(token)["exp"] - _claims(token)["iat"] == 3600


def test_refresh_when_the_browser_replays_a_copied_token_then_both_are_signed_out(
    users_store, month_env
):
    with _client_with_admin(users_store) as client:
        copied, _ = _cookie(_sign_in(client))
        app = copied
        for _ in range(2):
            resp = _renew(client, app)
            assert resp.status_code == 200, resp.text
            app, _ = _cookie(resp)
        assert _renew(client, copied).status_code == 401
        assert _renew(client, app).status_code == 401


def test_refresh_when_two_sign_ins_alternate_then_both_keep_working(users_store, month_env):
    with _client_with_admin(users_store) as client:
        tokens = [_cookie(_sign_in(client))[0], _cookie(_sign_in(client))[0]]
        for _ in range(3):
            for i, token in enumerate(tokens):
                resp = _renew(client, token)
                assert resp.status_code == 200, resp.text
                tokens[i], _ = _cookie(resp)


@pytest.mark.parametrize("value", ["maybe", "yes", "false", 1, 0, None])
def test_login_when_keep_signed_in_is_no_boolean_then_422_and_no_cookie(
    users_store, month_env, value
):
    with _client_with_admin(users_store) as client:
        resp = _sign_in(client, keep_signed_in=value)
    assert resp.status_code == 422
    assert "set-cookie" not in resp.headers


@pytest.mark.parametrize(("age", "status"), [(_DAY - 3600, 200), (_DAY + 3600, 401)])
def test_refresh_when_unticked_token_is_a_day_old_then_refused(
    users_store, month_env, monkeypatch, age, status
):
    with _client_with_admin(users_store) as client:
        real_time = time.time
        with monkeypatch.context() as past:
            past.setattr(time, "time", lambda: real_time() - age)
            token, _ = _cookie(_sign_in(client, keep_signed_in=False))
        resp = _renew(client, token)
    assert resp.status_code == status, resp.text


# ---------------------------------------------------------------------------
# LUM-243 — per-request sid revocation lookup (TTL LRU + invalidate hooks)
# ---------------------------------------------------------------------------


def test_require_sid_revocation_revokes_single_session_keeps_other_device(
    users_store, auth_env, monkeypatch
):
    monkeypatch.setenv("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", "true")
    import auth as auth_mod

    from services import auth_sessions as asn_svc

    with _client_with_admin(users_store) as client:
        r1 = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        r2 = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        assert r1.status_code == 200 and r2.status_code == 200
        tok1 = r1.json()["access_token"]
        tok2 = r2.json()["access_token"]
        p1 = auth_mod.verify_token(tok1)
        p2 = auth_mod.verify_token(tok2)
        assert p1 and p2
        uid = str(p1["sub"])
        sid1 = str(p1["sid"])
        asn_svc.revoke_session_for_user(session_id=sid1, user_id=uid)

        denied = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok1}"})
        ok_other = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok2}"})
    assert denied.status_code == 401
    assert ok_other.status_code == 200


def test_sid_revocation_flag_off_revoked_session_access_still_ok(
    users_store, auth_env, monkeypatch
):
    monkeypatch.setenv("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", "false")
    import auth as auth_mod

    from services import auth_sessions as asn_svc

    with _client_with_admin(users_store) as client:
        r1 = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        assert r1.status_code == 200
        tok1 = r1.json()["access_token"]
        p1 = auth_mod.verify_token(tok1)
        assert p1
        asn_svc.revoke_session_for_user(session_id=str(p1["sid"]), user_id=str(p1["sub"]))
        still = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok1}"})
    assert still.status_code == 200


def test_sid_gate_skips_legacy_access_token_without_sid_claim(users_store, auth_env, monkeypatch):
    monkeypatch.setenv("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", "true")
    import auth as auth_mod

    users_store.rows["legacy-user"] = {
        "id": "legacy-user",
        "email": "legacy@home.lan",
        "password_hash": "x",
        "role": "admin",
        "disabled": False,
        "created_at": datetime.now(timezone.utc),
        "last_login_at": None,
        "token_version": 3,
    }
    tok = auth_mod.mint_access_token("legacy-user", "admin")
    payload = auth_mod.verify_token(tok)
    assert payload is not None
    assert auth_mod.jwt_revocation_failure_reason(payload) is None


@pytest.mark.parametrize("lookup", ["select token_version from users", "as family_live"])
def test_token_check_db_failure_is_503_then_retries(users_store, auth_env, monkeypatch, lookup):
    monkeypatch.setenv("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", "true")
    import auth as auth_mod

    calls = {"n": 0}
    orig_fetch = users_store.fetch_one

    def flaky_fetch(query: str, params: tuple | None = None):
        qlow = query.lower()
        if lookup in qlow and "for share" not in qlow:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("simulated db flake")
        return orig_fetch(query, params)

    monkeypatch.setattr(users_store, "fetch_one", flaky_fetch)

    with _client_with_admin(users_store) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        bearer = {"Authorization": f"Bearer {login.json()['access_token']}"}
        auth_mod.invalidate_token_version_cache(login.json()["user"]["id"])
        # Refused, but not as "signed out": a 401 would send the Web client to sign-in.
        down = client.get("/api/v1/auth/me", headers=bearer)
        assert (down.status_code, down.json()) == (503, {"error": "auth check unavailable"})
        assert client.get("/api/v1/auth/me", headers=bearer).status_code == 200


def test_rotate_refresh_fails_when_the_row_was_revoked_after_the_read(
    users_store, auth_env, monkeypatch
):
    """LUM-896: a revoke landing between the pre-read and the rotation wins.

    The pre-read is pinned to the row as it was before "log out everywhere"
    ran, which is what a revoke committing in that window looks like. Only the
    ``UPDATE … RETURNING`` inside the transaction can then refuse the refresh.
    The real-lock interleave is proved in
    ``tests/integration/test_account_state_cascade_live.py``.
    """
    import services.users as users_svc

    with _client_with_admin(users_store) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        assert login.status_code == 200
        cookie = login.cookies.get("lumogis_refresh")
        uid = users_svc.get_user_by_email("alice@home.lan").id
        (sid,) = [k for k, v in users_store.auth_sessions.items() if v["user_id"] == uid]
        stale = dict(users_store.auth_sessions[sid])

        users_svc.revoke_all_credentials(uid)
        assert users_store.auth_sessions[sid]["revoked_at"] is not None

        orig_fetch = users_store.fetch_one

        def stale_preread(query: str, params: tuple | None = None):
            if query.lower().startswith("select * from auth_sessions where id =") and params == (
                sid,
                uid,
            ):
                return dict(stale)
            return orig_fetch(query, params)

        monkeypatch.setattr(users_store, "fetch_one", stale_preread)

        client.cookies.clear()
        r = client.post(
            "/api/v1/auth/refresh",
            cookies={"lumogis_refresh": cookie},
            headers=_csrf_origin_headers(),
        )
        assert r.status_code == 401, r.text
        live = [
            v
            for v in users_store.auth_sessions.values()
            if v["user_id"] == uid and v["revoked_at"] is None
        ]
        assert live == [], "a lost race must not mint a live session"


def test_sid_revocation_ttl_zero_hits_db_each_time(users_store, auth_env, monkeypatch):
    monkeypatch.setenv("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", "true")
    monkeypatch.setenv("LUMOGIS_SID_REVOCATION_CACHE_TTL_SECONDS", "0")
    import auth as auth_mod

    with _client_with_admin(users_store) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        payload = auth_mod.verify_token(login.json()["access_token"])
        assert payload is not None

        users_store.sid_revoked_lookup_calls = 0
        auth_mod.jwt_revocation_failure_reason(payload)
        auth_mod.jwt_revocation_failure_reason(payload)
        assert users_store.sid_revoked_lookup_calls == 2


def test_sid_claim_wrong_user_sub_denied_under_sid_gate(users_store, auth_env, monkeypatch):
    monkeypatch.setenv("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", "true")
    import auth as auth_mod

    with _client_with_admin(users_store) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        payload_ok = auth_mod.verify_token(login.json()["access_token"])
        assert payload_ok is not None
        sid_alice = str(payload_ok["sid"])

        secret = os.environ["AUTH_SECRET"]
        now = int(time.time())
        crossed = jwt.encode(
            {
                "sub": "not-alices-row",
                "typ": "access",
                "role": "admin",
                "sid": sid_alice,
                "tv": 0,
                "iat": now,
                "exp": now + auth_mod.access_token_ttl_seconds(),
            },
            secret,
            algorithm="HS256",
        )
        crossed_payload = auth_mod.verify_token(crossed)
        assert crossed_payload is not None
        assert auth_mod.jwt_revocation_failure_reason(crossed_payload) == "invalid token"


def test_revoke_session_admin_invalidates_sid_same_as_user_revoke(
    users_store, auth_env, monkeypatch
):
    monkeypatch.setenv("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", "true")
    import auth as auth_mod

    from services import auth_sessions as asn_svc

    with _client_with_admin(users_store) as client:
        first = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        second = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@home.lan", "password": "verylongpassword12"},
        )
        tok2 = second.json()["access_token"]
        p2 = auth_mod.verify_token(tok2)
        assert p2 is not None
        uid = str(p2["sub"])
        sid2 = str(p2["sid"])

        asn_svc.revoke_session_admin(
            target_user_id=uid,
            session_id=sid2,
            admin_user_id=uid,
        )

        denied = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok2}"})
        first_tok = first.json()["access_token"]
        ok_first = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {first_tok}"},
        )
        assert denied.status_code == 401
        assert ok_first.status_code == 200


def test_delete_user_invalidates_sid_lru_entry(users_store, auth_env):
    import auth as auth_mod
    import services.auth_sessions as asn_svc
    import services.users as users_svc

    u = users_svc.create_user("delme@home.lan", "verylongpassword12", "admin")

    asn_svc.ensure_instance_salt()
    session_id = uuid.uuid4().hex
    jwt_rf = auth_mod.mint_refresh_token(u.id, session_id)
    asn_svc.insert_login_session(
        session_id=session_id,
        user_id=u.id,
        refresh_jwt=jwt_rf,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=3600),
        device_label="Test · delme",
        ip_hash="2" * 64,
        ua_hash="3" * 64,
    )

    auth_mod._SID_REVOCATION_CACHE.put(session_id, False)
    users_svc.delete_user(u.id)
    assert auth_mod._SID_REVOCATION_CACHE.get_fresh(session_id, 3600) is None


def test_auth_enabled_false_sid_gate_is_inert(users_store, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", "true")
    import auth as auth_mod

    payload = {"sub": "any", "sid": "sess", "tv": 1}
    assert auth_mod.jwt_revocation_failure_reason(payload) is None
