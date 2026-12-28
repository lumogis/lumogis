# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Auth browser sessions (`auth_sessions` table) — refresh rotation, reuse detection.

See LUM-29 plan. Mirrors ``mcp_tokens`` patterns (SHA-256 of full bearer,
audit via ``write_audit``, cascade revocation). Pure service layer — no FastAPI imports.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from typing import NamedTuple

from actions.audit import write_audit
from models.actions import AuditEntry

import config

_log = logging.getLogger(__name__)

ACTION_SESSION_MINTED = "__session__.minted"
ACTION_SESSION_REVOKED = "__session__.revoked"
ACTION_SESSION_ADMIN_REVOKED = "__session__.admin_revoked"
ACTION_SESSION_CASCADE_REVOKED = "__session__.cascade_revoked"
ACTION_SESSION_REUSE_DETECTED = "__session__.reuse_detected"

SETTINGS_KEY_INSTANCE_SALT = "lumogis.sessions.instance_salt"

_INSTANCE_SALT_LOCK = threading.Lock()
_INSTANCE_SALT_CACHED: str | None = None


def invalidate_instance_salt_cache_for_tests() -> None:
    """Test-only helper: reset module salt cache."""
    global _INSTANCE_SALT_CACHED
    with _INSTANCE_SALT_LOCK:
        _INSTANCE_SALT_CACHED = None


def _emit_audit(
    action: str,
    *,
    user_id: str,
    input_summary: dict | None = None,
    result_summary: dict | None = None,
) -> None:
    try:
        write_audit(
            AuditEntry(
                action_name=action,
                connector="auth",
                mode="system",
                input_summary=json.dumps(input_summary or {}, default=str),
                result_summary=json.dumps(result_summary or {}, default=str),
                executed_at=datetime.now(timezone.utc),
                user_id=user_id,
            )
        )
    except Exception:
        _log.exception("auth_sessions audit write for %s failed", action)


def _hash_refresh_plaintext(refresh_jwt: str) -> str:
    return hashlib.sha256(refresh_jwt.encode("ascii")).hexdigest()


def ensure_instance_salt() -> str:
    """Return the household instance salt from ``app_settings`` (lazy-created)."""
    global _INSTANCE_SALT_CACHED
    with _INSTANCE_SALT_LOCK:
        if _INSTANCE_SALT_CACHED:
            return _INSTANCE_SALT_CACHED
        ms = config.get_metadata_store()
        row = ms.fetch_one(
            "SELECT value FROM app_settings WHERE key = %s",
            (SETTINGS_KEY_INSTANCE_SALT,),
        )
        if row and row.get("value"):
            _INSTANCE_SALT_CACHED = str(row["value"])
            return _INSTANCE_SALT_CACHED
        salt = secrets.token_hex(32)
        ms.execute(
            "INSERT INTO app_settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
            (SETTINGS_KEY_INSTANCE_SALT, salt),
        )
        row2 = ms.fetch_one(
            "SELECT value FROM app_settings WHERE key = %s",
            (SETTINGS_KEY_INSTANCE_SALT,),
        )
        if not row2 or not row2.get("value"):
            raise RuntimeError("auth_sessions: could not persist instance salt")
        _INSTANCE_SALT_CACHED = str(row2["value"])
        return _INSTANCE_SALT_CACHED


def fingerprint_hashes(
    *,
    normalized_ip: str,
    user_agent: str,
    salt: str | None = None,
) -> tuple[str, str]:
    """Return ``(ip_hash, ua_hash)`` as SHA-256 hex strings."""
    eff_salt = salt if salt is not None else ensure_instance_salt()
    ip_raw = normalized_ip.encode("utf-8", errors="replace")
    ua_raw = user_agent.encode("utf-8", errors="replace")
    ip_h = hashlib.sha256(eff_salt.encode("ascii") + b"\x00" + ip_raw).hexdigest()
    ua_h = hashlib.sha256(eff_salt.encode("ascii") + b"\x00" + ua_raw).hexdigest()
    return ip_h, ua_h


_WS_RE = re.compile(r"\s+")


def compute_device_label(user_agent: str, *, utc_now: datetime) -> str:
    """§device_label: Mobile/Desktop/Unknown · YYYYMMDD-HHmm UTC."""
    raw = user_agent.strip()[:256]
    collapsed = _WS_RE.sub(" ", raw)
    ua_lower = collapsed.lower()
    mobile_markers = (
        "mobile",
        "android",
        "iphone",
        "ipad",
        "ipod",
    )
    if not collapsed:
        base = "Unknown client"
    elif any(m in ua_lower for m in mobile_markers):
        base = "Mobile"
    else:
        base = "Desktop"
    suffix = utc_now.astimezone(timezone.utc).strftime("%Y%m%d-%H%M")
    return f"{base} · {suffix}"


