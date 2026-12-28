# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Keep stored calendar events the same as the calendar (LUM-1132).

``process_signal`` inserts a signal once and never touches it again, which is right
for a feed item and wrong for an event: events move. This module decides what is
new, changed or gone, and lets ``process_signal`` do only the reading.

All calendar sources of one member read the same account, so events belong to the
member here, not to a source.
"""

import hashlib
import json
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol
from zoneinfo import ZoneInfo

from auth import UserContext
from models.calendar import CalendarOccurrence
from models.calendar import CalendarSnapshot
from models.calendar import Recheck
from models.signals import Signal
from services.point_ids import signal_point_id
from services.signal_processor import process_signal

import config
from services import projection

_log = logging.getLogger(__name__)


class CalendarReader(Protocol):
    """The part of the calendar adapter this module needs."""

    def read(self) -> CalendarSnapshot: ...

    def recheck(self, object_url: str, uid: str, occurrence: str, start, end) -> Recheck: ...

    def to_signal(self, occ: CalendarOccurrence, zone: ZoneInfo) -> Signal: ...


@dataclass
class SyncResult:
    new: int = 0
    changed: int = 0
    removed: int = 0
    failed: int = 0
    error_code: str | None = None


_inflight: set[str] = set()
_inflight_lock = threading.Lock()


@contextmanager
def _only_one(user_id: str) -> Iterator[bool]:
    """False when this member's calendar is already being read (Sync now, second source)."""
    with _inflight_lock:
        free = user_id not in _inflight
        if free:
            _inflight.add(user_id)
    try:
        yield free
    finally:
        if free:
            with _inflight_lock:
                _inflight.discard(user_id)


def sync(reader: CalendarReader, user_id: str) -> SyncResult | None:
    """Read one member's calendar and store it. ``None`` when a sync is already running."""
    with _only_one(user_id) as free:
        if not free:
            _log.info("calendar sync skipped: already running")
            return None
        return _store(reader, user_id, reader.read())


def _store(reader: CalendarReader, user_id: str, snapshot: CalendarSnapshot) -> SyncResult:
    result = SyncResult(error_code=snapshot.error_code)
    seen: set[tuple[str, str]] = set()
    for occ in snapshot.occurrences:
        seen.add((occ.uid, occ.occurrence))
        _guarded(result, lambda occ=occ: _put(reader, user_id, occ, snapshot.zone, result))

    # Nothing is deleted for being absent from the list. A calendar may have failed,
    # and the library drops an object it cannot parse without saying so. The calendar
    # is asked about each missing event, and only a clear "gone" removes it. When it
    # could not be reached, every answer is "unknown".
    # SCOPE-EXEMPT: a member's own calendar rows; the table has no shared rows.
    missing = [
        row
        for row in config.get_metadata_store().fetch_all(
            "SELECT signal_id::text AS signal_id, uid, occurrence, object_url "
            "FROM calendar_events WHERE user_id = %s AND ends_at > %s AND starts_at < %s",
            (user_id, snapshot.start, snapshot.end),
        )
        if (row["uid"], row["occurrence"]) not in seen
    ]
    for row in missing:
        _guarded(result, lambda row=row: _settle(reader, user_id, row, snapshot, result))

    if result.failed and result.error_code is None:
        result.error_code = "poll_failed"
    _log.info(
        "calendar sync: %d in window, %d new, %d changed, %d removed, %d failed, %d unreadable",
        len(snapshot.occurrences),
        result.new,
        result.changed,
        result.removed,
        result.failed,
        snapshot.unreadable,
    )
    return result


def _guarded(result: SyncResult, step) -> None:
    """One event that fails must not stop the next. It is tried again at the next poll."""
    try:
        step()
    except Exception as exc:  # noqa: BLE001
        # The type only: the text of an error can quote the event.
        _log.error("calendar event not stored: type=%s", type(exc).__name__)
        result.failed += 1


def _settle(
    reader: CalendarReader, user_id: str, row: dict, snapshot: CalendarSnapshot, result: SyncResult
) -> None:
    answer = reader.recheck(
        row["object_url"], row["uid"], row["occurrence"], snapshot.start, snapshot.end
    )
    if answer.state == "found" and answer.occurrence is not None:
        _put(reader, user_id, answer.occurrence, snapshot.zone, result)
    elif answer.state == "gone":
        _remove(user_id, row["signal_id"])
        result.removed += 1


