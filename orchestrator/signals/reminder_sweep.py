# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The 30 second job that rings reminders (LUM-1143).

No scheduler job per reminder: the scheduler's jobs live in memory, and the table survives a
restart. ``services.reminders.fire_due`` moves a reminder to Due **before** the push goes out,
so a crash in between loses the sound, never the reminder. Runs at once after start-up, so
that what was missed while Lumogis was off rings once, late.
"""

from __future__ import annotations

import logging
from datetime import datetime
from datetime import timezone

from signals.sweep_lock import sweep_lock

import config
from services import reminders

_log = logging.getLogger(__name__)

# ``key2``; the other numbers are listed in ``signals/sweep_lock.py``.
ADVISORY_LOCK_KEY2_REMINDERS = 43

_JOB_ID = "reminder_sweep"
_INTERVAL = 30
#: The push banner shows about this much; the page has the whole text.
_BODY_CHARS = 180


def start() -> None:
    scheduler = config.get_scheduler()
    if not scheduler.running:
        return
    scheduler.add_job(
        _sweep,
        trigger="interval",
        seconds=_INTERVAL,
        id=_JOB_ID,
        name="Reminders",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc),
    )
    _log.info("reminder_sweep: scheduled every %ds", _INTERVAL)


def stop() -> None:
    try:
        job = config.get_scheduler().get_job(_JOB_ID)
        if job:
            job.remove()
    except Exception as exc:  # noqa: BLE001
        _log.debug("reminder_sweep stop: %s", exc)


def _sweep() -> None:
    try:
        with sweep_lock(ADVISORY_LOCK_KEY2_REMINDERS) as acquired:
            if not acquired:
                _log.debug("reminder_sweep: skipped, advisory lock not acquired")
                return
            _run(datetime.now(timezone.utc))
    except Exception as exc:  # noqa: BLE001
        _log.error("reminder_sweep: failed: %s", type(exc).__name__)


def _run(now: datetime) -> None:
    for ring in reminders.fire_due(now):
        try:
            _ring(ring, now)
        except Exception as exc:  # noqa: BLE001 - one failed send never stops the others
            _log.error("reminder_sweep: ring failed id=%s: %s", ring.id, type(exc).__name__)


def _ring(ring: reminders.Ring, now: datetime) -> None:
    from models.notifications import NotificationType
    from models.notifications import TypedNotification
    from services.notifications.dispatcher import emit

    body = ring.text if len(ring.text) <= _BODY_CHARS else ring.text[: _BODY_CHARS - 1] + "…"
    if ring.late:
        body = f"{body} (was due {ring.due_words})"
    emit(
        TypedNotification(
            user_id=ring.user_id,
            notification_type=NotificationType.REMINDER_DUE,
            title="Reminder",
            body=body,
            # A tag per ring: with a shared one the next ring would replace an unread one
            # without a sound.
            metadata={
                "target_path": "/reminders",
                "notification_tag": f"reminder-{ring.id}-{int(now.timestamp())}",
            },
        )
    )
