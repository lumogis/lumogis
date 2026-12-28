# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Resolution matrix for ``auth._check_mcp_bearer`` + ``mcp_server._resolve_user_id``.

Per plan ``mcp_token_user_map`` §"Unit / integration tests" §"Resolution
matrix", the canonical ``/mcp/*`` evaluation order is the load-bearing
contract of this slice. This file exercises EVERY branch in
:func:`auth._check_mcp_bearer` and pins the D8 single-verify cache that
makes :func:`mcp_server._resolve_user_id` reuse the middleware's verify
result instead of re-hitting the database.

Covered branches
----------------

* No bearer + ``AUTH_ENABLED=false``                — pass-through, resolver
                                                       falls back to ``MCP_DEFAULT_USER_ID``.
* No bearer + ``AUTH_ENABLED=true``                 — 401 ``missing mcp token``.
* ``lmcp_…`` valid + either mode                    — pass-through, resolver
                                                       returns the token's owner.
* ``lmcp_…`` invalid + either mode                  — 401, NEVER falls back to
                                                       ``MCP_AUTH_TOKEN`` or
                                                       ``MCP_DEFAULT_USER_ID``.
* ``MCP_AUTH_TOKEN`` legacy match + ``AUTH_ENABLED=false``
                                                    — pass-through, resolver →
                                                       ``MCP_DEFAULT_USER_ID``.
* ``MCP_AUTH_TOKEN`` legacy match + ``AUTH_ENABLED=true``
                                                    — 401 with the migration
                                                       hint message; NEVER
                                                       silently rescued (D6
                                                       regression pin).
* JWT bearer (multi-user) — JWT branch wins BEFORE the
  ``MCP_AUTH_TOKEN`` compare so the order isn't accidentally
  swapped (R3 critique).

The mini-app pattern mirrors ``test_phase3_1_mcp_bearer_wiring.py``: we
go through the real :func:`auth.auth_middleware` rather than calling
``_check_mcp_bearer`` directly, because the middleware is responsible
for populating the new ``_current_mcp_token_id`` / ``_current_mcp_user_id``
ContextVars (D8) and the resolver cache only works when that wiring is
exercised end-to-end.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timezone

import pytest
from auth import invalidate_session_family_cache
from fastapi import APIRouter
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from tests._auth_session_fake import family_state_row
from tests._auth_session_fake import is_family_state_query

_TEST_SECRET = "mcp-resolution-test-secret-please-32-bytes-minimum"


# ---------------------------------------------------------------------------
# In-memory store: just enough mcp_tokens surface for verify() + audit.
# ---------------------------------------------------------------------------


