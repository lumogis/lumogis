# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Read the house: the household's Home Assistant and, when connected, Frigate.

The read-the-house API other code calls (the two chat tools today; the morning brief and
the voice path later). Everything is read-only and nothing read is stored. At most two
house reads run at once; a third waits two seconds and then gives up with
:class:`HouseBusy`, so a chat turn's worst case is bounded.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

from services.house import compaction
from services.house import morning
from services.house import service
from services.house import state as state_mod
from services.house.connection import house_available
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.house.windows import BadWindow

_log = logging.getLogger(__name__)

StateResult = state_mod.StateResult
TimelineResult = compaction.TimelineResult

MAX_CONCURRENT_READS = 2
BUSY_WAIT_SEC = 2.0
_slots = threading.BoundedSemaphore(MAX_CONCURRENT_READS)
# Writes have their own single slot (LUM-907): two slow timeline reads must not make every
# voice command "busy", and there is one Home Assistant writer.
_write_slot = threading.BoundedSemaphore(1)


def _acquire() -> None:
    if not _slots.acquire(timeout=BUSY_WAIT_SEC):
        _log.info("house: two reads already running; this one gave up")
        raise HouseBusy()


@contextmanager
def write_slot() -> Iterator[None]:
    """The one write slot; waits two seconds, then raises :class:`HouseBusy`."""
    if not _write_slot.acquire(timeout=BUSY_WAIT_SEC):
        _log.info("house: a write is already running; this one gave up")
        raise HouseBusy()
    try:
        yield
    finally:
        _write_slot.release()


def write_act(*args, **kwargs):
    """Operate one ordinary device (``ha_write.act``). The slot is taken inside, after the
    slow loads."""
    from services.house import ha_write

    return ha_write.act(*args, **kwargs)


def read_state(
    things: list[str] | None = None,
    *,
    room: str | None = None,
    room_hint: str | None = None,
    now: datetime | None = None,
    speaker_view: bool = False,
) -> StateResult:
    """Current state of named things or kinds, in a room if one is given (or locks, doors,
    garage and alarm when nothing is named)."""
    _acquire()
    try:
        return service.read_state(
            things, room=room, room_hint=room_hint, now=now, speaker_view=speaker_view
        )
    finally:
        _slots.release()


def morning_needs(*, now: datetime, zone: ZoneInfo) -> morning.HouseNeeds:
    """What the house needs today (``morning.read``), for the morning message and page."""
    _acquire()
    try:
        return morning.read(now=now, zone=zone)
    finally:
        _slots.release()


def timeline(
    window: str | None = None,
    about: str | None = None,
    start: str | None = None,
    end: str | None = None,
    *,
    room: str | None = None,
    room_hint: str | None = None,
    now: datetime | None = None,
    speaker_view: bool = False,
) -> TimelineResult:
    """What happened in a period, compacted by Core. Callers render ``TimelineResult`` themselves
    or use :func:`render_timeline`."""
    _acquire()
    try:
        return service.read_timeline(
            window,
            about,
            start,
            end,
            room=room,
            room_hint=room_hint,
            now=now,
            speaker_view=speaker_view,
        )
    finally:
        _slots.release()


render_timeline = compaction.render
render_state = state_mod.render

__all__ = [
    "BadWindow",
    "HouseBusy",
    "HouseNotConnected",
    "HouseReadError",
    "StateResult",
    "TimelineResult",
    "house_available",
    "morning_needs",
    "read_state",
    "render_state",
    "render_timeline",
    "timeline",
    "write_act",
    "write_slot",
]
