# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Monday notification: which chat questions went online last week (LUM-1038).

One hourly in-process cron job (``minute=5``) on the existing scheduler, beside
``signals/triage_reminders.py``. For each enabled member whose *local* time is Monday 09:xx
it emits one ``PRIVACY_WEEKLY`` notification with counts only (no model, title, time or chat
id), read from the member's ``chat_route`` rows. It reads counts only: the page's fuller
``member_week`` is never called here.

**Once a week without a stored marker (D7).** The gate is the local weekday and hour. Core
runs one process (LUM-832) and the scheduler's job store is in memory, so the next fire is
computed from start-up: a restart inside the 09 hour fires next at 10:05, which the gate
drops. ``misfire_grace_time`` only matters to a persistent store. A run starved past the 09
hour is dropped, never sent late under the "last week" title; a Monday the process was down
for is not sent later, and nothing reports the skip (the page and the chat line still work).

``emit`` runs synchronously per member (web push is dispatched to an executor), so one slow
member delays the rest of that tick; accepted at household scale.
"""

from __future__ import annotations

import logging
from datetime import datetime
from datetime import timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

from signals.sweep_lock import sweep_lock
from signals.triage_reminders import _load_brief_timezones

import config
from services import online_activity
from services import users

_log = logging.getLogger(__name__)

# ``key2``; the other numbers are listed in ``signals/sweep_lock.py``.
ADVISORY_LOCK_KEY2_PRIVACY_WEEKLY = 42

_JOB_ID = "privacy_weekly"
_WEEKDAY = 0  # Monday
_HOUR = 9

_UTC = ZoneInfo("UTC")


def start() -> None:
    scheduler = config.get_scheduler()
    if not scheduler.running:
        return
    scheduler.add_job(
        _send_weekly,
        trigger="cron",
        minute=5,
        id=_JOB_ID,
        name="What went online (weekly)",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    _log.info("privacy_weekly: scheduled hourly at minute 5")


def stop() -> None:
    try:
        job = config.get_scheduler().get_job(_JOB_ID)
        if job:
            job.remove()
    except Exception as exc:  # noqa: BLE001
        _log.debug("privacy_weekly stop: %s", exc)


def _send_weekly() -> None:
    try:
        with sweep_lock(ADVISORY_LOCK_KEY2_PRIVACY_WEEKLY) as acquired:
            if not acquired:
                _log.debug("privacy_weekly: skipped, advisory lock not acquired")
                return
            _run_weekly()
    except Exception as exc:  # noqa: BLE001
        _log.error("privacy_weekly: failed: %s", type(exc).__name__)


def _enumerate_users(now: datetime) -> list[tuple[str, ZoneInfo, bool]]:
    """Enabled members whose local time is Monday ``_HOUR``: ``(user_id, zone, saved)``.

    ``saved`` is whether the member has a usable saved zone (else the server's, else UTC, as in
    ``member_timezone`` and so in quiet hours). One batched
    zone read per tick; the quiet ``zone_or_none`` keeps the job from logging a fallback
    warning per member per hour.
    """
    try:
        members = [u.id for u in users.list_users() if not u.disabled]
    except Exception as exc:  # noqa: BLE001
        _log.warning("privacy_weekly: list_users failed (%s)", type(exc).__name__)
        return []
    # NOTE: ``_load_brief_timezones`` returns ``{}`` when its read fails, so every member is then
    # gated by the server's zone for that tick; a member with a saved zone could get a second
    # notification over that zone's weeks. It needs a failing read at exactly that tick while
    # the counts read succeeds, so it is accepted; make the helper raise if it ever matters.
    saved_names = _load_brief_timezones()
    out: list[tuple[str, ZoneInfo, bool]] = []
    for user_id in members:
        saved = online_activity.zone_or_none(saved_names.get(user_id))
        tz = saved or online_activity.server_zone() or _UTC
        local = now.astimezone(tz)
        if local.weekday() == _WEEKDAY and local.hour == _HOUR:
            out.append((user_id, tz, saved is not None))
    return out


def _run_weekly(now: datetime | None = None) -> None:
    from models.notifications import NotificationType
    from models.notifications import TypedNotification
    from services.notifications.dispatcher import emit

    now = now or datetime.now(timezone.utc)
    due = _enumerate_users(now)
    if not due:
        return
    recorded = online_activity.recorded_since()
    for user_id, tz, saved in due:
        try:
            week_start, _ = online_activity.week_bounds(tz, 1, now=now)
            if recorded is not None and recorded > week_start:
                continue  # D13: the record began mid-week; nothing is claimed for that week
            online, cleaned, local = online_activity.member_counts(user_id, 1, tz=tz, now=now)
            text = online_activity.notification_text(online, cleaned, local)
            if text is None:
                continue
            title, body = text
            # D12: a member with no saved zone got other weeks; the page opens on the same.
            target = "/settings/online?week=1" + ("" if saved else f"&tz={quote(tz.key)}")
            emit(
                TypedNotification(
                    user_id=user_id,
                    notification_type=NotificationType.PRIVACY_WEEKLY,
                    title=title,
                    body=body,
                    metadata={"target_path": target, "online": online, "total": online + local},
                )
            )
        except Exception as exc:  # noqa: BLE001
            _log.warning("privacy_weekly: skipped user_id=%s: %s", user_id, type(exc).__name__)