class _ResolutionStore:
    """Mocks the SQL surface that ``services.mcp_tokens.verify`` and
    ``services.mcp_tokens.mint`` issue.

    Deliberately minimal — ``test_mcp_tokens.py`` already covers the
    full surface. This store exists so the middleware-level matrix can
    issue real verifies without booting Postgres.
    """

    def __init__(self) -> None:
        self.tokens: dict[str, dict] = {}
        self.audit: list[dict] = []
        self.verify_calls: int = 0
        self.users_tv: dict[str, int] = {}
        self.auth_sessions: dict[str, dict] = {}

    def ping(self) -> bool:
        return True

    def close(self) -> None:
        pass

    @staticmethod
    def _norm(query: str) -> str:
        return " ".join(query.split()).lower()

    def execute(self, query: str, params: tuple | None = None) -> None:
        q = self._norm(query)
        p = params or ()
        if q.startswith("insert into mcp_tokens"):
            tid, uid, prefix, h, label, scopes = p
            self.tokens[tid] = {
                "id": tid,
                "user_id": uid,
                "token_prefix": prefix,
                "token_hash": h,
                "label": label,
                "scopes": scopes,
                "created_at": datetime.now(timezone.utc),
                "last_used_at": None,
                "expires_at": None,
                "revoked_at": None,
            }
        elif q.startswith("update mcp_tokens set last_used_at = now() where id = %s"):
            (tid,) = p
            row = self.tokens.get(tid)
            if row is not None:
                row["last_used_at"] = datetime.now(timezone.utc)

    def fetch_one(self, query: str, params: tuple | None = None) -> dict | None:
        q = self._norm(query)
        p = params or ()
        if q.startswith(
            "select t.*, u.id as owner_id, u.disabled as owner_disabled "
            "from mcp_tokens t left join users u on u.id = t.user_id "
            "where t.token_prefix = %s and t.revoked_at is null"
        ):
            self.verify_calls += 1
            (prefix,) = p
            for row in self.tokens.values():
                if row["token_prefix"] == prefix and row["revoked_at"] is None:
                    # LUM-885: this store tests identity resolution, not the owner
                    # check, so every token's owner is an active user.
                    return {**row, "owner_id": row["user_id"], "owner_disabled": False}
            return None
        if q.startswith("select * from mcp_tokens where id = %s"):
            (tid,) = p
            row = self.tokens.get(tid)
            return dict(row) if row else None
        if "select token_version from users where id =" in q:
            uid = str(p[0])
            return {"token_version": int(self.users_tv.get(uid, 1))}
        if is_family_state_query(q):
            return family_state_row(self.auth_sessions, p)
        if q.startswith("insert into audit_log"):
            row_id = len(self.audit) + 1
            self.audit.append(
                {
                    "id": row_id,
                    "user_id": p[0],
                    "action_name": p[1],
                }
            )
            return {"id": row_id}
        return None

    def fetch_all(self, query: str, params: tuple | None = None) -> list[dict]:
        return []


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def store(monkeypatch):
    import auth as auth_mod

    import config as _config
    from services import mcp_tokens

    auth_mod._SID_REVOCATION_CACHE._data.clear()
    s = _ResolutionStore()
    _config._instances["metadata_store"] = s
    mcp_tokens._LAST_STAMP_CACHE.clear()
    yield s
    _config._instances.pop("metadata_store", None)
    mcp_tokens._LAST_STAMP_CACHE.clear()
    auth_mod._SID_REVOCATION_CACHE._data.clear()