class AuthSessionRow(NamedTuple):
    id: str
    user_id: str
    family_id: str
    refresh_token_hash: str
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime
    revoked_at: datetime | None
    device_label: str
    ip_hash: str
    ua_hash: str


def _row_to_nt(row: dict) -> AuthSessionRow:
    return AuthSessionRow(
        id=row["id"],
        user_id=row["user_id"],
        family_id=row["family_id"],
        refresh_token_hash=row["refresh_token_hash"],
        created_at=row["created_at"],
        last_used_at=row.get("last_used_at"),
        expires_at=row["expires_at"],
        revoked_at=row.get("revoked_at"),
        device_label=row["device_label"],
        ip_hash=row["ip_hash"],
        ua_hash=row["ua_hash"],
    )


def insert_login_session(
    *,
    session_id: str,
    user_id: str,
    refresh_jwt: str,
    expires_at: datetime,
    device_label: str,
    ip_hash: str,
    ua_hash: str,
) -> str:
    """Create a fresh session row; ``family_id`` equals ``id`` (== ``session_id``) on login."""
    ms = config.get_metadata_store()
    rf_hash = _hash_refresh_plaintext(refresh_jwt)
    ms.execute(
        "INSERT INTO auth_sessions "
        "(id, user_id, family_id, refresh_token_hash, expires_at, "
        "device_label, ip_hash, ua_hash) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (session_id, user_id, session_id, rf_hash, expires_at, device_label, ip_hash, ua_hash),
    )
    _emit_audit(
        ACTION_SESSION_MINTED,
        user_id=user_id,
        input_summary={"session_id": session_id, "user_id": user_id},
        result_summary={"family_id": session_id},
    )
    return session_id


def session_family_state(session_id: str, user_id: str) -> tuple[str | None, bool]:
    """Return ``(family_id, live)`` for the session row an access token names.

    ``live`` is True while the row's refresh family still has an unrevoked row
    (LUM-955). The named row itself is normally revoked: each refresh moves the
    family to a new row in one transaction, so a reader never sees a family
    between two rows. A missing or foreign row is ``(None, False)``.

    No partial index on live rows: a family grows by one row per refresh, and a
    year of constant use (35,000 rows) measured 5 ms, at most once per cache TTL.
    """
    ms = config.get_metadata_store()
    row = ms.fetch_one(
        "SELECT s.family_id, EXISTS ("
        "SELECT 1 FROM auth_sessions f "
        "WHERE f.family_id = s.family_id AND f.revoked_at IS NULL"
        ") AS family_live "
        "FROM auth_sessions s WHERE s.id = %s AND s.user_id = %s",
        (session_id, user_id),
    )
    if row is None:
        return None, False
    return row["family_id"], bool(row["family_live"])


class RefreshError(Exception):
    """Invalid refresh presentation (caller maps to HTTP 401)."""


class RefreshReuseError(Exception):
    """Rotated refresh replay — family revoked; HTTP 401."""


