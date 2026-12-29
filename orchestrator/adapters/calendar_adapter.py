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
import threading
import time
from contextlib import contextmanager
from datetime import datetime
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
from services.ical_events import uid_of
from services.online_activity import member_timezone
from services.outbound_http_url import OutboundResolveDeadline
from services.outbound_http_url import bounded_resolver
from services.outbound_signal_fetch import FEED_MAX_BYTES

from services import caldav_credentials
from services import ical_events

_log = logging.getLogger(__name__)


_TIMEOUT_S = 30
# All requests of one client together. ``_TIMEOUT_S`` only bounds each wait for bytes.
_TOTAL_S = 60
_DNS_SECONDS = 5.0
_DAY = timedelta(days=1)

_CONNECTION_UNRESOLVED = object()
"""Sentinel for the per-instance connection cache.

Distinguishes "not yet resolved" from "resolved to None" (failed
resolution that should still be re-attempted on next poll cycle =
next ``CalendarAdapter`` instance, never on the same instance).
"""


class CalendarAdapter:
    def __init__(self, config: SourceConfig, connection: CaldavConnection | None = None) -> None:
        self._config = config
        self._lookahead_hours = int(os.environ.get("CALENDAR_LOOKAHEAD_HOURS", "24"))
        # A calendar with a login of its own brings it; the others load the member's.
        self._own_login = connection is not None
        self._connection: object = connection or _CONNECTION_UNRESOLVED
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

    def read(
        self,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        zone: ZoneInfo | None = None,
    ) -> CalendarSnapshot:
        """Every occurrence that overlaps ``[start, end)``, soonest first.

        ``zone`` places whole-day events and times without a zone; None means the
        member's own (``member_timezone``).
        """
        self._origins = set()
        self._urls = {}
        start = start or datetime.now(timezone.utc)
        end = end or start + timedelta(hours=self._lookahead_hours)
        if zone is None:
            zone, _ = member_timezone(self._config.user_id)

        def failed(code: str) -> CalendarSnapshot:
            return CalendarSnapshot(start=start, end=end, zone=zone, error_code=code)

        conn = self._get_connection()
        if conn is None:
            return failed("credential")
        if self._own_login and (refused := _refusal(conn)):
            return failed(refused)

        found: list[CalendarOccurrence] = []
        names: list[str] = []
        unreadable = 0
        calendar_failed = False
        # The calendars of one login share the time there is for expanding.
        deadline = time.monotonic() + ical_events.EXPAND_SECONDS
        try:
            with self._client(conn) as client:
                calendars = client.principal().calendars()
                if not calendars:  # an ordinary web page answers like this
                    return failed("not_a_calendar")
                for calendar in calendars:
                    if name := _display_name(calendar):
                        names.append(name)
                    self._origins.add(_origin(str(calendar.url)))
                    try:
                        occurrences, bad = _read_calendar(
                            calendar, start, end, zone, self._urls, deadline
                        )
                    except Exception as exc:  # noqa: BLE001 - the other calendars still count
                        _log.error("CalDAV event fetch error: type=%s", type(exc).__name__)
                        calendar_failed = True
                        continue
                    unreadable += bad
                    found += occurrences
        except Exception as exc:  # noqa: BLE001
            _log.error("CalDAV connection error: type=%s", type(exc).__name__)
            return failed(_error_code(exc))

        return ical_events.snapshot_of(
            self._config.id,
            start,
            end,
            zone,
            found,
            unreadable,
            error_code="poll_failed" if calendar_failed else None,
            names=tuple(names),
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
                    found = [e for e in _events(response.raw) if uid_of(e, url) == uid]
                    if not found:  # an error page or a sign-in page, for example
                        return Recheck("unknown")
                    events += found
            return ical_events.settle(events, object_url, occurrence, start, end, zone)
        except Exception as exc:  # noqa: BLE001
            _log.warning("CalDAV recheck failed: type=%s", type(exc).__name__)
            return Recheck("unknown")

    def to_signal(self, occ: CalendarOccurrence, zone: ZoneInfo) -> Signal:
        return ical_events.to_signal(self._config, occ, zone)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    @contextmanager
    def _client(conn: CaldavConnection):
        import caldav

        with caldav.DAVClient(
            url=conn.base_url,
            username=conn.username,
            password=conn.password,
            timeout=_TIMEOUT_S,
        ) as client:
            watchdog = _bound(client.session)
            try:
                yield client
            finally:
                watchdog.cancel()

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


def _read_calendar(
    calendar: Any,
    start: datetime,
    end: datetime,
    zone: ZoneInfo,
    urls: dict[str, set[str]],
    deadline: float,
) -> tuple[list[CalendarOccurrence], int]:
    """``(occurrences, how many events could not be read)`` for one calendar.

    Adds the addresses of each UID's objects to ``urls``.
    """
    # A day wider on each side: a server places whole-day events and times without a
    # zone in its own time zone. `ical_events.expand` applies the exact window.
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
            # The text, not ``obj.icalendar_instance``: see ``ical_events.parse``.
            events = _events(obj.data)
        except Exception as exc:  # noqa: BLE001
            _log.debug("Unreadable CalDAV object: type=%s", type(exc).__name__)
            events = []
        if not events:
            unreadable += 1
        for event in events:
            uid = uid_of(event, url)
            groups.setdefault(uid, []).append((event, url))
            urls.setdefault(uid, set()).add(url)

    occurrences, bad, _ = ical_events.expand_groups(groups, start, end, zone, deadline)
    return occurrences, unreadable + bad


def _bound(session: Any) -> threading.Timer:
    """Give all of ``session``'s requests ``_TOTAL_S`` together, and no compressed answers.

    At the deadline the session is closed, which ends a wait for headers; a body is read
    in the pieces it arrives in, so that the time and its size can be looked at.
    """
    deadline = time.monotonic() + _TOTAL_S
    send = session.request

    def request(method, url, **kwargs):
        if time.monotonic() >= deadline:
            raise TimeoutError
        kwargs["headers"] = {**(kwargs.get("headers") or {}), "Accept-Encoding": "identity"}
        if str(method).upper() == "GET":
            # The library would read the body of a redirect itself, whatever its size.
            kwargs["allow_redirects"] = False
        response = send(method, url, stream=True, **kwargs)
        if (response.headers.get("content-encoding") or "identity").lower() != "identity":
            raise OSError("compressed answer")  # unpacked, it could be of any size
        body = bytearray()
        for piece in response.iter_content(-1):
            body += piece
            if time.monotonic() >= deadline or len(body) > FEED_MAX_BYTES:
                raise TimeoutError
        response._content, response._content_consumed = bytes(body), True
        return response

    session.request = request
    watchdog = threading.Timer(_TOTAL_S, session.close)
    watchdog.daemon = True
    watchdog.start()
    return watchdog


def _events(data: Any) -> list[Any]:
    return [event for cal in ical_events.parse(data) for event in cal.walk("VEVENT")]


def _refusal(conn: CaldavConnection) -> str | None:
    """Why this login is not used, as a problem code; checked before connecting."""
    if conn.username.strip() != conn.username or conn.password.strip() != conn.password:
        return "credential"
    try:
        caldav_credentials.validate_values(
            conn.base_url,
            conn.username,
            conn.password,
            resolve_host=bounded_resolver(time.monotonic() + _DNS_SECONDS),
        )
    except OutboundResolveDeadline:
        return "network"
    except ValueError:
        return "address_refused"
    return None


def _display_name(calendar: Any) -> str:
    try:
        return str(calendar.get_display_name() or "").strip()
    except Exception as exc:  # noqa: BLE001 - a calendar without a name is still a calendar
        _log.debug("CalDAV calendar name not read: type=%s", type(exc).__name__)
        return ""


def _origin(url: str) -> tuple:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port


def _error_code(exc: Exception) -> str:
    """The poll health code. The HTTP library's errors are ``OSError``."""
    try:
        from caldav.lib.error import AuthorizationError
        from caldav.lib.error import NotFoundError
    except ImportError:
        return "poll_failed"
    if isinstance(exc, AuthorizationError):
        return "credential"
    # Only this one: a 500 or 405 can be an outage.
    if isinstance(exc, NotFoundError):
        return "not_a_calendar"
    return "network" if isinstance(exc, OSError) else "poll_failed"