@pytest.fixture
def auth_env(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", _TEST_SECRET)
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("MCP_DEFAULT_USER_ID", raising=False)
    yield


@pytest.fixture
def dev_env(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("MCP_DEFAULT_USER_ID", raising=False)
    yield


@pytest.fixture
def mini_app():
    """A mini FastAPI with the real ``auth.auth_middleware`` and a
    ``/mcp/probe`` endpoint that records:

      * the resolved ``user_id`` (via ``mcp_server._resolve_user_id``);
      * whether the D8 single-verify cache populated
        ``_current_mcp_user_id``.

    Mirrors the helper in ``test_phase3_1_mcp_bearer_wiring.py`` so the
    two suites stay structurally consistent.
    """
    from auth import auth_middleware

    app = FastAPI()
    app.middleware("http")(auth_middleware)
    router = APIRouter()

    @router.get("/mcp/probe")
    def probe():
        from mcp_server import _current_bearer_token
        from mcp_server import _current_mcp_token_id
        from mcp_server import _current_mcp_user_id
        from mcp_server import _resolve_user_id

        try:
            resolved = _resolve_user_id()
            error = None
        except RuntimeError as exc:
            resolved = None
            error = str(exc)
        return JSONResponse(
            {
                "bearer": _current_bearer_token(),
                "cached_user_id": _current_mcp_user_id.get(),
                "cached_token_id": _current_mcp_token_id.get(),
                "resolved_user_id": resolved,
                "error": error,
            }
        )

    app.include_router(router)
    return app


def _mint_jwt(user_id: str, role: str = "user") -> str:
    from auth import mint_access_token

    return mint_access_token(user_id=user_id, role=role)


def _mint_jwt_with_sid(user_id: str, *, sid: str, token_version: int, role: str = "user") -> str:
    from auth import mint_access_token

    return mint_access_token(
        user_id=user_id,
        role=role,
        session_id=sid,
        token_version=token_version,
    )


def _mint_lmcp(user_id: str, label: str = "k") -> str:
    """Mint an ``lmcp_…`` token via the real service (uses ``store`` fixture).

    NB (LUM-531): this mints via the **service** (``mint(scopes=None)`` ⇒ NULL =
    unrestricted), NOT via the route — so it is deliberately unaffected by the
    route's least-privilege default. These resolution tests only care that the
    bearer resolves to a user, not about scopes.
    """
    from services import mcp_tokens

    _, plaintext = mcp_tokens.mint(user_id, label)
    return plaintext


# ---------------------------------------------------------------------------
# 1. Empty / missing bearer
# ---------------------------------------------------------------------------


def test_no_bearer_in_dev_mode_falls_back_to_default_user(
    store,
    dev_env,
    mini_app,
    monkeypatch,
):
    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "shared-default")
    client = TestClient(mini_app)
    resp = client.get("/mcp/probe")
    assert resp.status_code == 200
    assert resp.json()["resolved_user_id"] == "shared-default"


def test_no_bearer_in_multi_user_returns_401(store, auth_env, mini_app):
    client = TestClient(mini_app)
    resp = client.get("/mcp/probe")
    assert resp.status_code == 401
    assert resp.json()["error"] == "missing mcp token"


# ---------------------------------------------------------------------------
# 2. lmcp_… happy path (both modes)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("env_fixture", ["dev_env", "auth_env"])
def test_lmcp_token_resolves_to_owner_in_both_modes(
    store,
    mini_app,
    request,
    env_fixture,
):
    """``lmcp_…`` is the one path that gives real per-user MCP isolation.

    Pins that BOTH ``AUTH_ENABLED`` modes treat ``lmcp_…`` identically
    — the routing decision is shape-driven (``startswith('lmcp_')``),
    not env-driven.
    """
    request.getfixturevalue(env_fixture)
    plaintext = _mint_lmcp("alice")

    client = TestClient(mini_app)
    resp = client.get(
        "/mcp/probe",
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["resolved_user_id"] == "alice"
    # D8 single-verify: the resolver MUST have read the cached value
    # populated by auth_middleware, NOT issued a second verify().
    assert body["cached_user_id"] == "alice"
    assert body["cached_token_id"] is not None


def test_lmcp_token_single_verify_cache_avoids_second_db_lookup(
    store,
    dev_env,
    mini_app,
):
    """D8: ``_resolve_user_id`` MUST NOT re-run ``verify()`` per request.

    The middleware verifies the token once on the way in and stashes
    the result via the new ContextVars. Re-verifying inside the resolver
    would double the DB hits on every MCP tool call.
    """
    plaintext = _mint_lmcp("alice")
    store.verify_calls = 0  # reset after mint setup
    client = TestClient(mini_app)

    resp = client.get(
        "/mcp/probe",
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert resp.status_code == 200
    assert resp.json()["resolved_user_id"] == "alice"
    assert store.verify_calls == 1, (
        f"verify() must be called exactly once per /mcp/* request "
        f"(D8 cache); was called {store.verify_calls} times"
    )


# ---------------------------------------------------------------------------
# 3. lmcp_… miss MUST NOT fall back to MCP_AUTH_TOKEN / DEFAULT_USER_ID
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("env_fixture", ["dev_env", "auth_env"])
def test_invalid_lmcp_fails_closed_no_rescue(
    store,
    mini_app,
    request,
    monkeypatch,
    env_fixture,
):
    """An ``lmcp_…``-shaped bearer that doesn't verify is ALWAYS 401.

    Even when ``MCP_AUTH_TOKEN`` is set and would otherwise rescue the
    call, an invalid ``lmcp_…`` is a definitive reject. Anything else
    would let an attacker downgrade a per-user request to the shared
    bucket by guessing an ``lmcp_…``-shaped string.
    """
    request.getfixturevalue(env_fixture)
    monkeypatch.setenv("MCP_AUTH_TOKEN", "shared-secret")
    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "would-be-fallback")

    client = TestClient(mini_app)
    resp = client.get(
        "/mcp/probe",
        headers={"Authorization": "Bearer lmcp_thiswillnotverifyeverandshouldnotrescue"},
    )
    assert resp.status_code == 401
    assert resp.json()["error"] == "invalid mcp token"


# ---------------------------------------------------------------------------
# 4. Legacy MCP_AUTH_TOKEN — accept in dev, reject in multi-user (D6)
# ---------------------------------------------------------------------------


def test_legacy_mcp_auth_token_accepted_in_dev_mode(
    store,
    dev_env,
    mini_app,
    monkeypatch,
):
    """Single-user dev: legacy shared secret rescues, resolver → DEFAULT."""
    monkeypatch.setenv("MCP_AUTH_TOKEN", "shared-secret")
    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "shared-default")

    client = TestClient(mini_app)
    resp = client.get(
        "/mcp/probe",
        headers={"Authorization": "Bearer shared-secret"},
    )
    assert resp.status_code == 200
    assert resp.json()["resolved_user_id"] == "shared-default"


def test_legacy_mcp_auth_token_rejected_in_multi_user(
    store,
    auth_env,
    mini_app,
    monkeypatch,
    caplog,
):
    """D6 regression pin: ``MCP_AUTH_TOKEN`` MUST NOT silently rescue
    a multi-user ``/mcp/*`` call.

    The fail-closed posture is the entire point of the per-user MCP
    token surface. We additionally pin the operator-facing CRITICAL
    log line (a one-shot signal, see
    :func:`auth._warn_legacy_fallback_in_multi_user_once`) so
    operators always have a reachable hint when this fires.
    """
    # Reset the one-shot latch so this test can observe the log line
    # regardless of which other resolution test happens to run first.
    import auth

    auth._warned_legacy_fallback_in_multi_user = False

    monkeypatch.setenv("MCP_AUTH_TOKEN", "shared-secret")
    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "shared-default")

    caplog.set_level("CRITICAL")
    client = TestClient(mini_app)
    resp = client.get(
        "/mcp/probe",
        headers={"Authorization": "Bearer shared-secret"},
    )
    assert resp.status_code == 401
    assert "legacy MCP_AUTH_TOKEN" in resp.json()["error"]
    assert any(
        "legacy MCP_AUTH_TOKEN" in rec.message
        for rec in caplog.records
        if rec.levelname == "CRITICAL"
    ), "expected one-shot CRITICAL log emitted by D6 fail-closed branch"


