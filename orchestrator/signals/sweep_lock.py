# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""One advisory lock per periodic sweep (LUM-358 pattern).

Each sweep holds a *dedicated* ``checkout_connection`` open for its whole run and takes
``pg_try_advisory_lock`` on it, not on the shared metadata-store connection (whose reconnect
can drop a session lock mid-sweep). The sweep's own SQL runs on the normal store; advisory
locks are keyed cluster-wide, so exclusion still holds across connections.

``key1`` is ``8420607``. Grep the repo for ``pg_advisory`` before picking a new ``key2``:
``39`` is ``signals/digest.py`` (which keeps its own copy, because it treats a failed lock
differently), ``40`` and ``41`` are ``signals/triage_reminders.py``, ``42`` is
``signals/privacy_weekly.py``, ``43`` is ``signals/reminder_sweep.py``.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager

import config

_log = logging.getLogger(__name__)

ADVISORY_LOCK_KEY1 = 8420607


@contextmanager
def sweep_lock(key2: int):
    """Hold a dedicated connection + session advisory lock for the sweep.

    Yields ``True`` when the lock was acquired (this worker owns the tick), ``False``
    when another worker holds it (no-op tick). The connection closes on exit,
    auto-releasing the session lock as defense-in-depth even if unlock is skipped.
    """
    ms = config.get_metadata_store()
    with ms.checkout_connection() as conn:
        acquired = False
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_try_advisory_lock(%s::integer, %s::integer)",
                    (ADVISORY_LOCK_KEY1, key2),
                )
                row = cur.fetchone()
                acquired = bool(row and row[0])
            yield acquired
        finally:
            if acquired:
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT pg_advisory_unlock(%s::integer, %s::integer)",
                            (ADVISORY_LOCK_KEY1, key2),
                        )
                except Exception as exc:
                    _log.warning("sweep_lock: advisory unlock failed key2=%s: %s", key2, exc)