def rotate_refresh(
    *,
    user_id: str,
    jti: str,
    refresh_jwt: str,
    refresh_ttl_seconds: int,
    keep_signed_in: bool = True,
    utc_now: datetime | None = None,
) -> tuple[str, str, int]:
    """Validate hashed refresh row keyed by ``jti`` and rotate.

    The route must verify refresh JWT signature/expiry first. Returns
    ``(new_session_id, new_refresh_jwt, token_version_for_access)``.

    Raises:
        RefreshError: unknown JTI/hash/expired/malformed.
        RefreshReuseError: reuse detection revoked the family (audit emitted).
    """
    now = utc_now or datetime.now(timezone.utc)
    ms = config.get_metadata_store()

    row = ms.fetch_one(
        "SELECT * FROM auth_sessions WHERE id = %s AND user_id = %s",
        (jti, user_id),
    )
    if row is None:
        raise RefreshError("invalid refresh token")

    sess = _row_to_nt(row)
    presented_hash = _hash_refresh_plaintext(refresh_jwt)

    # Reuse detection: row revoked but JWT still verifies
    if sess.revoked_at is not None:
        if not hmac.compare_digest(presented_hash, sess.refresh_token_hash):
            raise RefreshError("invalid refresh token")
        _handle_reuse(ms, sess)
        raise RefreshReuseError("refresh token reused")

    if sess.expires_at < now:
        raise RefreshError("invalid refresh token")

    if not hmac.compare_digest(presented_hash, sess.refresh_token_hash):
        raise RefreshError("invalid refresh token")

    new_id = uuid.uuid4().hex
    # Local import: avoid import cycle at module load (`auth` does not import this module).
    from auth import mint_refresh_token

    new_refresh = mint_refresh_token(user_id, new_id, keep_signed_in=keep_signed_in)
    new_hash = _hash_refresh_plaintext(new_refresh)
    new_expires = datetime.now(timezone.utc) + timedelta(seconds=refresh_ttl_seconds)

    # LUM-896: the checks above ran outside any transaction, so a password
    # change or "log out everywhere" (``services.users.revoke_credentials_in_transaction``)
    # may have committed since. Everything that decides "this refresh may
    # still rotate" is therefore re-done inside the transaction:
    #
    # 1. ``FOR SHARE`` on the ``users`` row. The revoke takes that row's lock
    #    first (its ``token_version`` bump, D9), so the two serialise on it:
    #    a revoke already in flight makes us wait and then read its new
    #    version; a revoke that starts after us waits for our commit, and its
    #    ``UPDATE auth_sessions … WHERE user_id`` then sees (and revokes) the
    #    row we insert. Locking ``users`` before ``auth_sessions`` keeps the
    #    revoke's lock order, so the two cannot deadlock.
    # 2. Revoke the presented row with ``RETURNING``. No row back means it was
    #    revoked after our read (by the revoke, or by a concurrent refresh of
    #    the same cookie) and the refresh must fail, not mint a live session.
    #    Two tabs refreshing one cookie at the same instant used to both win
    #    (forking the family); the loser now gets a 401 and the route clears
    #    its cookie. A slightly later loser already hit reuse detection above,
    #    which is harsher, so this is no new failure mode for the Web client.
    #    Not treated as reuse (audit #2 ID-008's suggested fix): the loser of
    #    a cascade race would log a false reuse_detected, and two tabs racing
    #    would lose the whole family. Revisit per ADR 252 if a racing replay
    #    of a stolen cookie must also revoke the winner's child.
    with ms.transaction():
        user_row = ms.fetch_one(
            "SELECT token_version FROM users WHERE id = %s FOR SHARE",
            (user_id,),
        )
        if user_row is None:
            raise RefreshError("invalid refresh token")
        token_version = int(user_row["token_version"])

        consumed = ms.fetch_one(
            "UPDATE auth_sessions SET revoked_at = NOW() "
            "WHERE id = %s AND revoked_at IS NULL RETURNING id",
            (jti,),
        )
        if consumed is None:
            raise RefreshError("invalid refresh token")

        ms.execute(
            "INSERT INTO auth_sessions "
            "(id, user_id, family_id, refresh_token_hash, expires_at, device_label, "
            "ip_hash, ua_hash) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                new_id,
                user_id,
                sess.family_id,
                new_hash,
                new_expires,
                sess.device_label,
                sess.ip_hash,
                sess.ua_hash,
            ),
        )

    # No sid cache invalidation: the family stays live, and so do the access
    # tokens other tabs hold for its earlier rows (LUM-955).
    return new_id, new_refresh, token_version


def _revoke_family(ms, *, user_id: str, family_id: str) -> list[dict]:
    """Revoke every live row of one refresh family; returns the rows it revoked.

    One family is one sign-in on one device, and the access-token check asks
    about the family (LUM-955), so ending a session means ending its family.
    Locks the ``users`` row first, like ``revoke_credentials_in_transaction``
    (ADR 252): a rotation in flight commits before this ``UPDATE`` takes its
    snapshot, so the row it inserted is revoked too.
    """
    with ms.transaction():
        ms.fetch_one("SELECT id FROM users WHERE id = %s FOR UPDATE", (user_id,))
        rows = list(
            ms.fetch_all(
                "UPDATE auth_sessions SET revoked_at = NOW() "
                "WHERE family_id = %s AND revoked_at IS NULL RETURNING *",
                (family_id,),
            )
        )

    from auth import invalidate_session_family_cache

    invalidate_session_family_cache(family_id)
    return rows


def _handle_reuse(ms, sess: AuthSessionRow) -> None:
    """Revoke all active rows sharing ``family_id``; emit audits."""
    uid = sess.user_id
    fam = sess.family_id
    jti = sess.id

    revoked_rows = _revoke_family(ms, user_id=uid, family_id=fam)

    _log.warning(
        "session reuse detected user_id=%s family_id=%s presented_jti=%s",
        uid,
        fam,
        jti,
    )

    acting = uid
    try:
        _emit_audit(
            ACTION_SESSION_REUSE_DETECTED,
            user_id=acting,
            input_summary={"user_id": uid, "family_id": fam, "presented_jti": jti},
            result_summary={"revoked_session_count": len(revoked_rows)},
        )
    except Exception:
        pass

    for r in revoked_rows:
        sid = r["id"]
        try:
            _emit_audit(
                ACTION_SESSION_CASCADE_REVOKED,
                user_id=acting,
                input_summary={
                    "session_id": sid,
                    "reason": ACTION_SESSION_REUSE_DETECTED,
                },
                result_summary={"revoked_at": r.get("revoked_at")},
            )
        except Exception:
            pass