# ---------------------------------------------------------------------------
# 5. JWT-before-legacy ordering pin (R3 critique)
# ---------------------------------------------------------------------------


def test_jwt_branch_wins_before_legacy_compare_in_multi_user(
    store,
    auth_env,
    mini_app,
    monkeypatch,
):
    """JWT detection in ``_check_mcp_bearer`` step 4 MUST run BEFORE
    the ``MCP_AUTH_TOKEN`` compare in step 5.

    Reordering reintroduces the D6 regression where a multi-user
    request that happens to present a JWT also matching the legacy
    shared secret would be silently downgraded.
    """
    monkeypatch.setenv("MCP_AUTH_TOKEN", "some-other-secret")
    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "would-be-fallback")

    token = _mint_jwt("alice")
    client = TestClient(mini_app)
    resp = client.get(
        "/mcp/probe",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["resolved_user_id"] == "alice", (
        "JWT sub MUST win over MCP_DEFAULT_USER_ID in multi-user mode "
        "(JWT branch is step 4; legacy compare is step 5)"
    )
    # And the lmcp_… cache MUST be empty — JWT path doesn't populate it.
    assert body["cached_user_id"] is None
    assert body["cached_token_id"] is None


def test_mcp_bearer_jwt_revoked_sid_returns_401_when_sid_gate_enabled(
    store,
    auth_env,
    mini_app,
    monkeypatch,
):
    """LUM-243: MCP middleware runs ``jwt_revocation_failure_reason`` before opaque fallback."""
    monkeypatch.setenv("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", "true")

    sid = uuid.uuid4().hex
    store.users_tv["alice"] = 1
    row = {"user_id": "alice", "family_id": sid, "revoked_at": None}
    store.auth_sessions[sid] = row

    token = _mint_jwt_with_sid("alice", sid=sid, token_version=1)
    monkeypatch.setenv("MCP_AUTH_TOKEN", token)

    client = TestClient(mini_app)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/mcp/probe", headers=headers).status_code == 200

    row["revoked_at"] = datetime.now(timezone.utc)
    invalidate_session_family_cache(sid)
    assert client.get("/mcp/probe", headers=headers).status_code == 401


def test_mcp_session_check_db_failure_is_503(store, auth_env, mini_app, monkeypatch):
    """A database outage refuses the request as unavailable, not as signed out."""
    sid = uuid.uuid4().hex
    store.users_tv["alice"] = 1
    store.auth_sessions[sid] = {"user_id": "alice", "family_id": sid, "revoked_at": None}
    token = _mint_jwt_with_sid("alice", sid=sid, token_version=1)
    monkeypatch.setenv("MCP_AUTH_TOKEN", token)
    inner = store.fetch_one

    def down(query, params=None):
        if "family_live" in query:
            raise RuntimeError("postgres down")
        return inner(query, params)

    monkeypatch.setattr(store, "fetch_one", down)
    resp = TestClient(mini_app).get("/mcp/probe", headers={"Authorization": f"Bearer {token}"})
    assert (resp.status_code, resp.json()) == (503, {"error": "auth check unavailable"})


# ---------------------------------------------------------------------------
# A bearer with a byte above 0x7f is a refusal, not a server error (LUM-1139)
# ---------------------------------------------------------------------------
#
# Starlette decodes a header as latin-1, so ``b"Bearer t\xebst"`` reaches the compare as
# the non-ASCII ``str`` "tëst"; ``hmac.compare_digest`` raises ``TypeError`` on that.
# Tests 21, 22 and 22b fail on the str compare; 23 and 24 guard the other branches.

_ODD = b"Bearer t\xebst"


def test_non_ascii_bearer_is_401_with_legacy_secret_in_dev_mode(
    store, dev_env, mini_app, monkeypatch
):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "shared-secret")
    resp = TestClient(mini_app).get("/mcp/probe", headers={"Authorization": _ODD})
    assert resp.status_code == 401
    assert resp.json()["error"] == "invalid mcp token"


