# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Reminders (LUM-1143): the ``reminders`` table's only reader and writer.

Every function takes ``user_id`` first and filters by it. Reminder text is never logged.

States: **due** is ``due_at`` set and not snoozed; **coming up** is ``next_at`` or
``snoozed_until`` set and not due; **paused** is ``paused``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from datetime import time
from datetime import timedelta
from datetime import timezone
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from models.notifications import ChannelId
from models.notifications import NotificationType
from models.reminders import ReminderCreate
from models.reminders import ReminderFields
from models.reminders import ReminderOut
from models.reminders import RemindersResponse
from services.online_activity import member_timezone
from services.online_activity import zone_or_none
from services.schedule_times import WEEKDAY_KEYS
from services.schedule_times import Schedule
from services.schedule_times import first_listed_day
from services.schedule_times import moment_words

import config

_log = logging.getLogger(__name__)

_UTC = ZoneInfo("UTC")
_SWEEP_LIMIT = 200
#: A scheduled ring this long after its time says when it was due.
_LATE_AFTER = timedelta(minutes=5)
_TOMORROW_AT = time(9, 0)

# SCOPE-EXEMPT: reminders are per-member, no scope column. Every statement below that names
# one reminder or lists them filters by ``user_id``; only ``DUE_SQL`` reads all members,
# for the sweep.
LIST_SQL = "SELECT * FROM reminders WHERE user_id = %s ORDER BY created_at, id"
GET_SQL = "SELECT * FROM reminders WHERE id = %s AND user_id = %s"
INSERT_SQL = (
    "INSERT INTO reminders (id, user_id, text, start_date, at_time, timezone, repeat, every, "
    "weekdays, next_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (id) DO NOTHING RETURNING id"
)
CHANGE_SQL = (
    "UPDATE reminders SET text = %s, start_date = %s, at_time = %s, timezone = %s, repeat = %s, "
    "every = %s, weekdays = %s, next_at = CASE WHEN paused THEN NULL ELSE %s::timestamptz END, "
    "due_at = NULL, snoozed_until = NULL, updated_at = NOW() "
    "WHERE id = %s AND user_id = %s RETURNING id"
)
PAUSE_SQL = (
    "UPDATE reminders SET paused = TRUE, next_at = NULL, due_at = NULL, snoozed_until = NULL, "
    "updated_at = NOW() WHERE id = %s AND user_id = %s"
)
RESUME_SQL = (
    "UPDATE reminders SET paused = FALSE, next_at = %s, updated_at = NOW() "
    "WHERE id = %s AND user_id = %s AND paused"
)
DONE_ONCE_SQL = (
    "DELETE FROM reminders WHERE id = %s AND user_id = %s AND repeat = 'none' "
    "AND due_at IS NOT NULL RETURNING id"
)
DONE_SQL = (
    "UPDATE reminders SET due_at = NULL, snoozed_until = NULL, updated_at = NOW() "
    "WHERE id = %s AND user_id = %s AND due_at IS NOT NULL"
)
SNOOZE_SQL = (
    "UPDATE reminders SET snoozed_until = %s, updated_at = NOW() "
    "WHERE id = %s AND user_id = %s AND due_at IS NOT NULL AND snoozed_until IS NULL "
    "RETURNING id"
)
DELETE_SQL = "DELETE FROM reminders WHERE id = %s AND user_id = %s RETURNING id"
# A disabled member's reminders wait, and ring once, late, if the account is enabled again.
DUE_SQL = (
    "SELECT r.* FROM reminders r JOIN users u ON u.id = r.user_id AND NOT u.disabled "
    "WHERE r.next_at <= %s OR r.snoozed_until <= %s "
    f"ORDER BY LEAST(r.next_at, r.snoozed_until) LIMIT {_SWEEP_LIMIT}"
)
# Flip before ring, guarded by the values read: no row back means the member changed it.
FLIP_SQL = (
    "UPDATE reminders SET due_at = %s, next_at = %s, snoozed_until = %s, updated_at = NOW() "
    "WHERE id = %s AND user_id = %s AND next_at IS NOT DISTINCT FROM %s "
    "AND snoozed_until IS NOT DISTINCT FROM %s RETURNING id"
)


class ReminderError(Exception):
    """A refusal with the code the route answers with."""

    def __init__(self, code: str, status: int = 422) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Ring:
    """One reminder that has to ring now. ``due_words`` is set when it is late."""

    user_id: str
    id: str
    text: str
    due_at: datetime
    late: bool
    due_words: str


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _weekdays(row: dict[str, Any]) -> list[str]:
    return [d for d in str(row["weekdays"]).split(",") if d]


def _schedule(row: dict[str, Any]) -> Schedule:
    """The row's schedule. Raises when its zone is not one this server knows."""
    zone = zone_or_none(row["timezone"])
    if zone is None:
        raise ValueError("unknown time zone")
    return Schedule(
        start=row["start_date"],
        at=row["at_time"],
        zone=zone,
        repeat=row["repeat"],
        every=int(row["every"]),
        weekdays=tuple(WEEKDAY_KEYS.index(d) for d in _weekdays(row)),
    )


