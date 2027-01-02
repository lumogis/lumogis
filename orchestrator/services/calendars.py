# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A member's calendars: one ``sources`` row each, with its own credential.

``extraction_method`` says how a row is read: ``calendar_link`` or ``calendar_login`` with
the credential of connector ``calendar`` for that row, anything else (``caldav``, rows added
by SQL) with the member's old single CalDAV login.

The private link and the password are only ever in the sealed credential. ``sources.url``
holds the host and a hash, so that the same calendar is recognised and nothing reads back.
"""

import hashlib
import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from adapters.calendar_adapter import CalendarAdapter
from adapters.calendar_link import CalendarLinkAdapter
from adapters.calendar_link import normalise
from connectors.registry import CALENDAR
from models.calendar import CalendarSnapshot
from models.calendar import Recheck
from models.calendars import CalendarAccess
from models.calendars import CalendarCheckResponse
from models.calendars import CalendarCreated
from models.calendars import CalendarEventPreview
from models.calendars import CalendarLink
from models.calendars import CalendarLogin
from models.signals import SourceConfig
from pydantic import TypeAdapter
from services.caldav_credentials import CaldavConnection
from services.ical_events import to_signal
from services.ical_events import when_words
from services.online_activity import member_timezone
from services.outbound_signal_fetch import leads_to_the_internet

import config
from services import connector_credentials as ccs

_log = logging.getLogger(__name__)

_ADDED_HERE = ("calendar_link", "calendar_login")
_PREVIEW_DAYS = timedelta(days=14)
_POLL_SECONDS = 3600
_DNS_SECONDS = 5.0
_ACCESS = TypeAdapter(CalendarAccess)


class CalendarRefused(Exception):
    """The calendar could not be read; ``code`` is a ``CalendarProblem``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class SourceCapReached(Exception):
    pass


class CouldNotSave(Exception):
    pass


class NoSuchCalendar(Exception):
    """The calendar to change is not one of this member's."""


class AlreadyAdded(Exception):
    """The new link or login is that of another of the member's calendars."""


class _NoLogin:
    """The reader of a calendar whose credential is missing or cannot be opened."""

    def __init__(self, source: SourceConfig) -> None:
        self._source = source

    def read(self, start=None, end=None, *, zone=None) -> CalendarSnapshot:
        start = start or datetime.now(timezone.utc)
        return CalendarSnapshot(
            start=start,
            end=end or start,
            zone=zone or member_timezone(self._source.user_id)[0],
            error_code="credential",
        )

    def recheck(self, object_url, uid, occurrence, start, end) -> Recheck:
        return Recheck("unknown")

    def to_signal(self, occ, zone):
        return to_signal(self._source, occ, zone)


def reader_for(source: SourceConfig):
    """The reader of one calendar source. It never raises for a missing credential."""
    if source.extraction_method not in _ADDED_HERE:
        return CalendarAdapter(source)
    try:
        # The member's own row for this calendar only, never a household or system login.
        payload = ccs.get_payload(source.user_id, CALENDAR, instance=source.id)
        access = None if payload is None else _ACCESS.validate_python(payload)
    except Exception as exc:  # noqa: BLE001 - the type only: the text can hold the payload
        _log.warning("calendar source %s: no login, type=%s", source.id, type(exc).__name__)
        access = None
    return _NoLogin(source) if access is None else _reader(source, access)


def _reader(source: SourceConfig, access: CalendarLink | CalendarLogin):
    if isinstance(access, CalendarLink):
        return CalendarLinkAdapter(source, access.link)
    return CalendarAdapter(
        source, CaldavConnection(access.base_url, access.username, access.password)
    )


def active_sources(user_id: str) -> list[SourceConfig]:
    """The member's calendars that are switched on, oldest first."""
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: a member's own sources; the table has no shared rows.
        "SELECT id, name, url, category, poll_interval, extraction_method, at_home FROM sources "
        "WHERE user_id = %s AND source_type = 'caldav' AND active ORDER BY created_at, id",
        (user_id,),
    )
    return [
        _source(
            user_id,
            str(row["id"]),
            row["name"],
            row["url"],
            row["extraction_method"],
            category=row["category"],
            poll_interval=row["poll_interval"],
            at_home=row.get("at_home"),
        )
        for row in rows
    ]