def test_non_ascii_bearer_is_401_with_legacy_secret_in_multi_user(
    store, auth_env, mini_app, monkeypatch
):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "shared-secret")
    resp = TestClient(mini_app).get("/mcp/probe", headers={"Authorization": _ODD})
    assert resp.status_code == 401
    assert resp.json()["error"] == "invalid mcp token"


def test_a_non_ascii_shared_secret_sent_as_utf8_is_accepted_in_dev_mode(
    store, dev_env, mini_app, monkeypatch
):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "tëst")
    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "shared-default")
    header = b"Bearer " + "tëst".encode("utf-8")
    resp = TestClient(mini_app).get("/mcp/probe", headers={"Authorization": header})
    assert resp.status_code == 200, resp.text
    assert resp.json()["resolved_user_id"] == "shared-default"


def test_a_non_ascii_shared_secret_is_found_then_refused_in_multi_user(
    store, auth_env, mini_app, monkeypatch
):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "tëst")
    header = b"Bearer " + "tëst".encode("utf-8")
    resp = TestClient(mini_app).get("/mcp/probe", headers={"Authorization": header})
    assert resp.status_code == 401
    assert "legacy MCP_AUTH_TOKEN not accepted" in resp.json()["error"]


def test_non_ascii_bearer_is_401_without_legacy_secret(store, auth_env, mini_app):
    resp = TestClient(mini_app).get("/mcp/probe", headers={"Authorization": _ODD})
    assert resp.status_code == 401
    assert resp.json()["error"] == "invalid mcp token"


@pytest.mark.parametrize("env_fixture", ["dev_env", "auth_env"])
def test_non_ascii_lmcp_bearer_is_401(store, mini_app, request, env_fixture):
    request.getfixturevalue(env_fixture)
    # At least ``mcp_tokens._LOOKUP_PREFIX_LEN`` characters after ``lmcp_``, or ``verify``
    # stops at its length check and never reaches the prefix lookup and the hash.
    header = b"Bearer lmcp_" + b"\xeb" * 20
    resp = TestClient(mini_app).get("/mcp/probe", headers={"Authorization": header})
    assert resp.status_code == 401
    assert resp.json()["error"] == "invalid mcp token"


def test_a_non_ascii_secret_ending_in_a_whitespace_byte_still_matches(
    store, dev_env, mini_app, monkeypatch
):
    """``à`` is C3 A0 in UTF-8; read as latin-1 the last byte is a no-break space."""
    monkeypatch.setenv("MCP_AUTH_TOKEN", "secretà")
    monkeypatch.setenv("MCP_DEFAULT_USER_ID", "shared-default")
    header = b"Bearer " + "secretà".encode("utf-8")
    resp = TestClient(mini_app).get("/mcp/probe", headers={"Authorization": header})
    assert resp.status_code == 200, resp.text
