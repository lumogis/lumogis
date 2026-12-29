# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Authentication middleware and user context.

Sign-in is always required (LUM-31, ADR 383). A Bearer JWT carries ``sub`` (user
id) and ``role`` (``admin`` | ``user``); there is no anonymous fallback, also
not for a household of one. ``AUTH_ENABLED`` in the environment is ignored.

Branches for the retired sign-in-off mode (``auth_enabled()`` false, the
synthetic ``UserContext("default", role="admin")``) are still here and in the
callers. Only the unit tests reach them, through :data:`_env_switch_for_tests`.

The ``/mcp/*`` surface has its own gate (:func:`_check_mcp_bearer`): a per-user
``lmcp_…`` token or a JWT.
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

import jwt
from fastapi import Request
from fastapi.responses import JSONResponse
from models.mcp_token import BROWSER_READ_SCOPE
from models.mcp_token import CAPTURE_WRITE_SCOPE
from models.mcp_token import DEVICE_SCOPES
from rate_limit import RequestRateLimiter

import config

_log = logging.getLogger(__name__)

Role = Literal["admin", "user"]

# The user of the retired sign-in-off mode. Real ids are uuid4-hex, minted by the
# `users` table; rows still under "default" are moved to the admin by
# `db_default_user_remap.py`.
_DEV_USER_ID = "default"


@dataclass
class UserContext:
    user_id: str = _DEV_USER_ID
    is_authenticated: bool = False
    role: Role = "admin"
    # None → resolve from users.allows_shared at visibility boundaries (LUM-577).
    allows_shared: bool | None = None
    # LUM-907: where the request came from, for the few paths that are not Lumogis Web or an API
    # client. Only a bearer branch of ``auth_middleware`` sets it (``"ha_endpoint"`` for a Home
    # Assistant speaker); ``None`` for everyone else. Values come from ``KNOWN_SURFACES``
    # (ADR 162 names the rest, which join when their surfaces ship).
    surface: str | None = None


KNOWN_SURFACES = frozenset({"ha_endpoint"})


# Test seam (LUM-31). ``True`` makes ``AUTH_ENABLED`` count again, for the unit
# tests that still run as the synthetic user. A module attribute on purpose: no
# .env, compose or shell setting can reach it. Nothing outside test code may set it
# (``tests/test_sign_in_always_required.py``).
_env_switch_for_tests: bool = False


def env_asks_for_sign_in() -> bool:
    """Whether the environment says ``AUTH_ENABLED=true``.

    Not a decision about access. It tells an install that had sign-in on apart
    from one that ran without it before the update to always-on (LUM-31).
    """
    return os.environ.get("AUTH_ENABLED", "false").strip().lower() == "true"


def auth_enabled() -> bool:
    """Always ``True`` outside the unit tests: sign-in cannot be switched off."""
    if _env_switch_for_tests:
        return env_asks_for_sign_in()
    return True


# Access-token lifetime bounds (LUM-918, security audit #2 ID-009). An access
# JWT cannot be recalled before ``exp`` by anything that does not consult
# Postgres (with ``LUMOGIS_REQUIRE_SID_REVOCATION_CHECK=false``, a single-session
# revoke), so its lifetime is capped.
# The Web client refreshes on 401, so a shorter lifetime costs one refresh.
ACCESS_TOKEN_TTL_DEFAULT_SECONDS = 900
ACCESS_TOKEN_TTL_MIN_SECONDS = 60
ACCESS_TOKEN_TTL_MAX_SECONDS = 3600

# A sign-in without "Keep me signed in" ends when the browser closes. Some browsers
# restore session cookies, so its refresh token also has this cap (LUM-1215).
SESSION_ONLY_REFRESH_TTL_MAX_SECONDS = 24 * 3600


def _access_token_ttl_requested() -> int:
    """The configured ``ACCESS_TOKEN_TTL_SECONDS`` before clamping."""
    raw = os.environ.get("ACCESS_TOKEN_TTL_SECONDS", str(ACCESS_TOKEN_TTL_DEFAULT_SECONDS))
    try:
        return int(raw)
    except ValueError:
        return ACCESS_TOKEN_TTL_DEFAULT_SECONDS


def access_token_ttl_seconds() -> int:
    """Access-JWT lifetime, clamped to ``[60, 3600]`` seconds (LUM-918)."""
    return min(
        ACCESS_TOKEN_TTL_MAX_SECONDS,
        max(ACCESS_TOKEN_TTL_MIN_SECONDS, _access_token_ttl_requested()),
    )


def warn_if_access_token_ttl_clamped() -> bool:
    """Log a boot WARNING when ``ACCESS_TOKEN_TTL_SECONDS`` exceeds the cap.

    Returns True when the warning fired. Called once from the lifespan.
    """
    requested = _access_token_ttl_requested()
    if requested <= ACCESS_TOKEN_TTL_MAX_SECONDS:
        return False
    _log.warning(
        "ACCESS_TOKEN_TTL_SECONDS=%d is above the maximum of %d seconds; access "
        "tokens will expire after %d seconds. Clients refresh automatically. "
        "Lower the value in .env to silence this warning (LUM-918).",
        requested,
        ACCESS_TOKEN_TTL_MAX_SECONDS,
        ACCESS_TOKEN_TTL_MAX_SECONDS,
    )
    return True


def refresh_token_ttl_seconds(*, keep_signed_in: bool = True) -> int:
    raw = os.environ.get("REFRESH_TOKEN_TTL_SECONDS", str(30 * 24 * 3600))
    try:
        ttl = max(3600, int(raw))
    except ValueError:
        ttl = 30 * 24 * 3600
    return ttl if keep_signed_in else min(ttl, SESSION_ONLY_REFRESH_TTL_MAX_SECONDS)


def refresh_keeps_signed_in(payload: dict) -> bool:
    """A verified refresh payload's choice. A token without the claim was kept."""
    return payload.get("keep") is not False


def require_tv_claim() -> bool:
    """Reject an access JWT that carries no ``tv`` claim. Default **on** (LUM-918).

    Every production mint (login and refresh, ``routes/auth._login_response``)
    sets ``tv``. Only ``false`` / ``0`` / ``no`` turns it off.
    """
    raw = os.environ.get("LUMOGIS_REQUIRE_TV_CLAIM", "true").strip().lower()
    return raw not in ("false", "0", "no")


def token_version_cache_ttl_seconds() -> int:
    raw = os.environ.get("LUMOGIS_TOKEN_VERSION_CACHE_TTL_SECONDS", "30")
    try:
        return min(3600, max(0, int(raw)))
    except ValueError:
        return 30


def require_sid_revocation_check() -> bool:
    """Reject an access JWT whose sign-in has ended. Default **on** (LUM-955).

    The question asked is whether the ``sid``'s refresh **family** (one sign-in
    on one device) still has a live ``auth_sessions`` row, not whether that exact
    row is live: every refresh moves the family to a new row, and the browser's
    other tabs keep using access tokens minted for the earlier ones. Only
    ``false`` / ``0`` / ``no`` turns it off.
    """
    raw = os.environ.get("LUMOGIS_REQUIRE_SID_REVOCATION_CHECK", "true").strip().lower()
    return raw not in ("false", "0", "no")


def sid_revocation_cache_ttl_seconds() -> int:
    raw = os.environ.get("LUMOGIS_SID_REVOCATION_CACHE_TTL_SECONDS", "30")
    try:
        return min(3600, max(0, int(raw)))
    except ValueError:
        return 30


# ---------------------------------------------------------------------------
# Per-user ``token_version`` cache (LUM-29) — bounded LRU + TTL, single-process.
# ---------------------------------------------------------------------------

_TOKEN_VER_CACHE_MAX = 4096


class _TTLVersionLRU:
    """Maps user_id → (token_version, monotonic_timestamp)."""

    def __init__(self, maxsize: int) -> None:
        self._maxsize = maxsize
        self._data: "OrderedDict[str, tuple[int, float]]" = OrderedDict()
        self._lock = threading.Lock()

    def get_fresh(self, user_id: str, ttl_s: int) -> int | None:
        if ttl_s <= 0:
            return None
        now = time.monotonic()
        with self._lock:
            item = self._data.get(user_id)
            if item is None:
                return None
            ver, ts = item
            if (now - ts) > float(ttl_s):
                del self._data[user_id]
                return None
            self._data.move_to_end(user_id)
            return ver

    def put(self, user_id: str, version: int) -> None:
        with self._lock:
            self._data[user_id] = (version, time.monotonic())
            self._data.move_to_end(user_id)
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)

    def invalidate(self, user_id: str) -> None:
        with self._lock:
            self._data.pop(user_id, None)


_TOKEN_VER_CACHE = _TTLVersionLRU(maxsize=_TOKEN_VER_CACHE_MAX)


# ---------------------------------------------------------------------------
# Per-user ``last_seen_at`` touch throttle (LUM-334) — reuse the bounded LRU/TTL
# as a "touched recently in this worker?" marker so we don't dispatch a DB write
# on every authenticated request. The DB-side conditional UPDATE is the
# cross-worker backstop. Fire-and-forget: the touch never blocks or raises.
# ---------------------------------------------------------------------------

_LAST_SEEN_CACHE_MAX = 4096
_LAST_SEEN_CACHE = _TTLVersionLRU(maxsize=_LAST_SEEN_CACHE_MAX)
_LAST_SEEN_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="last-seen")


def _maybe_touch_last_seen(user_id: str) -> None:
    """Dispatch a throttled, fire-and-forget ``users.last_seen_at`` touch.

    Skips entirely when this worker already touched ``user_id`` within the
    throttle window (in-process LRU). Otherwise records the marker and submits
    the conditional UPDATE to a background thread. Never blocks the request and
    never raises (LUM-334).
    """
    throttle = config.get_user_last_seen_throttle_seconds()
    if throttle <= 0:
        return
    if _LAST_SEEN_CACHE.get_fresh(user_id, throttle) is not None:
        return  # already touched within the window in this worker
    _LAST_SEEN_CACHE.put(user_id, 0)  # presence marker; the stored version is unused

    def _run() -> None:
        try:
            from services import users as _users_service

            _users_service.touch_last_seen(user_id, throttle)
        except Exception:  # noqa: BLE001 — best-effort; must never affect the request
            # Drop the throttle marker so the next request retries rather than
            # suppressing the touch for the whole window after a transient failure.
            _LAST_SEEN_CACHE.invalidate(user_id)
            _log.debug("last_seen touch failed for user_id=%s", user_id, exc_info=True)

    try:
        _LAST_SEEN_EXECUTOR.submit(_run)
    except RuntimeError:
        _LAST_SEEN_CACHE.invalidate(user_id)  # never queued — allow a later retry


# ---------------------------------------------------------------------------
# Per-session ``sid`` revocation cache (LUM-243) — same LRU/TTL shape as tv cache.
#
# Keys are ``auth_sessions.id`` (JWT ``sid`` claim); the verdict is the one of the
# row's refresh family (LUM-955), so revoking a family drops every ``sid`` in it.
# Composite ownership is still enforced in SQL via ``(id, user_id=sub)`` — never
# trust cache alone across users.
# ---------------------------------------------------------------------------


class _TTLSidLRU:
    """Maps ``sid`` → ``(deny: bool, monotonic_timestamp, family_id)``."""

    def __init__(self, maxsize: int) -> None:
        self._maxsize = maxsize
        self._data: "OrderedDict[str, tuple[bool, float, str | None]]" = OrderedDict()
        self._lock = threading.Lock()
        self._generation = 0

    def generation(self) -> int:
        """Changes on every invalidation; read it before the lookup, pass it to :meth:`put`."""
        with self._lock:
            return self._generation

    def get_fresh(self, sid: str, ttl_s: int) -> bool | None:
        if ttl_s <= 0:
            return None
        now = time.monotonic()
        with self._lock:
            item = self._data.get(sid)
            if item is None:
                return None
            deny, ts, _family = item
            if (now - ts) > float(ttl_s):
                del self._data[sid]
                return None
            self._data.move_to_end(sid)
            return deny

    def put(
        self,
        sid: str,
        deny: bool,
        family_id: str | None = None,
        *,
        if_generation: int | None = None,
    ) -> None:
        """Store a verdict, unless something was invalidated since ``if_generation``.

        Without that guard a lookup that read "live" just before a revoke
        committed could store its verdict just after the revoke cleared the
        cache, and the signed-out token would work until the TTL.
        """
        with self._lock:
            if if_generation is not None and if_generation != self._generation:
                return
            self._data[sid] = (deny, time.monotonic(), family_id)
            self._data.move_to_end(sid)
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)

    def invalidate(self, sid: str) -> None:
        with self._lock:
            self._generation += 1
            self._data.pop(sid, None)

    def invalidate_family(self, family_id: str) -> None:
        # A scan: revocations are rare and the cache is bounded.
        with self._lock:
            self._generation += 1
            for sid in [s for s, item in self._data.items() if item[2] == family_id]:
                del self._data[sid]


_SID_REVOCATION_CACHE = _TTLSidLRU(maxsize=_TOKEN_VER_CACHE_MAX)


def invalidate_token_version_cache(user_id: str) -> None:
    """Drop cached ``token_version`` for ``user_id`` (post-commit callers only)."""
    _TOKEN_VER_CACHE.invalidate(user_id)


def invalidate_sid_cache(sid: str) -> None:
    """Drop cached revocation verdict for ``sid`` (post-commit callers only)."""
    _SID_REVOCATION_CACHE.invalidate(sid)


def invalidate_session_family_cache(family_id: str) -> None:
    """Drop the verdicts of every ``sid`` in a revoked refresh family (post-commit callers only)."""
    _SID_REVOCATION_CACHE.invalidate_family(family_id)


class SessionCheckUnavailable(Exception):
    """The ``tv`` or ``sid`` lookup failed (Postgres down): 503, refused but not signed out."""


def _auth_check_unavailable() -> JSONResponse:
    # Not a 401: the Web client answers a 401 with a refresh, which fails on the
    # same outage and ends at the sign-in page. Same body as the graph service.
    return JSONResponse(status_code=503, content={"error": "auth check unavailable"})


def _sid_must_deny_access(sub: str, sid: str) -> bool:
    """Return True when access must be denied (family revoked or row missing).

    Raises ``SessionCheckUnavailable`` when the lookup fails. Nothing is ``put``
    into the LRU then, so the next request retries the database.
    """
    ttl_s = sid_revocation_cache_ttl_seconds()
    if ttl_s > 0:
        cached = _SID_REVOCATION_CACHE.get_fresh(sid, ttl_s)
        if cached is not None:
            return cached
    generation = _SID_REVOCATION_CACHE.generation()
    try:
        from services import auth_sessions as _auth_sessions

        family_id, live = _auth_sessions.session_family_state(sid, sub)
    except Exception as exc:
        suf = sid[-4:] if len(sid) >= 4 else sid
        _log.warning(
            "sid revocation check failed sid_suffix=%s exc_type=%s",
            suf,
            type(exc).__name__,
            exc_info=False,
        )
        raise SessionCheckUnavailable from None
    deny = not live
    if ttl_s > 0:
        _SID_REVOCATION_CACHE.put(sid, deny, family_id, if_generation=generation)
    return deny


def resolve_current_token_version(user_id: str) -> int:
    """Return the live ``users.token_version`` (BIGINT → int), with TTL cache."""
    ttl = token_version_cache_ttl_seconds()
    if ttl > 0:
        hit = _TOKEN_VER_CACHE.get_fresh(user_id, ttl)
        if hit is not None:
            return hit
    ms = config.get_metadata_store()
    row = ms.fetch_one("SELECT token_version FROM users WHERE id = %s", (user_id,))
    if row is None:
        return 0
    ver = int(row["token_version"])
    if ttl > 0:
        _TOKEN_VER_CACHE.put(user_id, ver)
    return ver


def jwt_revocation_failure_reason(payload: dict) -> str | None:
    """After ``verify_token`` succeeds: return 401 reason or ``None`` if OK.

    Raises ``SessionCheckUnavailable`` when a lookup fails; the caller
    must refuse the request (503).

    When ``AUTH_ENABLED=false`` this should not run (middleware short-circuits),
    but remains safe if called from tests.
    """
    if not auth_enabled():
        return None
    sub = payload.get("sub")
    if not isinstance(sub, str):
        return "invalid token"

    require_tv = require_tv_claim()
    tv_raw = payload.get("tv")
    if tv_raw is None:
        if require_tv:
            return "invalid token"
    else:
        try:
            tv_claim = int(tv_raw)
        except (TypeError, ValueError):
            return "invalid token"

        try:
            current = resolve_current_token_version(sub)
        except Exception as exc:
            _log.warning("token_version check failed exc_type=%s", type(exc).__name__)
            raise SessionCheckUnavailable from None
        if tv_claim != current:
            return "invalid token"

    if not require_sid_revocation_check():
        return None

    sid_raw = payload.get("sid")
    if not isinstance(sid_raw, str):
        return None

    if _sid_must_deny_access(sub, sid_raw):
        return "invalid token"
    return None


def _access_secret() -> str:
    return os.environ.get("AUTH_SECRET", "").strip()


ACCESS_TOKEN_TYP = "access"
REFRESH_TOKEN_TYP = "refresh"


def _refresh_secret() -> str:
    """Refresh-token signing secret.

    Resolution order, first non-empty wins (two sources, **no fallback**):

    1. ``LUMOGIS_JWT_REFRESH_SECRET`` — Lumogis-only, lets operators keep
       a separate secret from LibreChat. **Preferred for new installs.**
    2. ``JWT_REFRESH_SECRET`` — historical name, also used by LibreChat.

    Returns ``""`` when neither is set. There is deliberately no fallback to
    ``AUTH_SECRET`` (LUM-885): a refresh secret equal to the access secret lets
    a refresh JWT pass as an access token. With ``AUTH_ENABLED=true``,
    ``main._enforce_auth_consistency`` refuses a missing or placeholder
    secret, or one equal to ``AUTH_SECRET``.
    """
    for var in ("LUMOGIS_JWT_REFRESH_SECRET", "JWT_REFRESH_SECRET"):
        s = os.environ.get(var, "").strip()
        if s:
            return s
    return ""


def mint_access_token(
    user_id: str,
    role: Role,
    *,
    session_id: str | None = None,
    token_version: int | None = None,
    allows_shared: bool = True,
) -> str:
    """Mint an HS256 access JWT signed with ``AUTH_SECRET``.

    When ``session_id`` and ``token_version`` are both set (login / refresh),
    the JWT carries ``sid`` and ``tv`` for revocation (LUM-29).

    When both are omitted (default), those claims are omitted so tests that
    mint bearers for synthetic ``sub`` values without a backing ``users`` row
    are not rejected by the token-version gate. The two arguments must be
    passed together or both omitted.

    ``allows_shared`` (LUM-577) is embedded when false so personal-only members
    carry enforcement input without a DB read on every request. Omitted from
    the payload when true (legacy tokens default to full household union).
    """
    secret = _access_secret()
    if not secret:
        raise RuntimeError("AUTH_SECRET is not set; cannot mint access token")
    if (session_id is None) ^ (token_version is None):
        raise ValueError("session_id and token_version must be passed together or both omitted")
    now = int(time.time())
    payload: dict = {
        "sub": user_id,
        "role": role,
        "iat": now,
        "exp": now + access_token_ttl_seconds(),
        "typ": ACCESS_TOKEN_TYP,
    }
    if session_id is not None and token_version is not None:
        payload["sid"] = session_id
        payload["tv"] = int(token_version)
    if not allows_shared:
        payload["allows_shared"] = False
    return jwt.encode(payload, secret, algorithm="HS256")


def mint_refresh_token(user_id: str, jti: str, *, keep_signed_in: bool = True) -> str:
    """Mint an HS256 refresh JWT (see :func:`_refresh_secret` for the
    secret resolution order)."""
    secret = _refresh_secret()
    if not secret:
        raise RuntimeError(
            "no refresh secret available — set LUMOGIS_JWT_REFRESH_SECRET "
            "(preferred) or JWT_REFRESH_SECRET"
        )
    now = int(time.time())
    payload = {
        "sub": user_id,
        "jti": jti,
        "iat": now,
        "exp": now + refresh_token_ttl_seconds(keep_signed_in=keep_signed_in),
        "typ": REFRESH_TOKEN_TYP,
    }
    if not keep_signed_in:
        payload["keep"] = False
    return jwt.encode(payload, secret, algorithm="HS256")


def verify_token(token: str) -> dict | None:
    """Decode an access JWT signed with ``AUTH_SECRET``.

    Returns the payload dict (containing at least ``sub``; ``role`` may be
    absent in legacy tokens — callers default to ``user``) or ``None`` on
    any verification failure.

    The payload must carry ``typ == "access"`` (LUM-885). A refresh JWT, or a
    token without ``typ``, is rejected even when signed with the same secret,
    so a refresh cookie can never be presented as a Bearer. A typ-less access
    token gets 401, which the Web client's 401 → refresh → retry absorbs.
    """
    secret = _access_secret()
    if not secret:
        _log.warning("AUTH_ENABLED=true but AUTH_SECRET is not set")
        return None
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"])
    except jwt.InvalidTokenError:
        return None
    if not isinstance(payload, dict) or payload.get("typ") != ACCESS_TOKEN_TYP:
        _log.debug("verify_token: rejected token without typ=access")
        return None
    return payload


def verify_refresh_token(token: str) -> dict | None:
    """Decode a refresh JWT (see :func:`_refresh_secret` for resolution).

    Returns the payload dict (with ``sub`` and ``jti``) or ``None``. Does
    NOT consult ``auth_sessions`` — callers validate persisted rows/hash.
    """
    secret = _refresh_secret()
    if not secret:
        _log.warning(
            "no refresh secret available — refresh tokens cannot be verified "
            "(set LUMOGIS_JWT_REFRESH_SECRET or JWT_REFRESH_SECRET)"
        )
        return None
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"])
    except jwt.InvalidTokenError:
        return None
    # LUM-885: a missing typ is tolerated so refresh JWTs minted before this
    # release keep working (they are bound to their auth_sessions row by hash).
    # Drop the None branch one REFRESH_TOKEN_TTL_SECONDS (default 30 days) after
    # the release that ships LUM-885.
    if not isinstance(payload, dict) or payload.get("typ") not in (None, REFRESH_TOKEN_TYP):
        _log.debug("verify_refresh_token: rejected token with wrong typ")
        return None
    return payload


# Module-level latch for the multi-user CRITICAL log line so it fires
# exactly once per process — flooding the log on every malformed request
# would drown the signal it's supposed to surface (see plan
# `mcp_token_user_map` §"Modified files / orchestrator/auth.py").
_warned_legacy_fallback_in_multi_user: bool = False


def _warn_legacy_fallback_in_multi_user_once() -> None:
    """Emit a one-shot CRITICAL log when an operator presents legacy
    ``MCP_AUTH_TOKEN`` in multi-user mode.

    Idempotent. The wording points at the per-user mint flow so the
    operator has a clear path forward; ADR ``mcp_token_user_map`` D6 is
    a clean break, not a graceful transition.
    """
    global _warned_legacy_fallback_in_multi_user
    if _warned_legacy_fallback_in_multi_user:
        return
    _warned_legacy_fallback_in_multi_user = True
    _log.critical(
        "multi-user mode is enabled but a /mcp/* request presented the legacy "
        "MCP_AUTH_TOKEN without a per-user JWT or lmcp_… bearer. Per ADR / D6, "
        "this is fail-closed. Mint per-user tokens via "
        "POST /api/v1/me/mcp-tokens (see docs/connect-and-verify.md step 9d)."
    )


def _read_bearer(request: Request) -> str:
    """Extract and trim the ``Authorization: Bearer …`` value (or ``""``).

    Only ASCII whitespace is trimmed: ``str.strip()`` also drops ``\x85`` and ``\xa0``, which
    are the last byte of some UTF-8 characters (``à``) in a header decoded as latin-1.
    """
    return request.headers.get("Authorization", "").removeprefix("Bearer ").strip(" \t\r\n")


def _bearer_matches(presented: str, secret: str) -> bool:
    """Constant-time compare of a presented bearer with a configured secret.

    Starlette decodes a header as latin-1, so ``latin-1`` gives back the bytes the
    client sent; the secret is configured text, so UTF-8. A client sending a
    non-ASCII secret as UTF-8 therefore matches, and nothing raises (LUM-1139).
    """
    try:
        wire = presented.encode("latin-1")
    except UnicodeEncodeError:  # not from a header; cannot match a header value
        return False
    return hmac.compare_digest(wire, secret.encode("utf-8"))


def _mcp_401(message: str) -> JSONResponse:
    return JSONResponse(status_code=401, content={"error": message})


# LUM-907: the four paths a Home Assistant speaker token may call. Exact match, no prefix.
SPEAKER_PATHS = (
    "/api/v1/house/conversation",
    "/api/v1/house/speaker/check",
    "/api/v1/house/speak",
    "/api/v1/house/automation",
)


def _check_speaker_bearer(request: Request) -> JSONResponse | None:
    """Gate the four speaker paths on an ``lspk_`` token (and nothing else).

    A member's JWT is refused here and an ``lspk_`` token is refused everywhere else (it is not a
    JWT, so the normal check fails it). With sign-in off the feature is off, even for a valid
    token (anyone on the LAN would otherwise be admin and could mint one). A storage error is 503:
    "the database is down" must not read as "your token is revoked".
    """
    from services.speaker import SPEAKER_USER_ID
    from services.speaker import SURFACE
    from services.speaker import tokens as speaker_tokens

    if not auth_enabled():
        return JSONResponse(status_code=401, content={"error": "sign_in_required"})
    presented = _read_bearer(request)
    try:
        token = speaker_tokens.verify(presented) if presented else None
    except speaker_tokens.SpeakerTokenStoreError:
        return JSONResponse(status_code=503, content={"error": "unavailable"})
    if token is None:
        return JSONResponse(status_code=401, content={"error": "speaker_token_required"})
    request.state.user = UserContext(
        user_id=SPEAKER_USER_ID,
        is_authenticated=True,
        role="user",
        allows_shared=True,
        surface=SURFACE,
    )
    request.state.speaker_token = token
    request.state.speaker_token_id = token.id
    return None


def _check_mcp_bearer(request: Request) -> JSONResponse | None:
    """Gate ``/mcp/*`` on the canonical evaluation order from plan
    ``mcp_token_user_map`` §"Modified files / orchestrator/auth.py".

    The branches MUST be evaluated in the order documented below; in
    particular, JWT detection in step 4 MUST run BEFORE the
    ``MCP_AUTH_TOKEN`` compare in step 5 — reordering reintroduces the
    D6 regression where a legacy shared-secret silently rescues a
    multi-user request without any user identity.

    Side effects on hit:

    * ``lmcp_…`` accept: stash ``request.state.mcp_token_id`` and
      ``request.state.mcp_user_id`` so the resolver in
      :mod:`mcp_server` can reuse the verify result without a second
      DB lookup (D8 single-verify cache).
    * ``MCP_AUTH_TOKEN`` legacy match in multi-user mode: emit a CRITICAL
      log once per process via
      :func:`_warn_legacy_fallback_in_multi_user_once`.

    Returns ``None`` to pass through, or a ``JSONResponse`` to reject: 401, or
    503 when the session check could not run.
    """
    presented = _read_bearer(request)

    # 1. Empty / missing bearer.
    if not presented:
        if auth_enabled():
            # AUTH_ENABLED=true: never rescue an anonymous /mcp/* request.
            return _mcp_401("missing mcp token")
        # AUTH_ENABLED=false: legacy single-user. Pass through ONLY if
        # the operator hasn't pinned a shared secret. If MCP_AUTH_TOKEN
        # is set, missing-bearer must 401 — the original
        # ``_check_mcp_bearer`` contract. Pinned by
        # ``test_mcp_endpoint_blocks_missing_token_when_token_required``.
        env = os.environ.get("MCP_AUTH_TOKEN", "").strip()
        if env == "":
            return None
        return _mcp_401("invalid mcp token")

    # 2. lmcp_… shape — handled identically in BOTH modes.
    if presented.startswith("lmcp_"):
        # Local import: keep auth.py boot light; services.mcp_tokens
        # touches config + the metadata store. Lazy import also breaks
        # an otherwise-circular dependency between auth and services.
        from services import mcp_tokens as _mcp_tokens

        row = _mcp_tokens.verify(presented)
        if row is None:
            # Explicit user-token miss is ALWAYS a definite reject — never
            # falls back to MCP_AUTH_TOKEN or MCP_DEFAULT_USER_ID, in
            # either mode. Pinned by `test_invalid_lmcp_*_fails_closed_no_rescue`.
            return _mcp_401("invalid mcp token")
        if row.scopes is not None and not any(s.startswith("mcp:") for s in row.scopes):
            # LUM-978: read tools are not scope-gated, so a phone key
            # (``capture:write``) must be stopped here, before any tool runs.
            return _mcp_401("invalid mcp token")
        request.state.mcp_token_id = row.id
        request.state.mcp_user_id = row.user_id
        request.state.mcp_scopes = row.scopes  # LUM-291 — None = unrestricted
        return None

    # 3. AUTH_ENABLED=false — non-lmcp_… bearer.
    if not auth_enabled():
        env = os.environ.get("MCP_AUTH_TOKEN", "").strip()
        if env == "":
            # Legacy "no shared secret set" pass-through. Documented in
            # the original `_check_mcp_bearer` and preserved verbatim.
            return None
        if _bearer_matches(presented, env):
            # Legacy single-user accept. Resolver → MCP_DEFAULT_USER_ID.
            return None
        return _mcp_401("invalid mcp token")

    # 4. AUTH_ENABLED=true — JWT detection MUST run BEFORE any
    #    MCP_AUTH_TOKEN compare. Order is load-bearing: D6 forbids
    #    "MCP_AUTH_TOKEN match wins" in multi-user mode. A presented
    #    bearer that decodes as a Lumogis JWT is the ONLY non-lmcp_…
    #    accept path; the resolver later reads sub from _current_bearer.
    jwt_payload = verify_token(presented)
    if jwt_payload is not None:
        try:
            rejection = jwt_revocation_failure_reason(jwt_payload)
        except SessionCheckUnavailable:
            return _auth_check_unavailable()
        if rejection is not None:
            return _mcp_401("invalid token")
        return None

    # 5. AUTH_ENABLED=true — non-lmcp_… non-JWT bearer.
    env = os.environ.get("MCP_AUTH_TOKEN", "").strip()
    if env != "" and _bearer_matches(presented, env):
        _warn_legacy_fallback_in_multi_user_once()
        return _mcp_401(
            "invalid mcp token (legacy MCP_AUTH_TOKEN not accepted in "
            "multi-user mode; mint a per-user lmcp_… token via "
            "POST /api/v1/me/mcp-tokens)"
        )
    return _mcp_401("invalid mcp token")


def _mcp_403(message: str) -> JSONResponse:
    return JSONResponse(status_code=403, content={"error": message})


def _origin_host_is_local(origin: str) -> bool:
    """True iff ``origin``'s host is loopback (``localhost`` / 127.0.0.0/8 /
    ``::1``). Port and scheme are ignored — only the host matters for the
    rebinding check.

    ``origin`` is a scheme-bearing ``Origin`` header value such as
    ``http://localhost:8000`` or ``https://evil.example``. The literal
    ``"null"`` origin (sandboxed iframes, ``file://`` documents) and a bare
    schemeless value both yield no parseable host and are therefore NOT
    local. A malformed authority (e.g. an unterminated IPv6 bracket
    ``http://[``) fails CLOSED — non-local — rather than raising.
    """
    try:
        host = urlsplit(origin).hostname
    except ValueError:
        # Malformed authority (e.g. ``http://[``). Fail closed instead of
        # letting the ValueError escape the gate and 500 the request.
        return False
    if host is None:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _check_mcp_origin(request: Request) -> JSONResponse | None:
    """DNS-rebinding guard for ``/mcp/*`` (LUM-296).

    The Streamable HTTP MCP endpoint is bearer-gated, but a malicious web
    page the operator visits could still issue a cross-origin ``fetch`` to
    ``http://localhost:<port>/mcp/`` in their browser. The browser attaches
    an ``Origin`` header naming the attacker's site; bearer auth already
    blocks the write (the page can't read Cursor's token), but per the MCP
    spec we validate ``Origin`` as defence-in-depth against DNS rebinding.

    Policy — **localhost only**:

    * **No ``Origin`` header** → pass. Non-browser clients (Cursor, curl,
      the stdio bridge) don't send one; this is the common local case.
    * **Loopback origin** (``localhost`` / ``127.0.0.1`` / ``[::1]``, any
      port) → pass.
    * **Anything else** → 403. A browser is presenting a foreign origin.

    This mirrors the MCP SDK's own built-in DNS-rebinding protection (the
    mounted FastMCP app independently rejects non-localhost ``Origin`` with
    its own ``403 Invalid Origin header``). We enforce the same policy one
    layer earlier, at the Core gate, so the refusal is explicit, auditable,
    co-located with the bearer gate, and independent of the SDK version. We
    intentionally do NOT honour ``LUMOGIS_PUBLIC_ORIGIN`` here: the SDK
    would reject a non-localhost browser origin downstream regardless, so
    "allowing" it at this gate would only mask the real refusal.

    Returns ``None`` to pass through, or a 403 ``JSONResponse`` to reject.
    Runs BEFORE :func:`_check_mcp_bearer`; it is purely additive and does
    not touch the load-bearing bearer evaluation order (D6 / ADR-017).
    """
    presented = request.headers.get("Origin", "").strip()
    if not presented:
        return None
    if _origin_host_is_local(presented):
        return None
    _log.warning(
        "mcp: rejecting /mcp request with non-local Origin %r (path=%s)",
        presented,
        request.url.path,
    )
    return _mcp_403("origin not allowed")


# Endpoints exempt from JWT enforcement.
# Login is the obvious one. /api/v1/auth/refresh and /logout consume the
# refresh cookie, not a Bearer, so they live outside the bearer gate too —
# the route handlers do their own credential checks. /healthz is plumbing.
# /web is the static Lumogis Web SPA shell — it must be reachable so the
# user can see the login form (the page body contains no secrets; all
# authenticated work happens in the browser via subsequent fetch calls).
#
# Matching is path-segment-safe (see :func:`_path_is_bypassed`):
# ``/web`` matches ``/web`` and ``/web/anything`` but NOT ``/webhook``.
# Without that guard, naive ``str.startswith`` would carve unintended
# unauthenticated holes whenever any future route happens to share a
# prefix string (``/healthz`` ↔ ``/healthzfoo``, ``/web`` ↔ ``/webhook``).
_AUTH_BYPASS_PREFIXES: tuple[str, ...] = (
    "/api/v1/auth/login",
    "/api/v1/auth/refresh",
    "/api/v1/auth/logout",
    "/api/v1/invites",
    # LUM-981: first-admin setup. Reachable only by someone with no account;
    # the claim route guards itself (Host allow-list, same-origin, rate limit,
    # a database-level single-claim guarantee).
    "/api/v1/setup",
    # LUM-65: forgot-password is by definition reachable only by someone who
    # cannot authenticate. Both routes do their own gating — the reset pair is
    # Altcha + rate-limited and 503s unless an admin has proven SMTP, and the
    # challenge endpoint hands out nothing but a proof-of-work puzzle.
    "/api/v1/password-reset",
    "/api/v1/altcha",
    "/healthz",
    "/bundled/start-library-index",
    "/web",
)


def _path_is_bypassed(path: str) -> bool:
    """Return True iff ``path`` is in the bypass set on a path-segment boundary.

    A bypass entry ``p`` matches when:

    * ``path == p`` (exact), OR
    * ``path`` starts with ``p + "/"`` (subtree).

    Bare ``str.startswith(p)`` would also match siblings whose first
    extra character is NOT a ``/`` (``/web`` would match ``/webhook``).
    Always go through this helper, not ``startswith`` directly.
    """
    for p in _AUTH_BYPASS_PREFIXES:
        if path == p or path.startswith(p + "/"):
            return True
    return False


# ---------------------------------------------------------------------------
# Device keys: an ``lmcp_…`` token with a device scope is a sign-in on the few
# routes of its row below, and nothing else. A phone key (LUM-978) saves notes
# and their photos; a browser key (LUM-1210) has offers read and runs the searches its
# member asked for in a chat (LUM-1211). Everywhere else an
# ``lmcp_`` bearer is still not a sign-in: it falls through to ``verify_token``
# and gets 401.
# ---------------------------------------------------------------------------

# Every request counts. A share is one request plus one per photo.
_capture_token_limiter = RequestRateLimiter(max_requests=60, window_seconds=60.0)
_browser_token_limiter = RequestRateLimiter(max_requests=30, window_seconds=60.0)
_UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"


@dataclass(frozen=True)
class _DeviceKeyRule:
    methods: frozenset[str]
    path: re.Pattern[str]
    scope: str
    refusal: str
    limiter: Callable[[], RequestRateLimiter]  # looked up per request, so tests can swap it


def _browser_rule(method: str, path: str) -> _DeviceKeyRule:
    return _DeviceKeyRule(
        frozenset({method}),
        re.compile(path),
        BROWSER_READ_SCOPE,
        "token cannot search",
        lambda: _browser_token_limiter,
    )


_DEVICE_KEY_RULES: tuple[_DeviceKeyRule, ...] = (
    _DeviceKeyRule(
        frozenset({"POST"}),
        re.compile(r"/api/v1/captures(?:/[^/]+/attachments)?"),
        CAPTURE_WRITE_SCOPE,
        "token cannot save notes",
        lambda: _capture_token_limiter,
    ),
    _browser_rule("GET", r"/api/v1/browser/status"),
    _browser_rule("POST", r"/api/v1/browser/read-offer"),
    _browser_rule("POST", r"/api/v1/browser/searches/take"),
    _browser_rule("POST", rf"/api/v1/browser/searches/{_UUID}/alive"),
    _browser_rule("POST", rf"/api/v1/browser/searches/{_UUID}/result"),
)


def _device_key_rule(request: Request) -> _DeviceKeyRule | None:
    if not _read_bearer(request).startswith("lmcp_"):
        return None
    for rule in _DEVICE_KEY_RULES:
        if request.method in rule.methods and rule.path.fullmatch(request.url.path):
            return rule
    return None


def _device_key_context(request: Request, rule: _DeviceKeyRule) -> UserContext | JSONResponse:
    """The token owner as a plain member, or the refusal to send back."""
    from services import mcp_tokens as _mcp_tokens

    row = _mcp_tokens.verify(_read_bearer(request))
    if row is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    scopes = row.scopes or ()
    # Another device's key is no sign-in here, as on every other route.
    if rule.scope not in scopes and any(s in DEVICE_SCOPES for s in scopes):
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    # ``None`` (unrestricted) means every MCP tool, not this surface.
    if rule.scope not in scopes:
        return JSONResponse(status_code=403, content={"error": rule.refusal})
    if not rule.limiter().check(row.id):
        return JSONResponse(
            status_code=429,
            content={"error": "too many requests"},
            headers={"Retry-After": "60"},
        )
    return UserContext(user_id=row.user_id, is_authenticated=True, role="user")


async def auth_middleware(request: Request, call_next):
    """Enforce a Bearer JWT on every path outside :data:`_AUTH_BYPASS_PREFIXES`.

    ``/mcp/*`` is gated separately: 404 while connected AI apps are switched
    off, else the Origin guard first, then :func:`_check_mcp_bearer` (a
    per-user ``lmcp_`` token or a JWT).
    """
    if request.url.path.startswith("/mcp"):
        # Switched off (LUM-1192): the one place that enforces it, before any
        # token work. 404 because the surface is not there.
        if not config.is_mcp_enabled():
            return JSONResponse(
                status_code=404,
                content={"error": "Connected AI apps are switched off on this Lumogis."},
            )
        # DNS-rebinding guard runs first: reject foreign-Origin browser
        # requests before any token work (LUM-296). Absent Origin (Cursor,
        # curl, stdio bridge) passes straight through to the bearer gate.
        origin_rejection = _check_mcp_origin(request)
        if origin_rejection is not None:
            return origin_rejection
        rejection = _check_mcp_bearer(request)
        if rejection is not None:
            return rejection
        # LUM-885: this UserContext is synthetic (user_id="default", role="admin")
        # and is NOT the caller's identity. MCP tools resolve identity via
        # mcp_server._resolve_user_id and must never read ctx.role. A tool that
        # needs role must resolve it from the token owner first.
        request.state.user = UserContext()
        # Phase 3.1 — make the inbound Bearer visible to MCP tool handlers
        # via the per-request ContextVar in mcp_server. The handler runs
        # inside the same request task (Starlette mounts the FastMCP
        # sub-app and awaits it on the same logical context), so a
        # ContextVar set here is visible to ``_resolve_user_id()``
        # downstream. ``_resolve_user_id`` itself decides whether the
        # token is a Lumogis JWT (use ``sub``) or just the shared
        # ``MCP_AUTH_TOKEN`` (fall back to ``MCP_DEFAULT_USER_ID``).
        presented = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        # Per plan D8 — propagate the verify() result that
        # ``_check_mcp_bearer`` already produced for ``lmcp_…`` tokens via
        # the new per-request ContextVars, so ``_resolve_user_id`` does NOT
        # re-verify against the database. The legacy ``_current_bearer``
        # ContextVar is preserved for the JWT and legacy MCP_AUTH_TOKEN
        # branches, which still need string-level access to the bearer.
        from mcp_server import _reset_current_bearer
        from mcp_server import _reset_current_mcp_scopes
        from mcp_server import _reset_current_mcp_token_id
        from mcp_server import _reset_current_mcp_user_id
        from mcp_server import _set_current_bearer
        from mcp_server import _set_current_mcp_scopes
        from mcp_server import _set_current_mcp_token_id
        from mcp_server import _set_current_mcp_user_id

        bearer_reset = _set_current_bearer(presented or None)
        token_id_reset = _set_current_mcp_token_id(getattr(request.state, "mcp_token_id", None))
        user_id_reset = _set_current_mcp_user_id(getattr(request.state, "mcp_user_id", None))
        # LUM-291 — scopes default None (unrestricted): JWT/legacy paths never
        # set request.state.mcp_scopes, so getattr leaves the ContextVar at None.
        scopes_reset = _set_current_mcp_scopes(getattr(request.state, "mcp_scopes", None))
        try:
            return await call_next(request)
        finally:
            _reset_current_mcp_scopes(scopes_reset)
            _reset_current_mcp_user_id(user_id_reset)
            _reset_current_mcp_token_id(token_id_reset)
            _reset_current_bearer(bearer_reset)

    if request.url.path in SPEAKER_PATHS:
        rejection = _check_speaker_bearer(request)
        if rejection is not None:
            return rejection
        return await call_next(request)

    rule = _device_key_rule(request)
    if rule is not None:
        # Both modes: a revoked device key must stop working with sign-in off too.
        ctx = _device_key_context(request, rule)
        if isinstance(ctx, JSONResponse):
            return ctx
        request.state.user = ctx
        if rule.scope == CAPTURE_WRITE_SCOPE:
            request.state.phone_key = True  # own notes and photos only (routes/api_v1/captures.py)
        return await call_next(request)

    if not auth_enabled():
        request.state.user = UserContext()
        return await call_next(request)

    # AUTH_ENABLED=true from here on.
    if _path_is_bypassed(request.url.path):
        # No user attached for the bypass paths — handlers know to read
        # credentials from the request directly.
        return await call_next(request)

    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not token:
        return JSONResponse(status_code=401, content={"error": "missing token"})

    payload = verify_token(token)
    if not payload:
        return JSONResponse(status_code=401, content={"error": "invalid token"})

    try:
        rejection = jwt_revocation_failure_reason(payload)
    except SessionCheckUnavailable:
        return _auth_check_unavailable()
    if rejection is not None:
        return JSONResponse(status_code=401, content={"error": rejection})

    role = payload.get("role", "user")
    if role not in ("admin", "user"):
        # Strict typing — never silently demote an unknown role to "user".
        return JSONResponse(status_code=401, content={"error": "invalid role"})

    allows_shared = payload.get("allows_shared", True)
    if allows_shared is False or allows_shared == 0:
        as_flag: bool | None = False
    else:
        as_flag = True if "allows_shared" in payload else None

    request.state.user = UserContext(
        user_id=payload["sub"],
        is_authenticated=True,
        role=role,
        allows_shared=as_flag,
    )
    _maybe_touch_last_seen(payload["sub"])  # LUM-334 — throttled, fire-and-forget
    return await call_next(request)


def get_user(request: Request) -> UserContext:
    """Convenience: extracts user context set by ``auth_middleware``."""
    return getattr(request.state, "user", UserContext())