def _words(row: dict[str, Any], state: str, now: datetime) -> str:
    try:
        if state == "due":
            return moment_words(row["due_at"], _schedule(row).zone, now=now)
        schedule = _schedule(row)
        if state == "paused":  # "next on" is the next one from now, not one gone by
            first = schedule.next_after(now) or schedule.latest_until(now)
        else:
            first = row["next_at"] or schedule.latest_until(now) or schedule.next_after(now)
        return schedule.words(first, now=now)
    except Exception:  # noqa: BLE001 - a broken row still has to be listed and deletable
        return f"{row['start_date']} {row['at_time']:%H:%M}"


def _out(row: dict[str, Any], now: datetime) -> ReminderOut:
    snoozed_until = row["snoozed_until"]
    if row["paused"]:
        state = "paused"
    elif row["due_at"] is not None and snoozed_until is None:
        state = "due"
    else:
        state = "coming_up"
    return ReminderOut(
        id=row["id"],
        text=row["text"],
        date=row["start_date"],
        time=f"{row['at_time']:%H:%M}",
        repeat=row["repeat"],
        every=row["every"],
        weekdays=_weekdays(row),
        timezone=row["timezone"],
        state=state,
        when=_words(row, state, now),
        rings_at=min(filter(None, (snoozed_until, row["next_at"])), default=None),
        due_at=row["due_at"],
        snoozed_until=snoozed_until,
    )


def _row(user_id: str, reminder_id: UUID) -> dict[str, Any]:
    row = config.get_metadata_store().fetch_one(GET_SQL, (str(reminder_id), user_id))
    if row is None:
        raise ReminderError("not_found", 404)
    return row


def _get(user_id: str, reminder_id: UUID) -> ReminderOut:
    return _out(_row(user_id, reminder_id), _now())


def list_for(user_id: str) -> RemindersResponse:
    rows = config.get_metadata_store().fetch_all(LIST_SQL, (user_id,))
    now = _now()
    out = [_out(r, now) for r in rows]
    never = datetime.max.replace(tzinfo=timezone.utc)
    return RemindersResponse(
        due=sorted((r for r in out if r.state == "due"), key=lambda r: r.due_at),
        coming_up=sorted(
            (r for r in out if r.state == "coming_up"), key=lambda r: r.rings_at or never
        ),
        paused=[r for r in out if r.state == "paused"],
        can_ring=can_ring(user_id),
    )


def _plan(user_id: str, fields: ReminderFields, now: datetime) -> tuple[Schedule, datetime | None]:
    """The schedule the fields ask for, and its first ring after ``now``."""
    zone, source = member_timezone(user_id, fields.timezone)
    if source == "utc":  # never silently UTC
        raise ReminderError("timezone_needed")
    weekdays = tuple(WEEKDAY_KEYS.index(d) for d in fields.weekdays)
    start = first_listed_day(fields.date, weekdays)
    schedule = Schedule(
        start=start,
        at=fields.time,
        zone=zone,
        repeat=fields.repeat,
        every=fields.every,
        weekdays=weekdays,
    )
    return schedule, schedule.next_after(now)


def _values(fields: ReminderFields, schedule: Schedule) -> tuple:
    return (
        fields.text,
        schedule.start,
        schedule.at,
        schedule.zone.key,
        fields.repeat,
        fields.every,
        ",".join(fields.weekdays),
    )


def _check_same(row: dict[str, Any], body: ReminderCreate, schedule: Schedule) -> None:
    """Refuse a second save of one id that says something else: it would be dropped."""
    columns = ("text", "start_date", "at_time", "timezone", "repeat", "every", "weekdays")
    if tuple(row[c] for c in columns) != _values(body, schedule):
        raise ReminderError("already_saved", 409)


def create(user_id: str, body: ReminderCreate) -> tuple[ReminderOut, bool]:
    """``(reminder, made)``; ``made`` is False when this id was already this member's."""
    ms = config.get_metadata_store()
    rid = str(body.id)
    # A repeat of a save that worked answers the same, even once its time has passed.
    existing = ms.fetch_one(GET_SQL, (rid, user_id))
    now = _now()
    schedule, next_at = _plan(user_id, body, now)
    if existing is not None:
        _check_same(existing, body, schedule)
        return _out(existing, now), False
    if next_at is None:
        raise ReminderError("in_the_past")
    made = ms.fetch_one(INSERT_SQL, (rid, user_id, *_values(body, schedule), next_at))
    row = ms.fetch_one(GET_SQL, (rid, user_id))
    if row is None:
        raise ReminderError("id_taken", 409)
    if made is None:
        _check_same(row, body, schedule)
    return _out(row, now), made is not None


def change(user_id: str, reminder_id: UUID, fields: ReminderFields) -> ReminderOut:
    row = _row(user_id, reminder_id)
    schedule, next_at = _plan(user_id, fields, _now())
    if next_at is None and not row["paused"]:
        raise ReminderError("in_the_past")
    params = (*_values(fields, schedule), next_at, str(reminder_id), user_id)
    config.get_metadata_store().fetch_one(CHANGE_SQL, params)
    return _get(user_id, reminder_id)


