# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Home Assistant REST, and nothing else. Every request is a ``GET``.

The control path (LUM-907) lives in its own module with its own deny list; this client
stays read-only so "Lumogis reads, never operates" is something a test can assert.

NOTE: Home Assistant is reached over plain ``http://`` or a normally verified ``https://``
only. Pinning a self-signed Home Assistant certificate (as done for Frigate) is not built;
fold it into the open Home Assistant work if a household needs it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from datetime import date
from datetime import datetime
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import httpx
from services.capped_body import BodyDeadline
from services.capped_body import BodyTooLarge
from services.capped_body import read_capped_body
from services.house import connection
from services.house import names
from services.house._http import ha_http_client
from services.house.connection import HomeAssistantConnection
from services.house.errors import HouseReadError

_log = logging.getLogger(__name__)

MAX_BODY = 8 * 1024 * 1024
MAX_STATES_BODY = 16 * 1024 * 1024
MAX_LOGBOOK_BODY = 16 * 1024 * 1024
INDEX_TTL_SEC = 60.0
CONFIG_TTL_SEC = 600.0
MAX_HISTORY_ENTITIES = 5
MAX_CALENDAR_ROWS = 50
MAX_SERVICES_BODY = 4 * 1024 * 1024
_READ_SEC = 8.0

_cache_lock = threading.Lock()
_index_cache: dict[tuple, tuple[float, dict[str, names.EntityRef]]] = {}
_config_cache: dict[str, tuple[float, dict]] = {}
_unit_cache: dict[tuple, tuple[float, str | None]] = {}
_service_cache: dict[tuple, float] = {}  # only services that were there


def _clear() -> None:
    with _cache_lock:
        _index_cache.clear()
        _config_cache.clear()
        _unit_cache.clear()
        _service_cache.clear()


connection.register_cache_clearer(_clear)


@dataclass(frozen=True)
class EntityDetail:
    """What a command needs of one entity, each value type-checked.

    ``members`` is the ``entity_id`` list attribute of a group (``None`` for any other entity).
    ``levels`` holds the present settings: ``brightness``, ``volume_level`` (both in percent),
    ``percentage``, ``temperature`` and the limits ``min_temp``, ``max_temp``, ``percentage_step``.
    """

    entity_id: str
    state: str
    friendly_name: str
    device_class: str | None
    members: tuple[str, ...] | None
    levels: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class StateRead:
    entity_id: str
    state: str
    last_changed: str | None
    unit: str | None
    name: str | None = None
    current_temperature: float | None = None  # a thermostat's measured temperature
    restored: bool = False  # Home Assistant only remembers it; no integration provides it now


def _measured(attrs: dict) -> float | None:
    value = attrs.get("current_temperature")
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


_LEVELS = ("percentage", "temperature", "min_temp", "max_temp", "percentage_step")
#: attribute -> the value that means 100 percent
_AS_PERCENT = {"brightness": 255, "volume_level": 1}


def _levels(attrs: dict) -> dict[str, float]:
    """The present settings that are plain finite numbers."""
    numbers = {
        k: v
        for k in (*_LEVELS, *_AS_PERCENT)
        if type(v := attrs.get(k)) in (int, float) and -1e9 < v < 1e9 and math.isfinite(v)
    }
    return {
        k: float(round(v * 100 / _AS_PERCENT[k])) if k in _AS_PERCENT else float(v)
        for k, v in numbers.items()
    }


def utc_path_stamp(moment: datetime) -> str:
    """``YYYY-MM-DDTHH:MM:SS+00:00`` for a URL **path**, with the ``+`` percent-encoded.

    httpx encodes query values but not path segments; an unencoded ``+`` reaches Home
    Assistant as a space.
    """
    stamp = moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    return quote(stamp, safe=":-T")


def _query_stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _event_day(row: object, start: datetime) -> date | None:
    """The day a calendar event starts, in ``start``'s zone; ``None`` for another shape."""
    when = row.get("start") if isinstance(row, dict) else None
    if not isinstance(when, dict):
        return None
    try:
        if isinstance(when.get("date"), str):
            return date.fromisoformat(when["date"])
        if isinstance(when.get("dateTime"), str):
            at = datetime.fromisoformat(when["dateTime"])
            return (at if at.tzinfo is None else at.astimezone(start.tzinfo)).date()
    except (ValueError, OverflowError):
        return None
    return None