def revoke_session_for_user(*, session_id: str, user_id: str) -> AuthSessionRow | None:
    """End the sign-in ``session_id`` belongs to, if owned by ``user_id``.

    ``session_id`` may name a row a refresh has since replaced (a session list
    loaded a moment ago, or a sign-out racing another tab's refresh): the whole
    family is revoked, so that still ends the session. Returns the named row
    after the revoke, or ``None`` when it is not the caller's.
    """
    ms = config.get_metadata_store()
    row = ms.fetch_one(
        "SELECT * FROM auth_sessions WHERE id = %s AND user_id = %s",
        (session_id, user_id),
    )
    if row is None:
        return None
    if not _revoke_family(ms, user_id=user_id, family_id=row["family_id"]):
        return _row_to_nt(row)  # this sign-in had already ended
    row2 = ms.fetch_one("SELECT * FROM auth_sessions WHERE id = %s", (session_id,))
    if row2 is None:
        return None
    acting = user_id
    try:
        _emit_audit(
            ACTION_SESSION_REVOKED,
            user_id=acting,
            input_summary={"session_id": session_id, "user_id": user_id},
            result_summary={"revoked_at": row2.get("revoked_at")},
        )
    except Exception:
        pass
    return _row_to_nt(row2)


def list_active_sessions_for_user(user_id: str) -> list[AuthSessionRow]:
    ms = config.get_metadata_store()
    rows = ms.fetch_all(
        # SCOPE-EXEMPT: auth_sessions has no memory scope — reads are owner-scoped by user_id.
        "SELECT * FROM auth_sessions WHERE user_id = %s AND revoked_at IS NULL "
        "ORDER BY created_at DESC LIMIT 100",
        (user_id,),
    )
    return [_row_to_nt(r) for r in rows]


def list_sessions_for_admin(user_id: str) -> list[AuthSessionRow]:
    """Same as user list (admin path — router enforces admin)."""
    return list_active_sessions_for_user(user_id)


def revoke_session_admin(
    *,
    target_user_id: str,
    session_id: str,
    admin_user_id: str,
) -> AuthSessionRow | None:
    """:func:`revoke_session_for_user`, by an admin for another member."""
    ms = config.get_metadata_store()
    row = ms.fetch_one(
        "SELECT * FROM auth_sessions WHERE id = %s AND user_id = %s",
        (session_id, target_user_id),
    )
    if row is None:
        return None
    if not _revoke_family(ms, user_id=target_user_id, family_id=row["family_id"]):
        return _row_to_nt(row)  # this sign-in had already ended
    row2 = ms.fetch_one("SELECT * FROM auth_sessions WHERE id = %s", (session_id,))
    if row2 is None:
        return None
    try:
        _emit_audit(
            ACTION_SESSION_ADMIN_REVOKED,
            user_id=admin_user_id,
            input_summary={
                "session_id": session_id,
                "target_user_id": target_user_id,
            },
            result_summary={"revoked_at": row2.get("revoked_at")},
        )
    except Exception:
        pass
    return _row_to_nt(row2)


def revoke_all_active_in_transaction_for_user(ms, user_id: str) -> list[dict]:
    """Inside an existing caller transaction: revoke every active auth session."""
    rows = ms.fetch_all(
        # SCOPE-EXEMPT: auth_sessions has no memory scope — revocation is owner user_id only.
        "UPDATE auth_sessions SET revoked_at = NOW() "
        "WHERE user_id = %s AND revoked_at IS NULL RETURNING *",
        (user_id,),
    )
    return list(rows)


def bump_token_version_in_transaction(ms, user_id: str) -> int:
    """Inside caller transaction: bump token_version, return new value."""
    ver_row = ms.fetch_one(
        "UPDATE users SET token_version = token_version + 1 WHERE id = %s RETURNING token_version",
        (user_id,),
    )
    if ver_row is None:
        raise RuntimeError("bump_token_version_in_transaction: user missing")
    return int(ver_row["token_version"])


def emit_session_rows_cascade_audits(*, acting_user_id: str, revoked_rows: list[dict]) -> None:
    """Post-commit: one audit row per revoked session."""
    for r in revoked_rows:
        try:
            _emit_audit(
                ACTION_SESSION_CASCADE_REVOKED,
                user_id=acting_user_id,
                input_summary={
                    "session_id": r["id"],
                    "owner_user_id": r.get("user_id"),
                },
                result_summary={"revoked_at": r.get("revoked_at")},
            )
        except Exception:
            pass