def pause(user_id: str, reminder_id: UUID) -> ReminderOut:
    _row(user_id, reminder_id)
    config.get_metadata_store().execute(PAUSE_SQL, (str(reminder_id), user_id))
    return _get(user_id, reminder_id)


def resume(user_id: str, reminder_id: UUID) -> ReminderOut:
    row = _row(user_id, reminder_id)
    if not row["paused"]:
        return _out(row, _now())
    try:
        next_at = _schedule(row).next_after(_now())
    except Exception:  # noqa: BLE001 - a broken zone: the page opens the form, as below
        next_at = None
    if next_at is None:
        raise ReminderError("in_the_past")
    config.get_metadata_store().execute(RESUME_SQL, (next_at, str(reminder_id), user_id))
    return _get(user_id, reminder_id)


def done(user_id: str, reminder_id: UUID) -> None:
    """A one-time reminder that came is deleted; a repeating one leaves Due. Else no change."""
    ms = config.get_metadata_store()
    params = (str(reminder_id), user_id)
    with ms.transaction():
        if ms.fetch_one(DONE_ONCE_SQL, params) is None:
            _row(user_id, reminder_id)
            ms.execute(DONE_SQL, params)


def snooze(user_id: str, reminder_id: UUID, snooze_for: str) -> ReminderOut:
    row = _row(user_id, reminder_id)
    now = _now()
    if snooze_for == "tomorrow":
        zone = zone_or_none(row["timezone"]) or _UTC
        tomorrow = now.astimezone(zone).date() + timedelta(days=1)
        until = datetime.combine(tomorrow, _TOMORROW_AT, tzinfo=zone).astimezone(timezone.utc)
    else:
        until = now + timedelta(minutes=10 if snooze_for == "ten_minutes" else 60)
    params = (until, str(reminder_id), user_id)
    if config.get_metadata_store().fetch_one(SNOOZE_SQL, params) is None:
        raise ReminderError("not_due", 409)
    return _get(user_id, reminder_id)


def delete(user_id: str, reminder_id: UUID) -> None:
    params = (str(reminder_id), user_id)
    if config.get_metadata_store().fetch_one(DELETE_SQL, params) is None:
        raise ReminderError("not_found", 404)


def fire_due(now: datetime) -> list[Ring]:
    """Move every reminder whose time came to Due and return the ones to ring (all members).

    A database error ends the tick and pauses nothing; what was already flipped is
    still returned, so that it rings.
    """
    ms = config.get_metadata_store()
    rings: list[Ring] = []
    try:
        for row in ms.fetch_all(DUE_SQL, (now, now)):
            ring = _fire_one(ms, row, now)
            if ring is not None:
                rings.append(ring)
    except Exception as exc:  # noqa: BLE001
        _log.error("reminders: sweep stopped: %s", type(exc).__name__)
    return rings


def _fire_one(ms: Any, row: dict[str, Any], now: datetime) -> Ring | None:
    rid, user_id = str(row["id"]), row["user_id"]
    due, next_at = row["due_at"], row["next_at"]
    # A snooze that has not ended yet outlives a regular ring: it rings at its own time too.
    snooze = row["snoozed_until"]
    if snooze is not None and snooze <= now:
        snooze = None
    scheduled = next_at is not None and next_at <= now
    try:
        schedule = _schedule(row)
        if scheduled:
            due = schedule.latest_until(now) or next_at
            next_at = None if schedule.repeat == "none" else schedule.next_after(now)
        late = scheduled and now - due > _LATE_AFTER
        due_words = moment_words(due, schedule.zone, now=now) if late else ""
    except Exception as exc:  # noqa: BLE001 - a broken zone from an old archive, say
        _log.warning("reminders: paused, schedule unusable id=%s: %s", rid, type(exc).__name__)
        ms.execute(PAUSE_SQL, (rid, user_id))
        return None
    params = (due, next_at, snooze, rid, user_id, row["next_at"], row["snoozed_until"])
    if ms.fetch_one(FLIP_SQL, params) is None:
        return None
    return Ring(user_id, rid, row["text"], due, late, due_words)


def can_ring(user_id: str) -> bool:
    """Whether a reminder would reach a phone or browser of this member. Any error is False."""
    try:
        from services.notifications.channels.ntfy_channel import own_topic_ready
        from services.notifications.dispatcher import resolve_effective_channels
        from services.notifications.taxonomy import tier_for_type

        from services import webpush

        ntype = NotificationType.REMINDER_DUE
        on = resolve_effective_channels(user_id, ntype, tier_for_type(ntype))
        if ChannelId.WEB_PUSH in on and webpush.vapid_send_configured():
            if webpush.has_subscription(user_id):
                return True
        return ChannelId.NTFY in on and own_topic_ready(user_id)
    except Exception as exc:  # noqa: BLE001
        _log.warning("reminders: can_ring failed: %s", type(exc).__name__)
        return False
