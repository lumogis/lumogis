# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The speaker credential: ``lspk_`` bearer tokens, one per Home Assistant (LUM-907).

Same shape as the MCP token (``services.bearer_tokens``), its own table and verify path: a speaker
token never runs as a member. A storage error **raises** :class:`SpeakerTokenStoreError` (the
middleware answers 503): reading "the database is down" as "invalid token" would send a household's
speakers into a loop of 401s that look like a revoked credential.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone

import permissions
from actions.audit import write_audit
from models.actions import AuditEntry
from models.notifications import NotificationType
from services.speaker import MAX_ACTIVE_TOKENS
from services.speaker import SPEAKER_USER_ID

import config
from services import bearer_tokens

_log = logging.getLogger(__name__)

TAG = "lspk_"
BODY_BYTES = 28
LOOKUP_LEN = 16
STAMP_EVERY_SEC = 60
CONNECTOR = "homeassistant"


class SpeakerTokenStoreError(Exception):
    """The token table could not be read; this is neither "valid" nor "invalid"."""


class TooManyTokens(Exception):
    """``MAX_ACTIVE_TOKENS`` active tokens already exist."""


@dataclass(frozen=True)
class SpeakerToken:
    id: str
    label: str
    created_at: datetime
    last_used_at: datetime | None


def _row(row: dict) -> SpeakerToken:
    return SpeakerToken(
        id=str(row["id"]),
        label=row["label"],
        created_at=row["created_at"],
        last_used_at=row.get("last_used_at"),
    )


def _audit(action: str, *, actor: str, summary: dict) -> None:
    """One audit row; a failed write is logged and never undoes the mint or the revoke."""
    try:
        write_audit(
            AuditEntry(
                action_name=action,
                connector="speaker",
                mode="system",
                input_summary=json.dumps(summary, default=str),
                result_summary="{}",
                executed_at=datetime.now(timezone.utc),
                user_id=actor,
            )
        )
    except Exception:  # noqa: BLE001
        _log.exception("audit write for %s failed", action)


def mint(label: str, *, actor_user_id: str) -> tuple[SpeakerToken, str]:
    """A fresh token and its plaintext (shown once). Raises :class:`TooManyTokens`."""
    label = (label or "").strip()
    if not 1 <= len(label) <= 60:
        raise ValueError("label must be 1 to 60 characters")
    ms = config.get_metadata_store()
    active = ms.fetch_one("SELECT count(*) AS n FROM speaker_tokens WHERE revoked_at IS NULL")
    if active and int(active["n"]) >= MAX_ACTIVE_TOKENS:
        raise TooManyTokens
    plaintext, prefix = bearer_tokens.generate(TAG, body_bytes=BODY_BYTES, lookup_len=LOOKUP_LEN)
    row = ms.fetch_one(
        "INSERT INTO speaker_tokens (token_prefix, token_hash, label, created_by) "
        "VALUES (%s, %s, %s, %s) RETURNING *",
        (prefix, bearer_tokens.hash_token(plaintext), label, actor_user_id),
    )
    _ensure_principal_mode()
    token = _row(row)
    _audit(
        "__speaker_token__.minted", actor=actor_user_id, summary={"id": token.id, "label": label}
    )
    return token, plaintext


def _ensure_principal_mode() -> None:
    """The principal may operate devices unless an admin chose otherwise (DO when no row exists)."""
    ms = config.get_metadata_store()
    ms.execute(
        "INSERT INTO connector_permissions (user_id, connector, mode) VALUES (%s, %s, 'DO') "
        "ON CONFLICT (user_id, connector) DO NOTHING",
        (SPEAKER_USER_ID, CONNECTOR),
    )
    permissions.invalidate_cache(SPEAKER_USER_ID, CONNECTOR)