def _source(
    user_id: str,
    source_id: str,
    name: str,
    url: str,
    method: str,
    *,
    category: str = "calendar",
    poll_interval: int = _POLL_SECONDS,
    at_home: bool | None = None,
) -> SourceConfig:
    return SourceConfig(
        id=source_id,
        name=name,
        source_type="caldav",
        url=url,
        category=category,
        active=True,
        poll_interval=poll_interval,
        extraction_method=method,
        css_selector_override=None,
        last_polled_at=None,
        last_signal_at=None,
        user_id=user_id,
        at_home=at_home,
    )


def check(
    user_id: str, access: CalendarLink | CalendarLogin, zone: ZoneInfo | None = None
) -> CalendarCheckResponse:
    """Read the calendar once, store nothing: its names and next appointments."""
    return _check(user_id, access, zone)[0]


def _check(
    user_id: str, access: CalendarLink | CalendarLogin, zone: ZoneInfo | None = None
) -> tuple[CalendarCheckResponse, bool | None]:
    """:func:`check`, and the note this read gives on a link (None for a login)."""
    zone = zone or member_timezone(user_id)[0]
    source = _source(user_id, "check", "", "", f"calendar_{access.kind}")
    start = datetime.now(timezone.utc)
    reader = _reader(source, access)
    snapshot = reader.read(start, start + _PREVIEW_DAYS, zone=zone)
    at_home = getattr(reader, "at_home", None)
    if snapshot.error_code not in (None, "events_unreadable"):
        # A redirect from the internet to home, which this answer has no word for.
        error = "address_refused" if snapshot.error_code == "leads_home" else snapshot.error_code
        refused = CalendarCheckResponse(ok=False, error=error, names=[], events=[], unreadable=0)
        return refused, at_home
    answer = CalendarCheckResponse(
        ok=True,
        error=None,
        names=[name[:100] for name in snapshot.names[:20]],
        events=[
            CalendarEventPreview(title=occ.title, when=when_words(occ, zone))
            for occ in snapshot.occurrences[:5]
        ],
        unreadable=snapshot.unreadable,
        unencrypted=_unencrypted(access, at_home),
    )
    return answer, at_home


def _unencrypted(access: CalendarLink | CalendarLogin, at_home: bool | None) -> bool:
    """Whether others on the way can read this calendar. At home, plain http is common."""
    address = normalise(access.link if isinstance(access, CalendarLink) else access.base_url)
    if address is None or not address.startswith("http://"):
        return False
    if at_home is not None:
        return not at_home
    return leads_to_the_internet(address, deadline=time.monotonic() + _DNS_SECONDS)


def source_url(access: CalendarLink | CalendarLogin) -> str:
    """What ``sources.url`` holds for a calendar: the host and a hash."""
    if isinstance(access, CalendarLink):
        address = hashed = normalise(access.link) or ""
    else:
        address = access.base_url
        hashed = f"{access.base_url}\n{access.username}"
    host = urlsplit(address).hostname or ""
    if ":" in host:
        host = f"[{host}]"
    return f"https://{host}/#{hashlib.sha256(hashed.encode()).hexdigest()[:16]}"