class HAClient:
    """Reads for one Home Assistant connection. ``transport`` is injectable for tests."""

    #: Tests set this (``httpx.MockTransport``) to reach every client the service builds.
    default_transport: httpx.BaseTransport | None = None

    def __init__(
        self, conn: HomeAssistantConnection, *, transport: httpx.BaseTransport | None = None
    ):
        self._conn = conn
        self._transport = transport if transport is not None else type(self).default_transport

    def __repr__(self) -> str:  # never shows the token
        return "HAClient(<redacted>)"

    # -- plumbing -----------------------------------------------------------------------

    def _client(self, remaining: float | None) -> httpx.Client:
        read = _READ_SEC if remaining is None else max(0.5, min(_READ_SEC, remaining))
        return ha_http_client(self._conn, read_timeout=read, transport=self._transport)

    def _get(self, path: str, params: dict | None = None, **kw):
        """GET *path*; return parsed JSON. Failures raise :class:`HouseReadError` (fixed codes)."""
        return self._get_dated(path, params, **kw)[0]

    def _get_dated(
        self,
        path: str,
        params: dict | None = None,
        *,
        deadline: float | None = None,
        max_bytes: int = MAX_BODY,
        ok_statuses: tuple[int, ...] = (200,),
    ) -> tuple[object, str | None]:
        """:meth:`_get`, plus the reply's ``Date`` header (Home Assistant's own clock)."""
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining < 1.0:
            raise HouseReadError("deadline")
        try:
            with self._client(remaining) as client:
                with client.stream("GET", path, params=params) as resp:
                    status = resp.status_code
                    if status in (401, 403):
                        raise HouseReadError("auth")
                    if status == 404:
                        raise HouseReadError("not_found")
                    if status not in ok_statuses:
                        raise HouseReadError("bad_response")
                    date = resp.headers.get("date")
                    body = read_capped_body(resp, max_bytes=max_bytes, deadline=deadline)
        except HouseReadError:
            raise
        except BodyTooLarge:
            _log.warning("house: a Home Assistant body was over the byte cap")
            raise HouseReadError("too_large") from None
        except BodyDeadline:
            _log.warning("house: a Home Assistant body passed its deadline")
            raise HouseReadError("deadline") from None
        except httpx.HTTPError as exc:
            _log.warning("house: Home Assistant read failed (%s)", type(exc).__name__)
            raise HouseReadError("unreachable") from None
        try:
            return json.loads(body), date
        except ValueError:
            raise HouseReadError("bad_response") from None

    # -- reads --------------------------------------------------------------------------

    def api_ok(self, *, deadline: float | None = None) -> bool:
        self._get("/api/", deadline=deadline)
        return True

    def config(self, *, deadline: float | None = None, fresh: bool = False) -> dict:
        """``{"time_zone", "version", "temperature_unit"}``, cached 10 minutes per address
        (``fresh`` skips the cache, so Test never reports "connected" from an answer read before
        the token was revoked)."""
        now = time.monotonic()
        with _cache_lock:
            hit = None if fresh else _config_cache.get(self._conn.base_url)
            if hit and now - hit[0] < CONFIG_TTL_SEC:
                return hit[1]
        data = self._get("/api/config", deadline=deadline)
        if not isinstance(data, dict):
            raise HouseReadError("bad_response")
        units = data.get("unit_system")
        unit = units.get("temperature") if isinstance(units, dict) else None
        out = {
            "time_zone": data.get("time_zone"),
            "version": data.get("version"),
            "temperature_unit": unit if unit in ("°C", "°F") else None,
        }
        with _cache_lock:
            _config_cache[self._conn.base_url] = (now, out)
        return out

    def temperature_unit(self, *, deadline: float | None = None) -> str | None:
        """Home Assistant's own temperature unit (``°C`` / ``°F``), cached with the name index.

        Anything else, or an unreadable answer, is ``None``; the off-limits check then refuses
        ``set_temperature`` rather than guess a range.
        """
        now = time.monotonic()
        key = (self._conn.base_url, "temperature_unit")
        with _cache_lock:
            hit = _unit_cache.get(key)
            if hit and now - hit[0] < INDEX_TTL_SEC:
                return hit[1]
        data = self._get("/api/config", deadline=deadline)
        unit_system = data.get("unit_system") if isinstance(data, dict) else None
        unit = unit_system.get("temperature") if isinstance(unit_system, dict) else None
        unit = unit if unit in ("°C", "°F") else None
        with _cache_lock:
            _unit_cache[key] = (now, unit)
        return unit

    def has_service(self, domain: str, service: str, *, deadline: float | None = None) -> bool:
        """``GET /api/services``: is this service there? Kept 60 s when it is, never when it is
        not, so a component just updated is seen at once."""
        key = (*self._index_key(()), domain, service)
        now = time.monotonic()
        with _cache_lock:
            hit = _service_cache.get(key)
        if hit is not None and now - hit < INDEX_TTL_SEC:
            return True
        data = self._get("/api/services", deadline=deadline, max_bytes=MAX_SERVICES_BODY)
        if not isinstance(data, list):
            raise HouseReadError("bad_response")
        found = any(
            isinstance(d, dict)
            and d.get("domain") == domain
            and isinstance(d.get("services"), dict)
            and service in d["services"]
            for d in data
        )
        if found:
            with _cache_lock:
                _service_cache[key] = now
        return found

    def entity_detail(self, entity_id: str, *, deadline: float | None = None) -> EntityDetail:
        """``GET /api/states/<id>``, fresh: name, device class and a group's member list.

        A 404 raises ``HouseReadError("not_found")``; a body of the wrong shape raises
        ``bad_response``. Nothing is cached, because the off-limits check must see what the
        entity is *now*.
        """
        data = self._get(f"/api/states/{quote(entity_id, safe='._')}", deadline=deadline)
        if not isinstance(data, dict) or not isinstance(data.get("state"), str):
            raise HouseReadError("bad_response")
        attrs = data.get("attributes") if isinstance(data.get("attributes"), dict) else {}
        friendly = attrs.get("friendly_name")
        dc = attrs.get("device_class")
        raw_members = attrs.get("entity_id")
        members: tuple[str, ...] | None = None
        if isinstance(raw_members, list):
            if not all(isinstance(m, str) for m in raw_members):
                raise HouseReadError("bad_response")  # a group we cannot read is not a plain entity
            members = tuple(raw_members)
        elif raw_members is not None and not isinstance(raw_members, str):
            raise HouseReadError("bad_response")
        return EntityDetail(
            entity_id,
            data["state"],
            friendly if isinstance(friendly, str) and friendly.strip() else "",
            dc if isinstance(dc, str) else None,
            members,
            _levels(attrs),
        )

    def _index_key(self, excluded: tuple[str, ...]) -> tuple:
        digest = hashlib.sha256(self._conn.token.encode()).hexdigest()
        return (self._conn.base_url, digest, tuple(sorted(c.lower() for c in excluded)))

    def cached_index(self, excluded: tuple[str, ...] = ()) -> dict[str, names.EntityRef] | None:
        with _cache_lock:
            hit = _index_cache.get(self._index_key(excluded))
        if hit and time.monotonic() - hit[0] < INDEX_TTL_SEC:
            return hit[1]
        return None

    def states_snapshot(
        self, excluded: tuple[str, ...] = (), *, deadline: float | None = None
    ) -> tuple[dict[str, names.EntityRef], dict[str, StateRead]]:
        """One fresh ``GET /api/states``: the four-field index (also refreshed) and each state."""
        data = self._get("/api/states", deadline=deadline, max_bytes=MAX_STATES_BODY)
        if not isinstance(data, list):
            raise HouseReadError("bad_response")
        index = names.build_index(data, excluded)
        states: dict[str, StateRead] = {}
        for s in data:
            if isinstance(s, dict) and s.get("entity_id") in index:
                attrs = s.get("attributes") if isinstance(s.get("attributes"), dict) else {}
                unit = attrs.get("unit_of_measurement")
                states[s["entity_id"]] = StateRead(
                    s["entity_id"],
                    str(s.get("state", "")),
                    s.get("last_changed") if isinstance(s.get("last_changed"), str) else None,
                    unit if isinstance(unit, str) else None,
                    current_temperature=_measured(attrs),
                    restored=attrs.get("restored") is True,
                )
        with _cache_lock:
            _index_cache[self._index_key(excluded)] = (time.monotonic(), index)
        return index, states

    def raw_states(
        self, entity_ids: frozenset[str], *, deadline: float | None = None
    ) -> tuple[dict[str, dict], datetime | None]:
        """The named entities as Home Assistant sends them, and its clock at that moment (LUM-1111).

        One fresh ``GET /api/states``, so every value is from the same moment. Nothing is cached.
        An entity that is missing is simply not in the result; so is one of the wrong shape.
        """
        data, date = self._get_dated("/api/states", deadline=deadline, max_bytes=MAX_STATES_BODY)
        if not isinstance(data, list):
            raise HouseReadError("bad_response")
        found = {
            s["entity_id"]: s
            for s in data
            if isinstance(s, dict)
            and s.get("entity_id") in entity_ids
            and isinstance(s.get("state"), str)
            and isinstance(s.get("attributes"), dict)
        }
        try:
            clock = parsedate_to_datetime(date) if date else None
        except ValueError:
            clock = None
        return found, clock if clock is not None and clock.tzinfo is not None else None

    def todo_states(self, *, deadline: float | None = None) -> list[dict]:
        """Every ``todo.*`` entity of one fresh ``GET /api/states`` (LUM-1198). Not cached."""
        data = self._get("/api/states", deadline=deadline, max_bytes=MAX_STATES_BODY)
        if not isinstance(data, list):
            raise HouseReadError("bad_response")
        return [
            s
            for s in data
            if isinstance(s, dict)
            and isinstance(s.get("entity_id"), str)
            and s["entity_id"].startswith("todo.")
        ]

    def states_index(
        self, excluded: tuple[str, ...] = (), *, deadline: float | None = None
    ) -> dict[str, names.EntityRef]:
        """The entity index, refreshed at most once a minute."""
        hit = self.cached_index(excluded)
        if hit is not None:
            return hit
        return self.states_snapshot(excluded, deadline=deadline)[0]

    def drop_index(self) -> None:
        with _cache_lock:
            _index_cache.clear()

    def state(self, entity_id: str, *, deadline: float | None = None) -> StateRead:
        """``GET /api/states/<entity_id>``; a 404 raises ``HouseReadError("not_found")``."""
        data = self._get(f"/api/states/{quote(entity_id, safe='._')}", deadline=deadline)
        if not isinstance(data, dict) or not isinstance(data.get("state"), str):
            raise HouseReadError("bad_response")
        attrs = data.get("attributes") if isinstance(data.get("attributes"), dict) else {}
        unit = attrs.get("unit_of_measurement")
        changed = data.get("last_changed")
        friendly = attrs.get("friendly_name")
        return StateRead(
            entity_id,
            data["state"],
            changed if isinstance(changed, str) else None,
            unit if isinstance(unit, str) else None,
            friendly if isinstance(friendly, str) and friendly.strip() else None,
            _measured(attrs),
        )

    def logbook(
        self,
        start: datetime,
        end: datetime,
        entity_ids: list[str] | None = None,
        *,
        deadline: float | None = None,
    ) -> list[dict]:
        """Every logbook row of the period: many thousand in a night of a house with many devices.

        Never cut here: only the whole period shows what a thing's last state was. The size of
        the body is the limit.
        """
        params: dict[str, str] = {"end_time": _query_stamp(end)}
        if entity_ids:
            params["entity"] = ",".join(entity_ids)
        data = self._get(
            f"/api/logbook/{utc_path_stamp(start)}",
            params,
            deadline=deadline,
            max_bytes=MAX_LOGBOOK_BODY,
        )
        if not isinstance(data, list):
            raise HouseReadError("bad_response")
        return data

    def history(
        self,
        start: datetime,
        end: datetime,
        entity_ids: list[str],
        *,
        deadline: float | None = None,
    ) -> list[list[dict]]:
        """Per-entity state lists (``minimal_response``); each list belongs to its own first row."""
        params = {
            "end_time": _query_stamp(end),
            "filter_entity_id": ",".join(entity_ids[:MAX_HISTORY_ENTITIES]),
            "minimal_response": "",
            "no_attributes": "",
            "significant_changes_only": "",
        }
        data = self._get(f"/api/history/period/{utc_path_stamp(start)}", params, deadline=deadline)
        if not isinstance(data, list):
            raise HouseReadError("bad_response")
        return [s for s in data if isinstance(s, list)]

    def calendar_events(
        self, entity_id: str, start: datetime, end: datetime, *, deadline: float | None = None
    ) -> list[tuple[str, date]]:
        """``(summary, start day)`` of the events that start on a day in ``[start, end)``.

        ``start`` and ``end`` are local midnights. Rows of another shape or of another day
        are skipped, then at most :data:`MAX_CALENDAR_ROWS` are kept.
        """
        data = self._get(
            f"/api/calendars/{quote(entity_id, safe='._')}",
            {"start": _query_stamp(start), "end": _query_stamp(end)},
            deadline=deadline,
        )
        if not isinstance(data, list):
            raise HouseReadError("bad_response")
        out = []
        for row in data:
            day = _event_day(row, start)
            if day is None or not start.date() <= day < end.date():
                continue
            summary = row.get("summary")
            out.append((summary if isinstance(summary, str) else "", day))
        return out[:MAX_CALENDAR_ROWS]

    def _status(self, path: str) -> int | None:
        """Status of a ``GET`` (headers only, no body read); ``None`` on a network error."""
        try:
            with self._client(None) as client:
                with client.stream("GET", path) as resp:
                    return resp.status_code
        except httpx.HTTPError:
            return None

    def is_admin_token(self) -> bool:
        """Positive evidence only: the config probe says 404/400, and ``error_log`` agrees.

        An administrator's token gets 404/400 on a missing automation id; a user's gets 401.
        When the ``config`` integration is not loaded both get 404, so a 404 is confirmed by
        ``/api/error_log`` (200 for an administrator, 401 for a user) before it counts.
        """
        status = self._status("/api/config/automation/config/lumogis-admin-probe")
        if status == 400:
            return True
        if status == 404:
            return self._status("/api/error_log") == 200
        return False