def verify(presented: str) -> SpeakerToken | None:
    """The token for a presented bearer, or ``None``. Raises :class:`SpeakerTokenStoreError`.

    The maker is checked at use: a token works only while the account that made it exists, is
    enabled and is an admin. The account-state cascade revokes it too; this covers a token made
    by a request in flight during that change, and ones orphaned before the cascade existed.
    """
    if not isinstance(presented, str) or not presented.startswith(TAG):
        return None
    try:
        presented.encode("ascii")
    except UnicodeEncodeError:
        return None
    body = presented[len(TAG) :]
    if len(body) < LOOKUP_LEN:
        return None
    try:
        row = config.get_metadata_store().fetch_one(
            "SELECT t.* FROM speaker_tokens t "
            "JOIN users u ON u.id = t.created_by AND u.role = 'admin' AND u.disabled = FALSE "
            "WHERE t.token_prefix = %s AND t.revoked_at IS NULL",
            (body[:LOOKUP_LEN],),
        )
    except Exception as exc:
        _log.error("speaker token lookup failed: %s", type(exc).__name__)
        raise SpeakerTokenStoreError from None
    if row is None:
        return None
    if not bearer_tokens.matches(bearer_tokens.hash_token(presented), row["token_hash"]):
        _log.warning("speaker token prefix hit with hash mismatch; token_id=%s", row["id"])
        return None
    _stamp(str(row["id"]))
    return _row(row)


def _stamp(token_id: str) -> None:
    try:
        config.get_metadata_store().execute(
            "UPDATE speaker_tokens SET last_used_at = now() WHERE id = %s AND "
            "(last_used_at IS NULL OR last_used_at < now() - make_interval(secs => %s))",
            (token_id, STAMP_EVERY_SEC),
        )
    except Exception as exc:  # noqa: BLE001 — a missed stamp is cosmetic
        _log.warning("speaker token stamp failed: %s", type(exc).__name__)


def list_tokens() -> list[SpeakerToken]:
    rows = config.get_metadata_store().fetch_all(
        "SELECT * FROM speaker_tokens WHERE revoked_at IS NULL ORDER BY created_at DESC"
    )
    return [_row(r) for r in rows]


def revoke(token_id: str, *, actor_user_id: str) -> bool:
    """Revoke one token. ``False`` when there is no such active token."""
    try:
        uuid.UUID(token_id)
    except (ValueError, AttributeError, TypeError):
        return False
    row = config.get_metadata_store().fetch_one(
        "UPDATE speaker_tokens SET revoked_at = now(), revoked_by = %s "
        "WHERE id = %s AND revoked_at IS NULL RETURNING id, label",
        (actor_user_id, token_id),
    )
    if row is None:
        return False
    _audit(
        "__speaker_token__.revoked",
        actor=actor_user_id,
        summary={"id": str(row["id"]), "label": row["label"]},
    )
    return True


def revoke_all_made_by(ms, user_id: str, *, by_user_id: str | None = None) -> list[dict]:
    """End every speaker token this account made, in the caller's transaction (LUM-31).

    For an account that stops being an admin or changes hands. A forgotten password keeps them:
    they belong to the household's speakers. Returns the ended tokens as ``{"id", "label"}``;
    the caller passes them to :func:`announce_ended` after the commit.
    """
    rows = ms.fetch_all(
        "UPDATE speaker_tokens SET revoked_at = now(), revoked_by = %s "
        "WHERE created_by = %s AND revoked_at IS NULL RETURNING id, label",
        (by_user_id or user_id, user_id),
    )
    return [{"id": str(r["id"]), "label": r["label"]} for r in rows or []]


def announce_ended(ended: list[dict], *, actor_user_id: str) -> None:
    """Audit each ended token and tell the admins once. Never raises."""
    if not ended:
        return
    for token in ended:
        _audit(
            "__speaker_token__.revoked",
            actor=actor_user_id,
            summary={"id": token["id"], "label": token["label"], "cascade": True},
        )
    try:
        from services.speaker import identity_log

        identity_log.tell_admins(
            NotificationType.SPEAKER_TOKEN_ENDED,
            "A speaker token has stopped working. "
            "If your speakers no longer answer, make a new one in Lumogis.",
        )
    except Exception:  # noqa: BLE001
        _log.exception("speaker token: telling the admins failed")


def end_orphans() -> int:
    """End tokens whose maker is gone, disabled or no longer an admin; tell the admins.

    Runs beside the account-state cascade: both update only unrevoked rows, so each token is
    ended and announced once.
    """
    rows = config.get_metadata_store().fetch_all(
        "UPDATE speaker_tokens t SET revoked_at = now(), revoked_by = %s "
        "WHERE t.revoked_at IS NULL AND NOT EXISTS (SELECT 1 FROM users u "
        "WHERE u.id = t.created_by AND u.role = 'admin' AND u.disabled = FALSE) "
        "RETURNING id, label",
        (SPEAKER_USER_ID,),
    )
    ended = [{"id": str(r["id"]), "label": r["label"]} for r in rows or []]
    announce_ended(ended, actor_user_id=SPEAKER_USER_ID)
    return len(ended)
