# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Keep stored calendar events the same as the calendar (LUM-1132).

``process_signal`` inserts a signal once and never touches it again, which is right
for a feed item and wrong for an event: events move. This module decides what is
new, changed or gone, and lets ``process_signal`` do only the reading.

A member can follow several calendars. An event is stored once per member and belongs to
the calendar that brought it first (``signals.source_id``): only that calendar changes it
or finds it gone. Another one takes it over when the first is paused, removed or can no
longer be opened.
"""

import hashlib
import json
import logging
import threading
from collections.abc import Iterator
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import as_completed
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from datetime import timezone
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

    def read(
        self, start: datetime | None = None, end: datetime | None = None
    ) -> CalendarSnapshot: ...

    def recheck(self, object_url: str, uid: str, occurrence: str, start, end) -> Recheck: ...

    def to_signal(self, occ: CalendarOccurrence, zone: ZoneInfo) -> Signal: ...


@dataclass
class SyncResult:
    new: int = 0
    changed: int = 0
    removed: int = 0
    failed: int = 0
    error_code: str | None = None


# Poll health codes that stay until the member acts. Others pass, and an event must not
# move back and forth between two calendars.
_BROKEN = (
    "credential",
    "link_gone",
    "not_a_calendar",
    "address_refused",
    "leads_home",
    "too_large",
)

#: How long a removal waits for the other calendars to say which events they hold too.
HAND_OVER_SECONDS = 20.0

_inflight: set[tuple[str, str]] = set()
_inflight_lock = threading.Lock()


@contextmanager
def _only_one(key: tuple[str, str]) -> Iterator[bool]:
    """False when this calendar is already being read (Sync now)."""
    with _inflight_lock:
        free = key not in _inflight
        if free:
            _inflight.add(key)
    try:
        yield free
    finally:
        if free:
            with _inflight_lock:
                _inflight.discard(key)


@dataclass
class _Run:
    """One read of one calendar."""

    reader: CalendarReader
    user_id: str
    source_id: str
    # False for a source that has no ``sources`` row (the single-user monitor).
    has_row: bool
    snapshot: CalendarSnapshot
    result: SyncResult
    removed_meanwhile: bool = False

    def source_removed(self) -> bool:
        if self.has_row and not self.removed_meanwhile:
            self.removed_meanwhile = _source(self.user_id, self.source_id) is None
        return self.removed_meanwhile


def sync(
    reader: CalendarReader, user_id: str, source_id: str, *, has_row: bool = True
) -> SyncResult | None:
    """Read one calendar and store it. ``None`` when a sync of it is already running."""
    with _only_one((user_id, source_id)) as free:
        if not free:
            _log.info("calendar sync skipped: already running")
            return None
        snapshot = reader.read()
        result = SyncResult(error_code=snapshot.error_code)
        _store(_Run(reader, user_id, source_id, has_row, snapshot, result))
        return result


def forget_source(user_id: str, source_id: str) -> int:
    """Remove every event this calendar brought, with its shared copies and vectors."""
    # Not through ``calendar_events``: a read that was cut off leaves a signal without a row
    # there. A shared copy has the ``source_id`` too and goes with its own event.
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: the member's own signals; the copies are only looked for.
        "SELECT s.signal_id::text AS signal_id, EXISTS (SELECT 1 FROM signals p "
        "WHERE p.published_from = s.signal_id) AS shared FROM signals s "
        "WHERE s.user_id = %s AND s.source_id = %s AND s.published_from IS NULL",
        (user_id, source_id),
    )
    for row in rows:
        _remove(user_id, row["signal_id"], shared=row["shared"])
    return len(rows)


def hand_over(user_id: str, source_id: str, others: Mapping[str, CalendarReader]) -> int:
    """Give the coming events of a calendar that is being removed to those that hold them too.

    ``others``: a reader for each of the member's other calendars. An event that is only
    removed and read again would lose its shared copy and what the member did with it. A
    calendar that takes too long is left out.
    """
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: a member's own calendar rows; the table has no shared rows.
        "SELECT c.signal_id::text AS signal_id, c.uid, c.occurrence, c.starts_at "
        "FROM calendar_events c JOIN signals s ON s.signal_id = c.signal_id "
        "WHERE c.user_id = %s AND s.source_id = %s AND c.ends_at > NOW()",
        (user_id, source_id),
    )
    waiting = {(row["uid"], row["occurrence"]): row["signal_id"] for row in rows}
    if not waiting or not others:
        return 0
    # An event can have another time in the other calendar, and one that was moved out of the
    # usual day keeps its row: read at least two days, and as far as the last.
    last = max(row["starts_at"] for row in rows) + timedelta(seconds=1)
    end = max(last, datetime.now(timezone.utc) + timedelta(days=2))
    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="calendar-hand-over")
    try:
        # The threads only read; one that is late changes nothing.
        reads = {pool.submit(reader.read, None, end): other for other, reader in others.items()}
        for done in as_completed(reads, timeout=HAND_OVER_SECONDS):
            if done.exception() is not None:
                continue
            for occ in done.result().occurrences:
                key = (occ.uid, occ.occurrence)
                if key in waiting and _take_over(
                    user_id, reads[done], waiting[key], occ.object_url, only_if_on=True
                ):
                    del waiting[key]
            if not waiting:
                break
    except TimeoutError:
        _log.info("calendar hand-over: a calendar took too long")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return len(rows) - len(waiting)


def _store(run: _Run) -> None:
    snapshot, result = run.snapshot, run.result
    seen: set[tuple[str, str]] = set()
    for occ in snapshot.occurrences:
        if run.removed_meanwhile:
            return
        seen.add((occ.uid, occ.occurrence))
        _guarded(result, lambda occ=occ: _put(run, occ))

    # Nothing is deleted for being absent from the list. A calendar may have failed,
    # and the library drops an object it cannot parse without saying so. The calendar
    # is asked about each missing event, and only a clear "gone" removes it. When it
    # could not be reached, every answer is "unknown". Only this calendar's own events
    # are asked about: what another one brought is not missing here.
    # SCOPE-EXEMPT: a member's own calendar rows; the table has no shared rows.
    missing = [
        row
        for row in config.get_metadata_store().fetch_all(
            "SELECT c.signal_id::text AS signal_id, c.uid, c.occurrence, c.object_url "
            "FROM calendar_events c JOIN signals s ON s.signal_id = c.signal_id "
            "WHERE c.user_id = %s AND s.source_id = %s AND c.ends_at > %s AND c.starts_at < %s",
            (run.user_id, run.source_id, snapshot.start, snapshot.end),
        )
        if (row["uid"], row["occurrence"]) not in seen
    ]
    for row in missing:
        if run.removed_meanwhile:
            return
        _guarded(result, lambda row=row: _settle(run, row))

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


def _guarded(result: SyncResult, step) -> None:
    """One event that fails must not stop the next. It is tried again at the next poll."""
    try:
        step()
    except Exception as exc:  # noqa: BLE001
        # The type only: the text of an error can quote the event.
        _log.error("calendar event not stored: type=%s", type(exc).__name__)
        result.failed += 1


def _settle(run: _Run, row: dict) -> None:
    answer = run.reader.recheck(
        row["object_url"], row["uid"], row["occurrence"], run.snapshot.start, run.snapshot.end
    )
    if answer.state == "found" and answer.occurrence is not None:
        _put(run, answer.occurrence)
    elif answer.state == "gone":
        now = _owner(run.user_id, row["signal_id"])
        if not now or now["source_id"] != run.source_id:  # handed over meanwhile
            return
        _remove(run.user_id, row["signal_id"])
        run.result.removed += 1


def _source(user_id: str, source_id: str) -> dict | None:
    return config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: a member's own sources; the table has no shared rows.
        "SELECT active, last_poll_error_code FROM sources WHERE id::text = %s AND user_id = %s",
        (source_id, user_id),
    )


def _looks_after(user_id: str, source_id: str) -> bool:
    """Whether this calendar is still read, so that its events are left to it."""
    owner = _source(user_id, source_id)
    return bool(owner and owner["active"] and owner["last_poll_error_code"] not in _BROKEN)


def _take_over(
    user_id: str, source_id: str, signal_id: str, object_url: str, *, only_if_on: bool = False
) -> bool:
    """Make this calendar the one the event, and its shared copy, belong to.

    ``only_if_on``: not when the calendar is paused, or about to be removed itself.
    """
    ms = config.get_metadata_store()
    taken = ms.fetch_all(
        # SCOPE-EXEMPT: the member's own row and their own shared copy of it.
        "UPDATE signals SET source_id = %s, "
        "source_label = (SELECT name FROM sources WHERE id::text = %s), "
        "source_url = (SELECT url FROM sources WHERE id::text = %s) "
        "WHERE user_id = %s AND (signal_id = %s::uuid OR published_from = %s::uuid) "
        "AND (NOT %s OR EXISTS "
        "(SELECT 1 FROM sources WHERE id::text = %s AND user_id = %s AND active)) "
        "RETURNING signal_id",
        (
            source_id,
            source_id,
            source_id,
            user_id,
            signal_id,
            signal_id,
            only_if_on,
            source_id,
            user_id,
        ),
    )
    if taken:
        # The address in the old calendar says nothing about the event in this one.
        ms.execute(
            "UPDATE calendar_events SET object_url = %s "
            "WHERE signal_id = %s::uuid AND user_id = %s",
            (object_url, signal_id, user_id),
        )
    return bool(taken)


def _owner(user_id: str, signal_id: str) -> dict | None:
    """The calendar an event belongs to now, and whether its details are stored."""
    return config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: the member's own row.
        "SELECT s.source_id, EXISTS (SELECT 1 FROM calendar_events c "
        "WHERE c.signal_id = s.signal_id) AS stored "
        "FROM signals s WHERE s.signal_id = %s::uuid AND s.user_id = %s",
        (signal_id, user_id),
    )


def _put(run: _Run, occ: CalendarOccurrence) -> None:
    if run.source_removed():
        return
    ms = config.get_metadata_store()
    user_id, result = run.user_id, run.result
    fingerprint = _fingerprint(occ)
    raw = run.reader.to_signal(occ, run.snapshot.zone)
    # SCOPE-EXEMPT: a member's own calendar rows; the table has no shared rows.
    known = ms.fetch_one(
        "SELECT c.signal_id::text AS signal_id, c.fingerprint, c.object_url, s.source_id "
        "FROM calendar_events c JOIN signals s ON s.signal_id = c.signal_id "
        "WHERE c.user_id = %s AND c.uid = %s AND c.occurrence = %s",
        (user_id, occ.uid, occ.occurrence),
    )
    if known:
        # An imported row, or one from before sign-in was on, was numbered for another
        # user id. It stays the row of this event.
        raw.signal_id = known["signal_id"]
        if known["source_id"] != run.source_id:
            if _looks_after(user_id, known["source_id"]):
                # Also keeps two copies with different words from being read in turns.
                return
            _take_over(user_id, run.source_id, known["signal_id"], occ.object_url)
            known["object_url"] = occ.object_url
            if run.source_removed():  # removed just now: don't leave the event with it
                _remove(user_id, known["signal_id"])
                return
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
    # While the model was reading, another calendar can have brought the same event, or taken
    # this one over. One that was cut off before it stored the details did neither.
    now = _owner(user_id, signal_id)
    if now and now["source_id"] != run.source_id:
        if now["stored"] and _looks_after(user_id, now["source_id"]):
            return
        _take_over(user_id, run.source_id, signal_id, occ.object_url)
    actor = UserContext(user_id=user_id, is_authenticated=True)
    src = {"signal_id": signal_id}
    # One transaction: were only the member's row written, the fingerprint below would be
    # stored and the shared copy would keep the old time for good.
    with ms.transaction():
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
        # Also without ``known``: a run that was cut off left the signal without its details,
        # and it may have been shared since. Without a copy this writes nothing.
        copy = projection.refresh_signal_projection_row(src, target_scope="shared", actor=actor)
    if copy:
        try:
            projection.refresh_signal_projection_point(
                copy, src, target_scope="shared", actor=actor
            )
        except Exception as exc:  # noqa: BLE001
            # The copy's row is already written, so only its vector is old. Raising would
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
    # Removing a calendar does not stop a poll that is already running.
    if run.source_removed():
        now = _owner(user_id, signal_id)
        if now and now["source_id"] == run.source_id:
            _remove(user_id, signal_id)
        return
    if known:
        result.changed += 1
    else:
        result.new += 1


def _remove(user_id: str, signal_id: str, *, shared: bool = True) -> None:
    if shared:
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
