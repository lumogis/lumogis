# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""CalDAV calendar adapter (optional).

Active when a per-user CalDAV credential row exists (or, under
``AUTH_ENABLED=false``, when ``CALENDAR_CALDAV_URL`` is set in the
process environment as the ``"default"`` user's fallback).

``read`` returns every occurrence of every event in a configurable window
(``CALENDAR_LOOKAHEAD_HOURS``, default 24h — deployment-wide in v1; per-user
lookahead is a deferred follow-up). ``recheck`` asks for one of them again.
``services.calendar_events`` stores the result.

Repeating events are expanded here, one event at a time, and not by
``calendar.search(expand=True)``: there, one event with an unreadable date fails
the whole calendar.

Credential resolution lives in :mod:`services.caldav_credentials`;
this adapter calls :func:`services.caldav_credentials.load_connection`
once per poll cycle and caches the result on the instance. ``ping``,
``read``, ``recheck`` and ``poll`` MUST NEVER raise out of this module — every resolution
failure path returns ``False`` / ``[]`` after a structured warning
log whose fields are exactly ``{user_id, connector, code}``. The
exception object is never logged, only its type (security: the
caldav / requests / urllib3 stack can carry credential URLs in
``repr(exc)``); pinned by
``test_adapter_skip_log_does_not_leak_credentials``.
"""

import logging
import os
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from datetime import timezone
from typing import Any
from typing import Optional
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from connectors.registry import CALDAV
from connectors.registry import UnknownConnector
from models.calendar import CalendarOccurrence
from models.calendar import CalendarSnapshot
from models.calendar import Recheck
from models.signals import Signal
from models.signals import SourceConfig
from services.caldav_credentials import CaldavConnection
from services.connector_credentials import ConnectorNotConfigured
from services.connector_credentials import CredentialUnavailable
from services.online_activity import member_timezone
from services.point_ids import caldav_signal_id

from services import caldav_credentials

_log = logging.getLogger(__name__)


_TIMEOUT_S = 30
_DAY = timedelta(days=1)

# More than a day ever holds; bounds what one broken or hostile calendar can queue
# for the language model.
_MAX_OCCURRENCES = 100

# What a repeating event may ask for. The library steps through every date since the
# start, so a rule by the second, or `INTERVAL=0`, never ends, and anyone can send one
# in an invitation. Calendar apps offer none of what is refused here.
_FREQUENCIES = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
_MAX_TIMES_A_DAY = 24
_FIRST_YEAR = 1900
_MAX_REPEATED_LENGTH = timedelta(days=366)

_MAX_TITLE = 500
_MAX_LOCATION = 1_000
_MAX_DESCRIPTION = 10_000

_CONNECTION_UNRESOLVED = object()
"""Sentinel for the per-instance connection cache.

Distinguishes "not yet resolved" from "resolved to None" (failed
resolution that should still be re-attempted on next poll cycle =
next ``CalendarAdapter`` instance, never on the same instance).
"""


class CalendarAdapter:
    def __init__(self, config: SourceConfig) -> None:
        self._config = config
        self._lookahead_hours = int(os.environ.get("CALENDAR_LOOKAHEAD_HOURS", "24"))
        self._connection: object = _CONNECTION_UNRESOLVED
        # From the last ``read``: the addresses of each UID's objects, and where the
        # calendars live. ``recheck`` sends the login only there: a stored
        # address may be from an account used before.
        self._urls: dict[str, set[str]] = {}
        self._origins: set[tuple] = set()

    # ------------------------------------------------------------------
    # Public interface (SignalSource protocol)
    # ------------------------------------------------------------------

    def ping(self) -> bool:
        conn = self._get_connection()
        if conn is None:
            return False
        try:
            with self._client(conn) as client:
                client.principal()
            return True
        except Exception as exc:  # noqa: BLE001
            _log.debug("CalDAV ping failed: type=%s", type(exc).__name__)
            return False

    def poll(self) -> list[Signal]:
        """The window's occurrences as signals; ``[]`` on failure.

        Kept for the ``SignalSource`` port. The poll job uses ``read``, which also
        says what went wrong.
        """
        snapshot = self.read()
        return [self.to_signal(o, snapshot.zone) for o in snapshot.occurrences]

    def read(self, start: datetime | None = None, end: datetime | None = None) -> CalendarSnapshot:
        """Every occurrence that overlaps ``[start, end)``, soonest first."""
        self._origins = set()
        self._urls = {}
        start = start or datetime.now(timezone.utc)
        end = end or start + timedelta(hours=self._lookahead_hours)
        zone, _ = member_timezone(self._config.user_id)

        def failed(code: str) -> CalendarSnapshot:
            return CalendarSnapshot(start=start, end=end, zone=zone, error_code=code)

        conn = self._get_connection()
        if conn is None:
            return failed("credential")

        found: dict[tuple[str, str], CalendarOccurrence] = {}
        unreadable = 0
        calendar_failed = False
        try:
            with self._client(conn) as client:
                for calendar in client.principal().calendars():
                    self._origins.add(_origin(str(calendar.url)))
                    try:
                        occurrences, bad = _read_calendar(calendar, start, end, zone, self._urls)
                    except Exception as exc:  # noqa: BLE001 - the other calendars still count
                        _log.error("CalDAV event fetch error: type=%s", type(exc).__name__)
                        calendar_failed = True
                        continue
                    unreadable += bad
                    for occ in occurrences:
                        # The same invitation in two calendars is one event.
                        found.setdefault((occ.uid, occ.occurrence), occ)
        except Exception as exc:  # noqa: BLE001
            _log.error("CalDAV connection error: type=%s", type(exc).__name__)
            return failed(_error_code(exc))

        ordered = sorted(found.values(), key=lambda o: (o.starts_at, o.uid, o.occurrence))
        if len(ordered) > _MAX_OCCURRENCES:
            _log.warning(
                "calendar source %s: %d occurrences, only the first %d are read",
                self._config.id,
                len(ordered),
                _MAX_OCCURRENCES,
            )
        if unreadable:
            _log.warning(
                "calendar source %s: %d events could not be read", self._config.id, unreadable
            )
        error_code = None
        if calendar_failed:
            error_code = "poll_failed"
        elif unreadable:
            error_code = "events_unreadable"
        return CalendarSnapshot(
            start=start,
            end=end,
            zone=zone,
            occurrences=tuple(ordered[:_MAX_OCCURRENCES]),
            unreadable=unreadable,
            error_code=error_code,
        )

    def recheck(
        self, object_url: str, uid: str, occurrence: str, start: datetime, end: datetime
    ) -> Recheck:
        """Ask for the event an occurrence came from. Call ``read`` first.

        A one-off event, or a changed date of a series, is ``found`` wherever it is
        now, so one that moved to next week keeps its row. Anything short of a clear
        answer is ``unknown``.
        """
        conn = self._get_connection()
        # A changed date can be an object of its own, so ask for all of them.
        urls = sorted({object_url} | self._urls.get(uid, set()))
        if conn is None or any(_origin(url) not in self._origins for url in urls):
            return Recheck("unknown")
        zone, _ = member_timezone(self._config.user_id)
        try:
            events: list[Any] = []
            with self._client(conn) as client:
                for url in urls:
                    response = client.request(url, "GET")
                    if response.status in (404, 410):
                        continue
                    found = [e for e in _parse(response.raw) if _uid(e, url) == uid]
                    if not found:  # an error page or a sign-in page, for example
                        return Recheck("unknown")
                    events += found
            changed = [e for e in events if occurrence and _own_slot(e) == occurrence]
            if changed:
                occ = _occurrence(changed[-1], object_url, zone, occurrence)
                return Recheck("found", occ) if occ else Recheck("gone")
            if not events:
                return Recheck("gone")
            for occ in _expand(events, object_url, start, end, zone, anywhere=not occurrence):
                if occ.occurrence == occurrence:
                    return Recheck("found", occ)
            return Recheck("gone")
        except Exception as exc:  # noqa: BLE001
            _log.warning("CalDAV recheck failed: type=%s", type(exc).__name__)
            return Recheck("unknown")

    def to_signal(self, occ: CalendarOccurrence, zone: ZoneInfo) -> Signal:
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
            signal_id=caldav_signal_id(self._config.user_id, occ.uid, occ.occurrence),
            source_id=self._config.id,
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
            user_id=self._config.user_id,
            source_type="caldav",
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _client(conn: CaldavConnection):
        import caldav

        return caldav.DAVClient(
            url=conn.base_url,
            username=conn.username,
            password=conn.password,
            timeout=_TIMEOUT_S,
        )

    def _get_connection(self) -> Optional[CaldavConnection]:
        """Resolve and cache the per-user CalDAV connection.

        Returns ``None`` (after a structured WARNING) when:

        * no row exists and the env fallback is unusable
          (``ConnectorNotConfigured``) — code ``connector_not_configured``;
        * the registry wiring regressed and ``caldav`` is unknown
          (``UnknownConnector`` — defensive; should be unreachable
          per ``test_caldav_is_registered``) — code
          ``connector_not_configured``;
        * the substrate decrypt failed or the payload is structurally
          malformed (``CredentialUnavailable``) — code
          ``credential_unavailable``;
        * a required field is empty or ``base_url`` fails the URL
          shape rule (``ValueError``) — code ``credential_unavailable``.

        Logging discipline (security-critical): the exception object
        is NEVER included in the log record. No ``%s`` / ``%r`` of
        the exception, no ``exc_info=`` — the caldav / requests /
        urllib3 stack can carry credential URLs in ``repr(exc)``.
        Pinned by ``test_adapter_skip_log_does_not_leak_credentials``.

        The cache lifetime is the ``CalendarAdapter`` instance (one
        instance per scheduled poll cycle), so credential rotation
        and row deletion take effect on the next poll without a
        process restart.
        """
        if self._connection is not _CONNECTION_UNRESOLVED:
            return self._connection  # type: ignore[return-value]

        try:
            conn = caldav_credentials.load_connection(self._config.user_id)
        except ConnectorNotConfigured:
            self._log_skip("connector_not_configured")
            self._connection = None
            return None
        except UnknownConnector:
            # Defensive — registry regressed and dropped 'caldav'.
            # Maps to connector_not_configured per plan §Error
            # handling contract (mis-deploy → no poll).
            self._log_skip("connector_not_configured")
            self._connection = None
            return None
        except CredentialUnavailable:
            self._log_skip("credential_unavailable")
            self._connection = None
            return None
        except ValueError:
            # Empty required field, or base_url failed the URL rule.
            # Maps to credential_unavailable (a row IS present, it's
            # just unusable). Never connector_not_configured.
            self._log_skip("credential_unavailable")
            self._connection = None
            return None

        self._connection = conn
        return conn

    def _log_skip(self, code: str) -> None:
        """Emit the structured "poll skipped" warning.

        Fields are exactly ``{user_id, connector, code}`` — the
        exception object is deliberately excluded (see
        :meth:`_get_connection` docstring). The message is a fixed
        literal, never a format string carrying credential
        substrings.
        """
        _log.warning(
            "caldav: poll skipped",
            extra={
                "user_id": self._config.user_id,
                "connector": CALDAV,
                "code": code,
            },
        )


# ----------------------------------------------------------------------
# iCalendar text to occurrences
# ----------------------------------------------------------------------


def _read_calendar(
    calendar: Any, start: datetime, end: datetime, zone: ZoneInfo, urls: dict[str, set[str]]
) -> tuple[list[CalendarOccurrence], int]:
    """``(occurrences, how many events could not be read)`` for one calendar.

    Adds the addresses of each UID's objects to ``urls``.
    """
    # A day wider on each side: a server places whole-day events and times without a
    # zone in its own time zone. `_expand` applies the exact window.
    objects = calendar.search(
        start=start - _DAY, end=end + _DAY, event=True, expand=False, post_filter=False
    )
    # Text that is not iCalendar at all is left out by the library without a word, so it
    # is not counted here. `recheck` keeps such an object from being taken for deleted.
    unreadable = 0
    # By UID, because some servers keep a changed date of a series as its own object.
    groups: dict[str, list[tuple[Any, str]]] = {}
    for obj in objects:
        url = str(obj.url or "")
        try:
            events = list(obj.icalendar_instance.walk("VEVENT"))
        except Exception as exc:  # noqa: BLE001
            _log.debug("Unreadable CalDAV object: type=%s", type(exc).__name__)
            events = []
        if not events:
            unreadable += 1
        for event in events:
            uid = _uid(event, url)
            groups.setdefault(uid, []).append((event, url))
            urls.setdefault(uid, set()).add(url)

    occurrences: list[CalendarOccurrence] = []
    for members in groups.values():
        # The series itself rather than a changed date of it: that one is always there.
        url = next((u for e, u in members if not e.get("RECURRENCE-ID")), members[0][1])
        try:
            occurrences += _expand([e for e, _ in members], url, start, end, zone)
        except Exception as exc:  # noqa: BLE001
            _log.debug("Unreadable CalDAV event: type=%s", type(exc).__name__)
            unreadable += 1
    return occurrences, unreadable


def _parse(data: Any) -> list[Any]:
    from icalendar import Calendar

    return [
        event for cal in Calendar.from_ical(data, multiple=True) for event in cal.walk("VEVENT")
    ]


def _expand(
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
            _refuse_endless(event)
            series.add_component(event)
        found = recurring_ical_events.of(series).between(start - _DAY, end + _DAY)
    else:
        # Not through the library: it gives a one-off event a RECURRENCE-ID too (its
        # start), and a moved event would then look like a new one.
        found = events[:1]

    out = []
    for event in found:
        slot = _own_slot(event) if repeats else ""
        occ = _occurrence(event, object_url, zone, slot)
        if occ is None:
            continue
        in_window = occ.starts_at < end and (
            occ.ends_at > start or start <= occ.starts_at == occ.ends_at
        )
        if in_window or (anywhere and not repeats):
            out.append(occ)
    return out


def _occurrence(
    event: Any, object_url: str, zone: ZoneInfo, slot: str
) -> CalendarOccurrence | None:
    """One event at its own time, or ``None`` when it is cancelled."""
    starts_at, all_day = _instant(event.start, zone)
    ends_at, _ = _instant(event.end, zone)
    if _text(event, "STATUS").upper() == "CANCELLED":
        return None
    return CalendarOccurrence(
        uid=_uid(event, object_url),
        occurrence=slot,
        title=_text(event, "SUMMARY")[:_MAX_TITLE] or "Calendar Event",
        location=_text(event, "LOCATION")[:_MAX_LOCATION],
        description=_text(event, "DESCRIPTION")[:_MAX_DESCRIPTION],
        starts_at=starts_at,
        ends_at=max(ends_at, starts_at),
        all_day=all_day,
        object_url=object_url,
    )


def _refuse_endless(event: Any) -> None:
    """Raise for a repeating event that could keep the library busy for minutes or for ever."""
    if event.duration > _MAX_REPEATED_LENGTH:
        raise ValueError("repeated event is too long")
    rule = event.get("RRULE")
    if not rule:
        return
    if isinstance(rule, list):
        raise ValueError("more than one repeat rule")
    times_a_day = len(rule.get("BYHOUR", [0])) * len(rule.get("BYMINUTE", [0]))
    if (
        str(rule["FREQ"][0]).upper() not in _FREQUENCIES
        or rule.get("INTERVAL", [1])[0] < 1
        or rule.get("BYSECOND")
        or times_a_day > _MAX_TIMES_A_DAY
        or event.start.year < _FIRST_YEAR
    ):
        raise ValueError("repeat rule is not one a calendar app makes")


def _instant(value: date | datetime, zone: ZoneInfo) -> tuple[datetime, bool]:
    """``(UTC time, was it a whole day)``. Dates and times without a zone are local."""
    whole_day = not isinstance(value, datetime)
    moment = datetime.combine(value, time.min) if whole_day else value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    return moment.astimezone(timezone.utc), whole_day


def _own_slot(event: Any) -> str:
    """The date in the series that this event stands for, or ``""``."""
    recurrence_id = event.get("RECURRENCE-ID")
    if recurrence_id is None:
        return ""
    value = recurrence_id.dt
    if isinstance(value, datetime) and value.tzinfo is not None:
        value = value.astimezone(timezone.utc)
    return value.isoformat()


def _text(event: Any, key: str) -> str:
    value = event.get(key)
    if isinstance(value, list):  # a property that must be there once, but is repeated
        value = value[0]
    # Postgres refuses NUL in text.
    return str(value or "").replace("\x00", "").strip()


def _uid(event: Any, object_url: str) -> str:
    return _text(event, "UID") or object_url


def _origin(url: str) -> tuple:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port


def _error_code(exc: Exception) -> str:
    """The poll health code. The HTTP library's errors are ``OSError``."""
    try:
        from caldav.lib.error import AuthorizationError
    except ImportError:
        return "poll_failed"
    if isinstance(exc, AuthorizationError):
        return "credential"
    return "network" if isinstance(exc, OSError) else "poll_failed"
