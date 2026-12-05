# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Consolidation advisory-lock singleton per (scope_owner, entity_type) — LUM-358.

Cross-process coalescing via ``pg_try_advisory_lock`` on a **dedicated** checkout
connection (mirrors ``signals/digest.py`` / ADR 022). In-process coalescing is
APScheduler ``max_instances=1, coalesce=True`` (LUM-109 owns scheduler config).

**Hold the lock handle only for the fast claim/stage window (milliseconds).**
Never wrap LLM inference inside ``ConsolidationLockHandle``.
"""

from __future__ import annotations

import logging
import zlib
from typing import Literal

import psycopg2
import psycopg2.extras

import config

_log = logging.getLogger(__name__)

# Stable salt; grep repo for ``pg_advisory`` before changing.
CONSOLIDATION_ADVISORY_KEY1 = 8421358

_Scope = Literal["personal", "shared", "system"]


def advisory_key2(scope_owner: str, entity_type: str) -> int:
    """Deterministic positive int32 advisory key2 from scope owner + entity type."""
    if not scope_owner or not entity_type:
        raise ValueError("scope_owner and entity_type must be non-empty")
    payload = f"{scope_owner}:{entity_type}".encode()
    return zlib.crc32(payload) & 0x7FFFFFFF


def resolve_scope_owner(*, user_id: str, scope: str) -> str:
    """Map entity scope to consolidation lock bucket owner."""
    if scope == "personal":
        return user_id
    if scope in ("shared", "system"):
        return "household"
    raise ValueError(f"invalid scope: {scope!r}")


class ConsolidationLockHandle:
    """Context manager over a dedicated Postgres session holding an advisory lock.

    Unlock on ``__exit__`` then close the connection. Slow consolidation work
    must run **outside** this handle.
    """

    def __init__(self, conn, key1: int, key2: int) -> None:
        self._conn = conn
        self._key1 = key1
        self._key2 = key2

    def __enter__(self) -> ConsolidationLockHandle:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_advisory_unlock(%s::integer, %s::integer)",
                    (self._key1, self._key2),
                )
        except Exception as exc:
            _log.warning(
                "consolidation_lock: advisory unlock failed key1=%s key2=%s: %s",
                self._key1,
                self._key2,
                exc,
            )
        finally:
            try:
                self._conn.close()
            except Exception:
                pass


def try_acquire_session_lock(
    key1: int,
    key2: int,
    *,
    dsn: str | None = None,
    raise_on_error: bool = False,
) -> ConsolidationLockHandle | None:
    """Non-blocking try for the session advisory lock ``(key1, key2)``.

    Returns the handle, or ``None`` when another session holds it. A database
    error also returns ``None`` by default (the consolidation callers coalesce
    either way); with ``raise_on_error=True`` it raises instead, for callers that
    must not read an outage as "busy" (the data check, LUM-970).
    """
    conn = _open_checkout_connection(dsn)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                "SELECT pg_try_advisory_lock(%s::integer, %s::integer) AS ok",
                (key1, key2),
            )
            row = cur.fetchone()
        if not row or not row.get("ok"):
            conn.close()
            return None
        return ConsolidationLockHandle(conn, key1, key2)
    except Exception as exc:
        _log.warning("consolidation_lock: advisory try failed: %s", exc)
        try:
            conn.close()
        except Exception:
            pass
        if raise_on_error:
            raise
        return None


def try_acquire_consolidation_lock(
    scope_owner: str,
    entity_type: str,
    *,
    dsn: str | None = None,
) -> ConsolidationLockHandle | None:
    """Non-blocking try; returns ``None`` when another session holds the lock."""
    key2 = advisory_key2(scope_owner, entity_type)
    handle = try_acquire_session_lock(CONSOLIDATION_ADVISORY_KEY1, key2, dsn=dsn)
    if handle is None:
        _log.debug(
            "consolidation_lock: coalesce scope_owner=%s entity_type=%s", scope_owner, entity_type
        )
    return handle


def _open_checkout_connection(dsn: str | None):
    if dsn is not None:
        # Explicit DSN override, used by the isolation tests to hold the lock
        # from a genuinely separate session. Kept (LUM-816): without it
        # `test_entity_write_isolation.py` cannot prove two sessions contend.
        conn = psycopg2.connect(dsn)
        conn.autocommit = True
        return conn
    store = config.get_metadata_store()
    # Outside the pool, and the handle closes it (LUM-816 decision 5). A pooled
    # connection returned while still holding this lock would poison the free
    # list — every later borrower would inherit a lock it never took.
    conn = store.new_lock_connection()
    conn.autocommit = True
    return conn
