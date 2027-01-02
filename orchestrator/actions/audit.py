# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Audit log — append-only record of action executions.

audit_log is distinct from action_log:
  action_log  — permission checks for tool calls via services/tools.py
  audit_log   — action execution and reversibility via actions/executor.py

No UPDATE or DELETE methods are provided intentionally.
"""

import json
import logging
from datetime import datetime
from datetime import timezone
from typing import Optional

import structlog
from models.actions import AuditEntry
from services.audit_taxonomy import SPEAKER_DEVICE_SWITCHED
from services.audit_taxonomy import action_names_for_event_type
from services.audit_taxonomy import apply_predicate_to_sql
from services.speaker import SPEAKER_USER_ID

import config

_log = logging.getLogger(__name__)


def _audit_logger():
    """Return the stdlib-bridged structlog logger for audit events.

    Resolved per call (NOT cached at module import) so that
    ``structlog.testing.capture_logs()`` in tests can intercept
    ``audit.executed`` / ``audit.write_failed`` events that fire from
    inside the ``with capture_logs()`` block. The dedicated logger
    name ``lumogis.audit`` lets log-aggregation rules pin on the
    audit-mirror channel without scraping the module path. The mirror
    NEVER emits payload bodies (input_summary / result_summary /
    reverse_token / reverse_action) — those stay in the Postgres
    audit_log row, cross-referenced via ``audit_id``.
    """
    return structlog.get_logger("lumogis.audit")


# Six services keep a private ``_emit_audit`` wrapper around this function
# (auth_sessions, mcp_tokens, user_invites, system_mail, _credential_internals,
# password_reset; connector_credentials goes through _credential_internals'
# copy). New callers use ``write_audit``
# directly, as services/home_dns does (LUM-331); converge the wrappers when
# one of those files is next reworked.
def write_audit(entry: AuditEntry, reverse_token: Optional[str] = None) -> Optional[int]:
    """Insert an AuditEntry into audit_log. Returns the row id, or None on failure.

    On success, mirrors a single ``audit.executed`` structured event to
    stdout with cross-reference fields (``audit_id``, ``user_id``,
    ``action_name``, ``connector``, ``mode``, ``is_reversible``). Payload
    bodies stay in the DB row.
    """
    try:
        ms = config.get_metadata_store()
        row = ms.fetch_one(
            "INSERT INTO audit_log "
            "(user_id, action_name, connector, mode, input_summary, result_summary, "
            "reverse_token, reverse_action, executed_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s) "
            "RETURNING id",
            (
                entry.user_id,
                entry.action_name,
                entry.connector,
                entry.mode,
                entry.input_summary,
                entry.result_summary,
                reverse_token,
                json.dumps(entry.reverse_action) if entry.reverse_action else None,
                entry.executed_at or datetime.now(timezone.utc),
            ),
        )
        audit_id = row["id"] if row else None
        if audit_id is not None:
            _audit_logger().info(
                "audit.executed",
                audit_id=audit_id,
                user_id=entry.user_id,
                action_name=entry.action_name,
                connector=entry.connector,
                mode=entry.mode,
                is_reversible=bool(reverse_token),
            )
        return audit_id
    except Exception as exc:
        # NEVER include the AuditEntry payload (input_summary /
        # result_summary / reverse_action) in the failure event — the
        # whole reason the row failed to land may be that one of those
        # fields was malformed, and the redaction processor cannot reason
        # about every connector's payload shape. Keep stdout minimal;
        # the operator who needs more re-runs with DEBUG logging.
        _audit_logger().error(
            "audit.write_failed",
            error=type(exc).__name__,
            message=str(exc),
        )
        return None


def _audit_filter_conditions(
    *,
    user_id: str,
    connector: Optional[str] = None,
    action_type: Optional[str] = None,
    event_type: Optional[str] = None,
    after: Optional[datetime] = None,
    before: Optional[datetime] = None,
    exclude_actions: tuple[str, ...] = (),
    household: bool = False,
) -> tuple[list[str], list]:
    conditions = ["user_id = %s"]
    params: list = [user_id]
    if household:
        # LUM-1214: plus what the speakers switched, which every member sees.
        conditions = ["(user_id = %s OR (user_id = %s AND action_name = %s))"]
        params += [SPEAKER_USER_ID, SPEAKER_DEVICE_SWITCHED]

    if connector:
        conditions.append("connector = %s")
        params.append(connector)
    if action_type:
        conditions.append("action_name LIKE %s")
        params.append(f"%{action_type}%")
    if event_type:
        predicate = action_names_for_event_type(event_type)
        if predicate is None:
            return [], []
        apply_predicate_to_sql(predicate, conditions, params)
    if after is not None:
        conditions.append("executed_at >= %s")
        params.append(after)
    if before is not None:
        conditions.append("executed_at <= %s")
        params.append(before)
    if exclude_actions:
        # Placeholders only; the names are bound values (LUM-1038).
        conditions.append(f"action_name NOT IN ({', '.join(['%s'] * len(exclude_actions))})")
        params.extend(exclude_actions)

    return conditions, params


def get_audit(
    connector: Optional[str] = None,
    action_type: Optional[str] = None,
    event_type: Optional[str] = None,
    after: Optional[datetime] = None,
    before: Optional[datetime] = None,
    *,
    user_id: str,
    limit: int = 50,
    offset: int = 0,
    exclude_actions: tuple[str, ...] = (),
    household: bool = False,
) -> list[dict]:
    """Fetch recent audit log entries with optional filters and pagination.

    Phase 3: ``user_id`` is keyword-only and required. The audit log is
    a per-user record; never bulk-return everyone's actions because a
    caller forgot to scope. ``household=True`` adds the speakers' switch rows.
    """
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("get_audit: user_id (keyword-only) is required")

    conditions, params = _audit_filter_conditions(
        user_id=user_id,
        connector=connector,
        action_type=action_type,
        event_type=event_type,
        after=after,
        before=before,
        exclude_actions=exclude_actions,
        household=household,
    )
    if event_type and not conditions:
        return []

    params.extend([limit, offset])
    where = " AND ".join(conditions)

    try:
        ms = config.get_metadata_store()
        return ms.fetch_all(
            f"SELECT id, action_name, connector, mode, input_summary, result_summary, "
            f"reverse_token, reverse_action, executed_at, reversed_at, scope "
            f"FROM audit_log WHERE {where} ORDER BY executed_at DESC LIMIT %s OFFSET %s",
            tuple(params),
        )
    except Exception as exc:
        _log.error("audit fetch error: %s", exc)
        return []


def get_audit_after_id(
    connector: Optional[str] = None,
    action_type: Optional[str] = None,
    event_type: Optional[str] = None,
    after: Optional[datetime] = None,
    before: Optional[datetime] = None,
    *,
    user_id: str,
    after_id: int = 0,
    limit: int = 50,
    exclude_actions: tuple[str, ...] = (),
    household: bool = False,
) -> list[dict]:
    """Fetch audit rows with ``id > after_id``, ascending, for live-tail polling."""
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("get_audit_after_id: user_id (keyword-only) is required")

    conditions, params = _audit_filter_conditions(
        user_id=user_id,
        connector=connector,
        action_type=action_type,
        event_type=event_type,
        after=after,
        before=before,
        exclude_actions=exclude_actions,
        household=household,
    )
    if event_type and not conditions:
        return []

    conditions.append("id > %s")
    params.append(after_id)
    params.append(limit)
    where = " AND ".join(conditions)

    try:
        ms = config.get_metadata_store()
        return ms.fetch_all(
            f"SELECT id, action_name, connector, mode, input_summary, result_summary, "
            f"reverse_token, reverse_action, executed_at, reversed_at, scope "
            f"FROM audit_log WHERE {where} ORDER BY id ASC LIMIT %s",
            tuple(params),
        )
    except Exception as exc:
        _log.error("audit after_id fetch error: %s", exc)
        return []


def count_audit(
    connector: Optional[str] = None,
    action_type: Optional[str] = None,
    event_type: Optional[str] = None,
    after: Optional[datetime] = None,
    before: Optional[datetime] = None,
    *,
    user_id: str,
    exclude_actions: tuple[str, ...] = (),
    household: bool = False,
) -> int:
    """Count audit rows matching the same filters as :func:`get_audit`."""
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("count_audit: user_id (keyword-only) is required")

    conditions, params = _audit_filter_conditions(
        user_id=user_id,
        connector=connector,
        action_type=action_type,
        event_type=event_type,
        after=after,
        before=before,
        exclude_actions=exclude_actions,
        household=household,
    )
    if event_type and not conditions:
        return 0

    where = " AND ".join(conditions)

    try:
        ms = config.get_metadata_store()
        row = ms.fetch_one(f"SELECT COUNT(*) AS cnt FROM audit_log WHERE {where}", tuple(params))
        return int(row["cnt"]) if row else 0
    except Exception as exc:
        _log.error("audit count error: %s", exc)
        return 0


def claim_reversal(reverse_token: str, *, user_id: str) -> datetime | None:
    """Atomically claim the one reversal of the caller's audit entry.

    Sets ``reversed_at`` and returns it, or returns ``None`` when another request
    already holds or finished the reversal. Database errors propagate: a caller
    that cannot claim must not run the reverse action.
    """
    row = config.get_metadata_store().fetch_one(
        "UPDATE audit_log SET reversed_at = clock_timestamp() "
        "WHERE reverse_token = %s AND user_id = %s AND reversed_at IS NULL "
        "RETURNING reversed_at",
        (reverse_token, user_id),
    )
    return row["reversed_at"] if row else None


def release_reversal(reverse_token: str, *, user_id: str, claimed_at: datetime) -> None:
    """Give back a claim whose reverse action failed, so the user can try again.

    Matches on ``claimed_at`` so it can only undo its own claim. Never raises: the
    caller is already reporting the reverse action's failure.
    """
    try:
        config.get_metadata_store().execute(
            "UPDATE audit_log SET reversed_at = NULL "
            "WHERE reverse_token = %s AND user_id = %s AND reversed_at = %s",
            (reverse_token, user_id, claimed_at),
        )
    except Exception as exc:
        _log.error("release_reversal error: %s", exc)
