# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A calendar file behind a private link (iCalendar over http, https or webcal).

The link is a password: whoever has it can read the calendar. Nothing here puts it,
or the text of an error that could quote it, into a log line or an exception.

A reader follows ``services.calendar_events.CalendarReader``. ``read`` downloads the
whole file once; ``recheck`` answers from that file. It never raises.
"""

import hashlib
import logging
import os
import re
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from typing import Any
from zoneinfo import ZoneInfo

from models.calendar import CalendarOccurrence
from models.calendar import CalendarSnapshot
from models.calendar import Recheck
from models.signals import Signal
from models.signals import SourceConfig
from services.online_activity import member_timezone
from services.outbound_signal_fetch import LeadsHome
from services.outbound_signal_fetch import OutboundURLBlocked
from services.outbound_signal_fetch import fetch_private

from services import ical_events

_log = logging.getLogger(__name__)

# The server's way of saying that this link opens nothing.
_GONE = (401, 403, 404, 410)

# A value the library could not read in one of these hides the event: without them it could
# be shown at the wrong time, or be taken for gone. ``None``: a line with no readable name.
_DECIDING = {None, "DTSTART", "DTEND", "DURATION", "RECURRENCE-ID", "RRULE", "RDATE"} | {
    "EXDATE",
    "UID",
    "STATUS",
}


def normalise(link: str) -> str | None:
    """The address to download, or ``None`` when it is not http, https or webcal."""
    scheme, sep, rest = link.strip().partition("://")
    scheme = scheme.lower()
    if scheme in ("webcal", "webcals"):
        scheme = "https"
    if not sep or scheme not in ("http", "https"):
        return None
    return f"{scheme}://{rest}"


@dataclass
class _File:
    """The events of one downloaded calendar file, by UID."""

    events: dict[str, list[Any]] = field(default_factory=dict)
    unreadable: set[str] = field(default_factory=set)
    # An event too broken to say its UID: then no absent UID can be called gone.
    nameless: bool = False
    names: tuple[str, ...] = ()


class CalendarLinkAdapter:
    def __init__(self, config: SourceConfig, link: str) -> None:
        self._config = config
        self._link = link
        self._lookahead_hours = int(os.environ.get("CALENDAR_LOOKAHEAD_HOURS", "24"))
        self._file: _File | None = None
        self._zone: ZoneInfo | None = None
        # The note on the link from this instance's last download; None before one.
        self.at_home: bool | None = None

    def read(
        self,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        zone: ZoneInfo | None = None,
    ) -> CalendarSnapshot:
        """Every occurrence that overlaps ``[start, end)``, soonest first."""
        self._file = None
        start = start or datetime.now(timezone.utc)
        end = end or start + timedelta(hours=self._lookahead_hours)
        if zone is None:
            zone, _ = member_timezone(self._config.user_id)
        self._zone = zone

        file, error_code = self._download()
        if file is None:
            _log.warning("calendar source %s: not read, code=%s", self._config.id, error_code)
            return CalendarSnapshot(start=start, end=end, zone=zone, error_code=error_code)
        self._file = file
        groups = {
            uid: [(event, "") for event in events]
            for uid, events in file.events.items()
            if uid not in file.unreadable
        }
        occurrences, bad, skipped = ical_events.expand_groups(groups, start, end, zone)
        counted = len(file.unreadable) + bad
        file.unreadable |= skipped  # a recheck says "unknown" for these
        return ical_events.snapshot_of(
            self._config.id,
            start,
            end,
            zone,
            occurrences,
            counted,
            names=file.names,
        )

    def recheck(
        self, object_url: str, uid: str, occurrence: str, start: datetime, end: datetime
    ) -> Recheck:
        """What the file of the last ``read`` says about one occurrence."""
        file = self._file
        if (
            file is None
            or uid in file.unreadable
            or (file.nameless and uid not in file.events)
            # An event that shared its UID with one that can't be read today.
            or any(uid.startswith(f"{shared}-") for shared in file.unreadable)
        ):
            return Recheck("unknown")
        try:
            return ical_events.settle(
                file.events.get(uid, []), "", occurrence, start, end, self._zone
            )
        except Exception as exc:  # noqa: BLE001
            _log.debug("calendar link recheck failed: type=%s", type(exc).__name__)
            return Recheck("unknown")

    def to_signal(self, occ: CalendarOccurrence, zone: ZoneInfo) -> Signal:
        return ical_events.to_signal(self._config, occ, zone)

    def _download(self) -> tuple[_File | None, str | None]:
        """``(file, None)`` or ``(None, problem code)``."""
        url = normalise(self._link)
        if url is None:
            return None, "address_refused"
        try:
            got = fetch_private(url, allow_home=self._config.at_home is not False)
            self.at_home = got.first_home
        except LeadsHome:
            return None, "leads_home"
        except OutboundURLBlocked:
            return None, "address_refused"
        except Exception as exc:  # noqa: BLE001 - the type only, the text can quote the link
            _log.debug("calendar link fetch failed: type=%s", type(exc).__name__)
            return None, "network"
        if got.too_large:
            return None, "too_large"
        if got.status in _GONE:
            return None, "link_gone"
        if got.text is None:
            return None, "network"
        try:
            return _parse_file(got.text), None
        except Exception as exc:  # noqa: BLE001 - a file from anyone
            _log.debug("calendar link is no calendar: type=%s", type(exc).__name__)
            return None, "not_a_calendar"


def _parse_file(text: str) -> _File:
    """Raises when there is no calendar in ``text``, also when the file is cut off."""
    calendars = [c for c in ical_events.parse(text) if c.name == "VCALENDAR"]
    if not calendars:
        raise ValueError("no VCALENDAR")
    file = _File(
        names=tuple(
            _unescape(name) for c in calendars if (name := ical_events.text_of(c, "X-WR-CALNAME"))
        )
    )
    for calendar in calendars:
        for event in calendar.walk("VEVENT"):
            broken = "DTSTART" not in event or any(
                (name and name.upper()) in _DECIDING for name, _ in event.errors
            )
            uid = ical_events.text_of(event, "UID")
            if not uid:
                file.nameless = file.nameless or broken
                # Without an identity of its own, every such event would count as one.
                uid = _made_up_uid(event)
                event["UID"] = uid
            if broken:
                file.unreadable.add(uid)
            file.events.setdefault(uid, []).append(event)
    _one_event_per_uid(file)
    return file


def _one_event_per_uid(file: _File) -> None:
    """Sort out events that share a UID and are not changed dates of a series.

    The highest SEQUENCE wins. Of those with the same one, another start time means another
    event, and each of them gets a UID of its own. If one kept the plain UID, another would
    inherit its row, and what is shared with the household, once it moves or goes.
    """
    for uid, events in list(file.events.items()):
        whole = [e for e in events if "RECURRENCE-ID" not in e]
        if len(whole) < 2 or uid in file.unreadable:
            continue
        top = max(_sequence(e) for e in whole)
        by_start: dict[bytes, Any] = {}
        for event in whole:
            if _sequence(event) == top:
                by_start[_as_written(event.get("DTSTART"))] = event
        changed = [e for e in events if "RECURRENCE-ID" in e]
        starts = sorted(by_start)  # so the file's order does not matter
        if len(starts) == 1 or changed:  # changed dates belong to one series: the first
            file.events[uid] = [by_start[starts.pop(0)], *changed]
        else:
            del file.events[uid]
        for start in starts:
            own = f"{uid}-{hashlib.sha256(start).hexdigest()[:16]}"
            by_start[start]["UID"] = own
            file.events[own] = [by_start[start]]


def _sequence(event: Any) -> int:
    try:
        return int(event.get("SEQUENCE", 0))
    except (TypeError, ValueError):
        return 0


def _unescape(text: str) -> str:
    """The library leaves the escapes of a property it does not know."""
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m[1] in "nN" else m[1], text)


def _as_written(value: Any) -> bytes:
    """A property's value as bytes, also when it is missing or there twice."""
    raw = value.to_ical() if hasattr(value, "to_ical") else str(value)
    return raw if isinstance(raw, bytes) else raw.encode("utf-8", "replace")


def _made_up_uid(event: Any) -> str:
    parts = [_as_written(event.get(key)) for key in ("DTSTART", "DTEND", "SUMMARY")]
    return "no-uid-" + hashlib.sha256(b"\0".join(parts)).hexdigest()