def add(
    user_id: str,
    access: CalendarLink | CalendarLogin,
    name: str,
    *,
    at_cap: Callable[[], bool],
    replaces: uuid.UUID | None = None,
) -> CalendarCreated:
    """Check the calendar, then save it. One the member has already gets the new login.

    ``replaces``: that calendar of the member gets the new link or login and keeps its name.

    Raises :class:`CalendarRefused`, :class:`SourceCapReached`, :class:`CouldNotSave`,
    :class:`NoSuchCalendar` or :class:`AlreadyAdded`.
    """
    if replaces is not None:
        return _replace(user_id, access, str(replaces))
    result, at_home = _check(user_id, access)
    if not result.ok:
        raise CalendarRefused(result.error)
    url = source_url(access)
    method = f"calendar_{access.kind}"
    existing = _id_of(user_id, url)
    if existing is None:
        if at_cap():
            raise SourceCapReached
        source_id = str(uuid.uuid4())
        # Off until its login is stored, so that no poll finds a calendar without one.
        inserted = config.get_metadata_store().fetch_one(
            "INSERT INTO sources (id, user_id, name, source_type, url, category, active, "
            "poll_interval, extraction_method) "
            "VALUES (%s, %s, %s, 'caldav', %s, 'calendar', FALSE, %s, %s) "
            "ON CONFLICT (user_id, url) DO NOTHING RETURNING id::text AS id",
            (source_id, user_id, name, url, _POLL_SECONDS, method),
        )
        if inserted is None:  # added in another tab between the look and the insert
            existing = _id_of(user_id, url)
    source_id = existing or source_id
    try:
        ccs.put_payload(user_id, CALENDAR, access.model_dump(), actor="self", instance=source_id)
        config.get_metadata_store().execute(
            "UPDATE sources SET name = %s, extraction_method = %s, at_home = %s, "
            "active = TRUE, last_poll_error_code = NULL, last_poll_error_at = NULL "
            "WHERE id::text = %s AND user_id = %s",
            (name, method, at_home, source_id, user_id),
        )
    except Exception as exc:  # noqa: BLE001 - the type only: the text can hold the payload
        _log.error("calendar source %s: not saved, type=%s", source_id, type(exc).__name__)
        if existing is None:
            _discard(user_id, source_id)
        raise CouldNotSave from None

    _read_now(user_id, source_id)
    return CalendarCreated(source_id=source_id, name=name, replaced=existing is not None)


def _replace(user_id: str, access: CalendarLink | CalendarLogin, source_id: str) -> CalendarCreated:
    """Give one calendar a new link or login. When anything fails it stays as it was."""
    row = config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: a member's own sources; the table has no shared rows.
        "SELECT name FROM sources WHERE id::text = %s AND user_id = %s AND source_type = 'caldav'",
        (source_id, user_id),
    )
    if row is None:
        raise NoSuchCalendar
    result, at_home = _check(user_id, access)
    if not result.ok:
        raise CalendarRefused(result.error)
    url = source_url(access)
    if _id_of(user_id, url) not in (None, source_id):
        raise AlreadyAdded
    try:
        ms = config.get_metadata_store()
        # The login, url and note change together or not at all. A failed audit row of
        # put_payload aborts the transaction, so the UPDATE then fails too.
        with ms.transaction():
            ccs.put_payload(
                user_id, CALENDAR, access.model_dump(), actor="self", instance=source_id
            )
            updated = ms.fetch_one(
                "UPDATE sources SET url = %s, extraction_method = %s, at_home = %s, "
                "active = TRUE, last_poll_error_code = NULL, last_poll_error_at = NULL "
                "WHERE id::text = %s AND user_id = %s RETURNING id",
                (url, f"calendar_{access.kind}", at_home, source_id, user_id),
            )
            if updated is None:  # removed during the check: take the login back too
                raise NoSuchCalendar
    except NoSuchCalendar:
        raise
    except Exception as exc:  # noqa: BLE001 - the type only: the text can hold the payload
        _log.error("calendar source %s: not changed, type=%s", source_id, type(exc).__name__)
        raise CouldNotSave from None
    _read_now(user_id, source_id)
    return CalendarCreated(source_id=source_id, name=row["name"], replaced=True)


def _read_now(user_id: str, source_id: str) -> None:
    from signals.feed_monitor import reconcile_source_schedule

    try:
        reconcile_source_schedule(source_id, user_id, run_now=True)
    except Exception as exc:  # noqa: BLE001 - saved; the scheduler takes it up at the next start
        _log.warning("calendar source %s: not scheduled, type=%s", source_id, type(exc).__name__)


def _id_of(user_id: str, url: str) -> str | None:
    row = config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: a member's own sources; the table has no shared rows.
        "SELECT id::text AS id FROM sources "
        "WHERE user_id = %s AND url = %s AND source_type = 'caldav'",
        (user_id, url),
    )
    return row["id"] if row else None


def _discard(user_id: str, source_id: str) -> None:
    """Take back a calendar that could not be saved completely."""
    try:
        config.get_metadata_store().execute(
            "DELETE FROM sources WHERE id::text = %s AND user_id = %s", (source_id, user_id)
        )
        forget_login(user_id, source_id)
    except Exception as exc:  # noqa: BLE001
        _log.error("calendar source %s: not removed, type=%s", source_id, type(exc).__name__)


def forget_login(user_id: str, source_id: str) -> None:
    ccs.delete_payload(user_id, CALENDAR, actor="self", instance=source_id)