def _put(
    reader: CalendarReader,
    user_id: str,
    occ: CalendarOccurrence,
    zone: ZoneInfo,
    result: SyncResult,
) -> None:
    ms = config.get_metadata_store()
    fingerprint = _fingerprint(occ)
    raw = reader.to_signal(occ, zone)
    # SCOPE-EXEMPT: a member's own calendar rows; the table has no shared rows.
    known = ms.fetch_one(
        "SELECT signal_id::text AS signal_id, fingerprint, object_url FROM calendar_events "
        "WHERE user_id = %s AND uid = %s AND occurrence = %s",
        (user_id, occ.uid, occ.occurrence),
    )
    if known:
        # An imported row, or one from before sign-in was on, was numbered for another
        # user id. It stays the row of this event.
        raw.signal_id = known["signal_id"]
    signal_id = raw.signal_id
    if known and known["fingerprint"] == fingerprint:
        # The usual case: no language model, no notification.
        if known["object_url"] != occ.object_url:
            ms.execute(
                "UPDATE calendar_events SET object_url = %s "
                "WHERE signal_id = %s::uuid AND user_id = %s",
                (occ.object_url, signal_id, user_id),
            )
        return

    signal = process_signal(raw, user_id=user_id)
    # Its insert does nothing when the row exists, so write the values here too.
    ms.execute(
        "UPDATE signals SET title = %s, published_at = %s, content_summary = %s, "
        "entities = %s::jsonb, topics = %s::jsonb, importance_score = %s, "
        "relevance_score = %s, notified = notified OR %s "
        "WHERE signal_id = %s::uuid AND user_id = %s",
        (
            signal.title,
            signal.published_at,
            signal.content_summary,
            json.dumps(signal.entities),
            json.dumps(signal.topics),
            signal.importance_score,
            signal.relevance_score,
            signal.notified,
            signal_id,
            user_id,
        ),
    )
    if known:
        try:
            projection.refresh_signal_projection(
                {"signal_id": signal_id},
                target_scope="shared",
                actor=UserContext(user_id=user_id, is_authenticated=True),
            )
        except Exception as exc:  # noqa: BLE001
            # The copy's row is written first, so only its vector is old. Raising would
            # run the model and notify again at every poll while Qdrant is down.
            _log.warning("shared calendar event vector is old: type=%s", type(exc).__name__)

    # Last, so that anything that raised above is done again at the next poll. A signal
    # that was not inserted (that error is only logged) fails here on the foreign key.
    ms.execute(
        "INSERT INTO calendar_events (signal_id, user_id, uid, occurrence, starts_at, ends_at, "
        "all_day, location, description, object_url, fingerprint) "
        "VALUES (%s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (signal_id) DO UPDATE SET starts_at = EXCLUDED.starts_at, "
        "ends_at = EXCLUDED.ends_at, all_day = EXCLUDED.all_day, location = EXCLUDED.location, "
        "description = EXCLUDED.description, object_url = EXCLUDED.object_url, "
        "fingerprint = EXCLUDED.fingerprint, updated_at = NOW()",
        (
            signal_id,
            user_id,
            occ.uid,
            occ.occurrence,
            occ.starts_at,
            occ.ends_at,
            occ.all_day,
            occ.location,
            occ.description,
            occ.object_url,
            fingerprint,
        ),
    )
    if known:
        result.changed += 1
    else:
        result.new += 1


def _remove(user_id: str, signal_id: str) -> None:
    projection.unproject_signal(signal_id, "shared")
    # calendar_events and triage rows go with it (ON DELETE CASCADE).
    config.get_metadata_store().execute(
        "DELETE FROM signals WHERE signal_id = %s::uuid AND user_id = %s", (signal_id, user_id)
    )
    try:
        config.get_vector_store().delete(collection="signals", id=signal_point_id(signal_id))
    except Exception as exc:  # noqa: BLE001 - the row is gone; nothing reads a lone point
        _log.warning("calendar event vector not deleted: type=%s", type(exc).__name__)


def _fingerprint(occ: CalendarOccurrence) -> str:
    parts = [
        occ.title,
        occ.location,
        occ.description,
        occ.starts_at.isoformat(),
        occ.ends_at.isoformat(),
        occ.all_day,
    ]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()
