# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""iCalendar events to occurrences, signals and words.

Used by both calendar readers: ``adapters.calendar_adapter`` (CalDAV) and
``adapters.calendar_link`` (a calendar file behind a private link).
"""

import logging
import re
import threading
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from datetime import timezone
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

from models.calendar import CalendarOccurrence
from models.calendar import CalendarSnapshot
from models.calendar import Recheck
from models.signals import Signal
from models.signals import SourceConfig
from services.point_ids import caldav_signal_id

_log = logging.getLogger(__name__)

_DAY = timedelta(days=1)

# More than a day ever holds; bounds what one broken or hostile calendar can queue
# for the language model.
MAX_OCCURRENCES = 100

# What a repeating event may ask for. The library steps through every date since the
# start, so a rule by the second, or `INTERVAL=0`, never ends, and anyone can send one
# in an invitation. Calendar apps offer none of what is refused here.
_FREQUENCIES = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
_MAX_TIMES_A_DAY = 24
_FIRST_YEAR = 1900
_MAX_REPEATED_LENGTH = timedelta(days=366)

# How long one read may spend expanding: a rule that never matches takes seconds.
EXPAND_SECONDS = 20.0

# A real zone has a few lines and two rules, or some dozen with its whole history. Each rule
# can cost a fraction of a second for every time that is converted.
_MAX_ZONE_BYTES = 64 * 1024
_MAX_ZONE_RULES = 30

# Alarms, tasks and the like: nothing here reads them, and one bad value in them would make
# the whole file unreadable.
_EXTRAS = {"VALARM", "VTODO", "VJOURNAL", "VFREEBUSY"}
# Tried once for each run of line ends, so a file of empty lines stays quick.
_FOLD = re.compile(r"(?<![\r\n])(?:\r?\n)+[ \t]")
_NEWLINE = re.compile(r"\r?\n")
_PARSING = threading.Lock()

_MAX_TITLE = 500
_MAX_LOCATION = 1_000
_MAX_DESCRIPTION = 10_000

# Fixed English names: the words must not follow the process locale.
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def expand_groups(
    groups: dict[str, list[tuple[Any, str]]],
    start: datetime,
    end: datetime,
    zone: ZoneInfo,
    deadline: float | None = None,
) -> tuple[list[CalendarOccurrence], int, set[str]]:
    """``(occurrences, how many events could not be read, UIDs there was no time for)``.

    ``groups`` holds the ``(event, object address)`` pairs of each UID. ``deadline`` is a
    ``time.monotonic()`` stamp that several calls of one read share.
    """
    if deadline is None:
        deadline = monotonic() + EXPAND_SECONDS
    occurrences: list[CalendarOccurrence] = []
    unreadable = 0
    skipped: set[str] = set()
    for uid, members in groups.items():
        if monotonic() >= deadline:
            skipped.add(uid)
            continue
        # The series itself rather than a changed date of it: that one is always there.
        url = next((u for e, u in members if not e.get("RECURRENCE-ID")), members[0][1])
        try:
            occurrences += expand([e for e, _ in members], url, start, end, zone)
        except Exception as exc:  # noqa: BLE001
            _log.debug("Unreadable calendar event: type=%s", type(exc).__name__)
            unreadable += 1
    return occurrences, unreadable + len(skipped), skipped


def snapshot_of(
    source_id: str,
    start: datetime,
    end: datetime,
    zone: ZoneInfo,
    occurrences: list[CalendarOccurrence],
    unreadable: int,
    *,
    error_code: str | None = None,
    names: tuple[str, ...] = (),
) -> CalendarSnapshot:
    """What one read found: soonest first, one of each event, bounded."""
    unique: dict[tuple[str, str], CalendarOccurrence] = {}
    for occ in occurrences:
        # The same invitation in two calendars is one event.
        unique.setdefault((occ.uid, occ.occurrence), occ)
    ordered = sorted(unique.values(), key=lambda o: (o.starts_at, o.uid, o.occurrence))
    if len(ordered) > MAX_OCCURRENCES:
        _log.warning(
            "calendar source %s: %d occurrences, only the first %d are read",
            source_id,
            len(ordered),
            MAX_OCCURRENCES,
        )
    if unreadable:
        _log.warning("calendar source %s: %d events could not be read", source_id, unreadable)
        error_code = error_code or "events_unreadable"
    return CalendarSnapshot(
        start=start,
        end=end,
        zone=zone,
        occurrences=tuple(ordered[:MAX_OCCURRENCES]),
        unreadable=unreadable,
        error_code=error_code,
        names=names,
    )


def parse(data: str | bytes) -> list[Any]:
    """The calendars in a file or a CalDAV object. Raises ``ValueError``.

    Every time zone the file defines is checked before it can be used, and the library's
    memory of zones is emptied: it would give the next file this one's zone of that name.
    """
    from icalendar import Calendar
    from icalendar.timezone import tzp
    from icalendar.timezone.zoneinfo import ZONEINFO

    class Checked(ZONEINFO):
        def create_timezone(self, tz):
            _refuse_endless_zone(tz)
            return super().create_timezone(tz)

    if isinstance(data, bytes):
        data = data.decode("utf-8", errors="replace")
    text = _without_extras(data)
    with _PARSING:
        tzp.use(Checked())
        return Calendar.from_ical(text, multiple=True)


def _without_extras(text: str) -> str:
    """``text`` unfolded, without a byte order mark and without whole ``_EXTRAS`` blocks."""
    kept: list[str] = []
    opened: list[tuple[str, int]] = []  # (block name, index of its BEGIN line)
    for line in _NEWLINE.split(_FOLD.sub("", text.lstrip("\ufeff"))):
        if not line:
            continue
        key, _, name = line.partition(":")
        key = key.upper()
        if key == "BEGIN":
            opened.append((name.upper(), len(kept)))
        kept.append(line)
        if key == "END":
            if opened and opened[-1][0] == name.upper():
                block, at = opened.pop()
                if block in _EXTRAS:
                    del kept[at:]
            else:
                opened.clear()  # the blocks do not fit: none of them is whole
    return "\r\n".join(kept)


def _refuse_endless_zone(component: Any) -> None:
    """Raise for a time zone whose rule is not the yearly change of a real one.

    Converting one time with a rule by the second never ends. This reads the text that
    ``dateutil`` will read, split into lines the way it splits it.
    """
    raw = component.to_ical()
    if len(raw) > _MAX_ZONE_BYTES:
        raise ValueError("time zone is too long")
    lines: list[str] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        line = line.rstrip()
        if line.startswith(" ") and lines:
            lines[-1] += line[1:]
        elif line:
            lines.append(line)
    rules = 0
    for line in lines:
        name, _, value = line.partition(":")
        if name.split(";")[0].upper() not in ("RRULE", "EXRULE"):
            continue
        rules += 1
        if rules > _MAX_ZONE_RULES:
            raise ValueError("time zone has too many rules")
        parts = [part.partition("=")[::2] for part in value.upper().split(";")]
        if {v for k, v in parts if k == "FREQ"} != {"YEARLY"} or any(
            k in ("BYHOUR", "BYMINUTE", "BYSECOND")
            or (k == "INTERVAL" and not (v.isdigit() and int(v) >= 1))
            for k, v in parts
        ):
            raise ValueError("time zone rule is not one a calendar app makes")


def expand(
    events: list[Any],
    object_url: str,
    start: datetime,
    end: datetime,
    zone: ZoneInfo,
    *,
    anywhere: bool = False,
) -> list[CalendarOccurrence]:
    """The occurrences of one UID that overlap ``[start, end)`` and are not cancelled.

    ``anywhere`` returns a one-off event whatever its date.
    """
    import recurring_ical_events
    from icalendar import Calendar

    repeats = any(e.get(key) for e in events for key in ("RRULE", "RDATE", "RECURRENCE-ID"))
    if repeats:
        series = Calendar()
        for event in events:
            refuse_endless(event)
            series.add_component(event)
        found = recurring_ical_events.of(series).between(start - _DAY, end + _DAY)
    else:
        # Not through the library: it gives a one-off event a RECURRENCE-ID too (its
        # start), and a moved event would then look like a new one.
        found = events[:1]

    out = []
    for event in found:
        slot = own_slot(event) if repeats else ""
        occ = occurrence_of(event, object_url, zone, slot)
        if occ is None:
            continue
        in_window = occ.starts_at < end and (
            occ.ends_at > start or start <= occ.starts_at == occ.ends_at
        )
        if in_window or (anywhere and not repeats):
            out.append(occ)
    return out


def occurrence_of(
    event: Any, object_url: str, zone: ZoneInfo, slot: str
) -> CalendarOccurrence | None:
    """One event at its own time, or ``None`` when it is cancelled."""
    starts_at, all_day = _instant(event.start, zone)
    ends_at, _ = _instant(event.end, zone)
    if text_of(event, "STATUS").upper() == "CANCELLED":
        return None
    return CalendarOccurrence(
        uid=uid_of(event, object_url),
        occurrence=slot,
        title=text_of(event, "SUMMARY")[:_MAX_TITLE] or "Calendar Event",
        location=text_of(event, "LOCATION")[:_MAX_LOCATION],
        description=text_of(event, "DESCRIPTION")[:_MAX_DESCRIPTION],
        starts_at=starts_at,
        ends_at=max(ends_at, starts_at),
        all_day=all_day,
        object_url=object_url,
    )


def refuse_endless(event: Any) -> None:
    """Raise for a repeating event that could keep the library busy for minutes or for ever."""
    if event.duration > _MAX_REPEATED_LENGTH:
        raise ValueError("repeated event is too long")
    rule = event.get("RRULE")
    if not rule:
        return
    if isinstance(rule, list):
        raise ValueError("more than one repeat rule")
    times_a_day = len(rule.get("BYHOUR", [0])) * len(rule.get("BYMINUTE", [0]))
    frequency = str(rule["FREQ"][0]).upper()
    if (
        frequency not in _FREQUENCIES
        or rule.get("INTERVAL", [1])[0] < 1
        or rule.get("BYSECOND")
        or times_a_day > _MAX_TIMES_A_DAY
        or (frequency != "YEARLY" and event.start.year < _FIRST_YEAR)
    ):
        raise ValueError("repeat rule is not one a calendar app makes")


def _instant(value: date | datetime, zone: ZoneInfo) -> tuple[datetime, bool]:
    """``(UTC time, was it a whole day)``. Dates and times without a zone are local."""
    whole_day = not isinstance(value, datetime)
    moment = datetime.combine(value, time.min) if whole_day else value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    return moment.astimezone(timezone.utc), whole_day


def own_slot(event: Any) -> str:
    """The date in the series that this event stands for, or ``""``."""
    recurrence_id = event.get("RECURRENCE-ID")
    if recurrence_id is None:
        return ""
    value = recurrence_id.dt
    if isinstance(value, datetime) and value.tzinfo is not None:
        value = value.astimezone(timezone.utc)
    return value.isoformat()


def text_of(event: Any, key: str) -> str:
    value = event.get(key)
    if isinstance(value, list):  # a property that must be there once, but is repeated
        value = value[0]
    # Postgres refuses NUL in text.
    return str(value or "").replace("\x00", "").strip()


def uid_of(event: Any, object_url: str) -> str:
    return text_of(event, "UID") or object_url


def settle(
    events: list[Any],
    object_url: str,
    occurrence: str,
    start: datetime,
    end: datetime,
    zone: ZoneInfo,
) -> Recheck:
    """Where one occurrence is now, given every event of its UID that the calendar has."""
    changed = [e for e in events if occurrence and own_slot(e) == occurrence]
    if changed:
        occ = occurrence_of(changed[-1], object_url, zone, occurrence)
        return Recheck("found", occ) if occ else Recheck("gone")
    if not events:
        return Recheck("gone")
    for occ in expand(events, object_url, start, end, zone, anywhere=not occurrence):
        if occ.occurrence == occurrence:
            return Recheck("found", occ)
    return Recheck("gone")


def to_signal(source: SourceConfig, occ: CalendarOccurrence, zone: ZoneInfo) -> Signal:
    lines = [f"Event: {occ.title}"]
    if occ.location:
        lines.append(f"Location: {occ.location}")
    if occ.description:
        lines.append(f"Description: {occ.description}")
    starts = occ.starts_at.astimezone(zone)
    ends = occ.ends_at.astimezone(zone)
    if occ.all_day:
        first, last = starts.date(), (ends - timedelta(microseconds=1)).date()
        lines.append(f"All day: {first}" + (f" to {last}" if last > first else ""))
    else:
        lines.append(f"Starts: {starts.isoformat()}")
        lines.append(f"Ends: {ends.isoformat()}")
    return Signal(
        signal_id=caldav_signal_id(source.user_id, occ.uid, occ.occurrence),
        source_id=source.id,
        title=f"Upcoming: {occ.title}",
        url="",
        published_at=occ.starts_at,
        content_summary="",
        raw_content="\n".join(lines),
        entities=[],
        topics=["calendar", "event"],
        importance_score=0.0,
        relevance_score=0.0,
        notified=False,
        created_at=datetime.now(timezone.utc),
        user_id=source.user_id,
        source_type="caldav",
    )


def _date_words(day: date) -> str:
    return f"{_DAYS[day.weekday()]} {day.day} {_MONTHS[day.month - 1]} {day.year}"


def day_words(moment: datetime, zone: ZoneInfo, *, with_time: bool = False) -> str:
    """``"Saturday 26 December 2026"`` (and ``", 15:30"``) for ``moment`` in ``zone``."""
    local = moment.astimezone(zone)
    words = _date_words(local.date())
    return f"{words}, {local:%H:%M}" if with_time else words


def when_words(occ: CalendarOccurrence, zone: ZoneInfo) -> str:
    """When an appointment is, in words."""
    # An end at midnight belongs to the day before it, as for whole days.
    last = (occ.ends_at - timedelta(microseconds=1)).astimezone(zone).date()
    first = occ.starts_at.astimezone(zone).date()
    if occ.all_day:
        words = _date_words(first)
        return f"{words} to {_date_words(last)}" if last > first else words
    words = day_words(occ.starts_at, zone, with_time=True)
    if last > first:
        words = f"{words} to {day_words(occ.ends_at, zone, with_time=True)}"
    return words
