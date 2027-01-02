# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Home Assistant's areas, devices and entity areas, read-only over its WebSocket (LUM-907).

The REST API does not carry areas, so this module opens ``/api/websocket`` with the household's
token, asks for three lists and closes. Nothing here changes anything in Home Assistant.

Two jobs depend on it: ``house_act`` resolves "the kitchen light" inside a room, and the
off-limits check reads the area and device name of a switch ("Relay 3" in the Garage area).
When Home Assistant refuses a list, the level drops (``entities_only``, ``none``) and callers
fall back to whole-house names. An area is never guessed: "no known area" is not a match.

NOTE: ``websockets`` arrives through ``uvicorn[standard]`` (``requirements-core.txt``), not as
a line of its own; ``tests/test_websockets_available.py`` fails if that changes. The socket
goes through the same outbound ceiling as every other request to the house.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import socket
import threading
import time
from collections.abc import Iterable
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import field
from typing import Literal
from urllib.parse import urlsplit
from urllib.parse import urlunsplit

from services.house import connection
from services.house import names
from services.house.connection import HomeAssistantConnection

_log = logging.getLogger(__name__)

CACHE_TTL_SEC = 300.0
FAILURE_TTL_SEC = 60.0
BUDGET_SEC = 5.0
MAX_MESSAGE_BYTES = 4 * 1024 * 1024

Level = Literal["full", "entities_only", "none"]

_lock = threading.Lock()
_cache: dict[str, tuple[float, "Registry | None"]] = {}
_logged_unreadable = False


def _clear() -> None:
    with _lock:
        _cache.clear()


connection.register_cache_clearer(_clear)


@dataclass(frozen=True)
class Registry:
    """What the three lists said. ``level`` is how much of it Home Assistant let us read."""

    level: Level
    areas: dict[str, str] = field(default_factory=dict)  # area_id -> name
    entity_area: dict[str, str] = field(default_factory=dict)  # entity_id -> its own area_id
    entity_device: dict[str, str] = field(default_factory=dict)  # entity_id -> device_id
    device_area: dict[str, str] = field(default_factory=dict)  # device_id -> area_id
    device_names: dict[str, str] = field(default_factory=dict)  # device_id -> name
    entity_platform: dict[str, str] = field(default_factory=dict)  # entity_id -> integration
    area_aliases: dict[str, tuple[str, ...]] = field(default_factory=dict)  # area_id -> aliases
    skip: frozenset[str] = frozenset()  # entity ids that are hidden or configuration
    diagnostic: frozenset[str] = frozenset()  # entity ids of the diagnostic category

    def area_of(self, entity_id: str) -> str | None:
        """The entity's own area, else its device's (``full`` only); ``None`` when not known."""
        own = self.entity_area.get(entity_id)
        if own:
            return own
        if self.level != "full":
            return None
        device = self.entity_device.get(entity_id)
        return self.device_area.get(device) if device else None

    def area_name_of(self, entity_id: str) -> str | None:
        area = self.area_of(entity_id)
        return self.areas.get(area) if area else None

    def device_name_of(self, entity_id: str) -> str | None:
        device = self.entity_device.get(entity_id)
        return self.device_names.get(device) if device else None


def level_of(reg: Registry | None) -> Level:
    return reg.level if reg is not None else "none"


# -- lookups --------------------------------------------------------------------------------


#: Words said in front of a room's name that are not part of it (English and German).
LEADING_WORDS = frozenset(("the", "a", "an", "my", "our", "in", "im")) | frozenset(
    ("der", "die", "das", "dem", "den")
)
_GENERIC_WORDS = frozenset(("room", "area", "zimmer", "raum"))


def spoken_forms(name: str) -> list[list[str]]:
    """The folded words of *name*, then again without each leading filler word.

    One word is dropped at a time, so "the den" still finds a room called "Den".
    """
    words = names.normalise(names.fold(name))
    forms = [words] if words else []
    while len(words) > 1 and words[0] in LEADING_WORDS:
        words = words[1:]
        forms.append(words)
    return forms


def area_words(reg: Registry, area_id: str) -> list[list[str]]:
    """The folded words of the area's name and of each of its aliases."""
    said = (reg.areas.get(area_id, ""), *reg.area_aliases.get(area_id, ()))
    return [w for w in (names.normalise(names.fold(n)) for n in said) if w]


def areas_called(reg: Registry, words: list[str]) -> list[str]:
    """Areas whose name or alias is exactly these words ("livingroom" is "Living Room")."""
    joined = "".join(words)
    return [a for a in reg.areas if any(joined == "".join(w) for w in area_words(reg, a))]


def areas_for_name(reg: Registry | None, name: str) -> list[str]:
    """Every area a spoken name can mean: exact name or alias, else every word of it in the
    area's name ("bedroom" is "Main Bedroom" and "Kids Bedroom")."""
    if reg is None:
        return []
    for words in spoken_forms(name):
        found = areas_called(reg, words)
        if not found and not set(words) <= _GENERIC_WORDS:
            found = [
                a for a, n in reg.areas.items() if set(words) <= set(names.normalise(names.fold(n)))
            ]
        if found:
            return found
    return []


def area_for_name(reg: Registry | None, name: str) -> str | None:
    """The one area a spoken name means.

    Two areas that both fit give ``None`` (the caller asks "which one?" or goes whole-house).
    """
    found = areas_for_name(reg, name)
    return found[0] if len(found) == 1 else None


def in_area(
    reg: Registry | None, area_id: str | None, refs: Iterable[names.EntityRef]
) -> list[names.EntityRef]:
    """The refs known to be in *area_id*. An entity with no known area is never in one."""
    if reg is None or not area_id:
        return []
    return [r for r in refs if reg.area_of(r.entity_id) == area_id]


# -- loading --------------------------------------------------------------------------------


def _ws_url(base_url: str) -> str | None:
    parts = urlsplit(base_url)
    scheme = {"http": "ws", "https": "wss"}.get(parts.scheme)
    if scheme is None or not parts.netloc:
        return None
    return urlunsplit((scheme, parts.netloc, parts.path.rstrip("/") + "/api/websocket", "", ""))


def _digest(conn: HomeAssistantConnection) -> str:
    return hashlib.sha256(f"{conn.base_url}\0{conn.token}".encode()).hexdigest()


def _command(ws, msg_id: int, kind: str, deadline: float, **fields: object) -> object | None:
    """One command; the result on success, ``None`` when Home Assistant refused it."""
    ws.send(json.dumps({"id": msg_id, "type": kind, **fields}))
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        raw = ws.recv(timeout=remaining)
        msg = json.loads(raw)
        if isinstance(msg, dict) and msg.get("id") == msg_id and msg.get("type") == "result":
            return msg.get("result") if msg.get("success") is True else None


def _rows(value: object) -> list[dict]:
    if isinstance(value, dict):  # list_for_display: {"entities": [...], ...}
        value = value.get("entities")
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _s(row: dict, *keys: str) -> str | None:
    for k in keys:
        v = row.get(k)
        if isinstance(v, str) and v:
            return v
    return None


def _build(areas_raw: object, devices_raw: object, entities_raw: object) -> Registry | None:
    if areas_raw is None or entities_raw is None:
        return None  # without both lists no area is known at all
    areas = {a: n for r in _rows(areas_raw) if (a := _s(r, "area_id")) and (n := _s(r, "name"))}
    entity_area: dict[str, str] = {}
    entity_device: dict[str, str] = {}
    platform: dict[str, str] = {}
    skip: set[str] = set()
    diagnostic: set[str] = set()
    aliases = {
        a: tuple(n for n in r["aliases"] if isinstance(n, str))
        for r in _rows(areas_raw)
        if (a := _s(r, "area_id")) and isinstance(r.get("aliases"), list)
    }
    for r in _rows(entities_raw):
        eid = _s(r, "ei", "entity_id")
        if not eid:
            continue
        if area := _s(r, "ai", "area_id"):
            entity_area[eid] = area
        if device := _s(r, "di", "device_id"):
            entity_device[eid] = device
        if pl := _s(r, "pl", "platform"):
            platform[eid] = pl
        # The display list's short keys: ``hb`` hidden, ``ec`` 0 configuration, 1 diagnostic.
        if r.get("hb") is True or r.get("ec") == 0:
            skip.add(eid)
        if r.get("ec") == 1:
            diagnostic.add(eid)
    extra = {
        "area_aliases": aliases,
        "skip": frozenset(skip),
        "diagnostic": frozenset(diagnostic),
    }
    if devices_raw is None:
        return Registry(
            "entities_only", areas, entity_area, entity_device, entity_platform=platform, **extra
        )
    device_area: dict[str, str] = {}
    device_names: dict[str, str] = {}
    for r in _rows(devices_raw):
        did = _s(r, "id")
        if not did:
            continue
        if area := _s(r, "area_id"):
            device_area[did] = area
        if name := _s(r, "name_by_user", "name"):
            device_names[did] = name
    return Registry(
        "full", areas, entity_area, entity_device, device_area, device_names, platform, **extra
    )


@contextmanager
def _signed_in(conn: HomeAssistantConnection, deadline: float) -> Iterator[object | None]:
    """A signed-in WebSocket to Home Assistant, or ``None`` when it refused the token."""
    from websockets.sync.client import connect

    url = _ws_url(conn.base_url)
    if url is None:
        yield None
        return
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "wss" else 80)
    # Open the socket ourselves: websockets refuses to follow a redirect on a socket it was
    # handed (newer versions follow them, and would send the token to wherever they point).
    sock = socket.create_connection(
        (parts.hostname, port), timeout=max(0.5, deadline - time.monotonic())
    )
    options: dict = {
        "sock": sock,
        "open_timeout": max(0.5, deadline - time.monotonic()),
        "close_timeout": 1,
        "max_size": MAX_MESSAGE_BYTES,
    }
    if "proxy" in inspect.signature(connect).parameters:  # websockets ≥ 15 reads proxy env vars
        options["proxy"] = None
    try:
        ws_cm = connect(url, **options)
    except BaseException:
        sock.close()
        raise
    with ws_cm as ws:
        first = json.loads(ws.recv(timeout=max(0.5, deadline - time.monotonic())))
        if not isinstance(first, dict) or first.get("type") != "auth_required":
            yield None
            return
        ws.send(json.dumps({"type": "auth", "access_token": conn.token}))
        reply = json.loads(ws.recv(timeout=max(0.5, deadline - time.monotonic())))
        if not isinstance(reply, dict) or reply.get("type") != "auth_ok":
            yield None
            return
        yield ws


def _fetch(conn: HomeAssistantConnection, deadline: float) -> Registry | None:
    with _signed_in(conn, deadline) as ws:
        if ws is None:
            return None
        areas = _command(ws, 1, "config/area_registry/list", deadline)
        devices = _command(ws, 2, "config/device_registry/list", deadline)
        entities = _command(ws, 3, "config/entity_registry/list_for_display", deadline)
    return _build(areas, devices, entities)


def load(conn: HomeAssistantConnection, *, deadline: float | None = None) -> Registry | None:
    """The registries, cached 5 minutes per address and token; ``None`` when not readable.

    A failure is cached for a minute so a house that refuses the lists does not cost five
    seconds on every voice command.
    """
    global _logged_unreadable
    key = _digest(conn)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
    if hit is not None:
        ttl = CACHE_TTL_SEC if hit[1] is not None else FAILURE_TTL_SEC
        if now - hit[0] < ttl:
            return hit[1]
    budget = now + BUDGET_SEC
    stop = min(budget, deadline) if deadline is not None else budget
    try:
        reg = _fetch(conn, stop)
    except Exception as exc:  # noqa: BLE001 — refused, refused TLS, timeout, bad frame: all "no rooms"
        if not _logged_unreadable:
            _logged_unreadable = True
            _log.info("house: the room lists are not readable (%s)", type(exc).__name__)
        reg = None
    # A failure caused only by the caller's short deadline says nothing about the house.
    if reg is not None or deadline is None or deadline >= budget:
        with _lock:
            _cache[key] = (time.monotonic(), reg)
    return reg


def forget(conn: HomeAssistantConnection) -> None:
    """The next ``load`` asks again: something was just added that the kept lists don't show."""
    with _lock:
        _cache.pop(_digest(conn), None)


# -- the voice assistants (LUM-1216) --------------------------------------------------------


def load_assistants(
    conn: HomeAssistantConnection, *, deadline: float
) -> tuple[list[dict], str | None] | None:
    """The assistants (pipelines) and the preferred one's id; ``None`` = not readable.

    Not cached here: the caller keeps what it picked from them.
    """
    try:
        with _signed_in(conn, deadline) as ws:
            if ws is None:
                return None
            result = _command(ws, 1, "assist_pipeline/pipeline/list", deadline)
    except Exception as exc:  # noqa: BLE001 - unreadable is "use our own model"
        _log.info("house: the voice assistants are not readable (%s)", type(exc).__name__)
        return None
    if not isinstance(result, dict) or not isinstance(result.get("pipelines"), list):
        return None
    return _rows(result["pipelines"]), _s(result, "preferred_pipeline")


# -- the voice and phone entities (LUM-1111) ------------------------------------------------

#: The integrations whose readings say who is speaking and where a phone is.
IDENTITY_PLATFORMS = frozenset(("voxprint", "bermuda"))
IDENTITY_TTL_SEC = 60.0
MAX_IDENTITY_ENTITIES = 1000

_identity_cache: dict[str, tuple[float, "IdentityRegistry"]] = {}


def _clear_identity() -> None:
    with _lock:
        _identity_cache.clear()


connection.register_cache_clearer(_clear_identity)


@dataclass(frozen=True)
class IdentityEntry:
    """One registry row. ``registry_id`` and ``unique_id`` survive a rename, ``entity_id`` not."""

    entity_id: str
    platform: str
    registry_id: str
    unique_id: str
    device_id: str | None
    area_id: str | None


@dataclass(frozen=True)
class IdentityRegistry:
    """The voice, Bluetooth and speaker entities, with what pairs them to each other."""

    entries: tuple[IdentityEntry, ...] = ()
    device_area: dict[str, str] = field(default_factory=dict)
    #: The integration's own device name, never the one a person typed over it.
    device_names: dict[str, str] = field(default_factory=dict)

    def entry(self, entity_id: str | None) -> IdentityEntry | None:
        return next((e for e in self.entries if e.entity_id == entity_id), None)

    def area_of(self, entity_id: str) -> str | None:
        e = self.entry(entity_id)
        if e is None:
            return None
        return e.area_id or (self.device_area.get(e.device_id) if e.device_id else None)


def _is_identity_row(row: dict) -> bool:
    eid = _s(row, "ei", "entity_id") or ""
    return _s(row, "pl", "platform") in IDENTITY_PLATFORMS or eid.startswith("assist_satellite.")


def _build_identity(entries_raw: object, devices_raw: object) -> IdentityRegistry | None:
    if not isinstance(entries_raw, dict) or not isinstance(devices_raw, list):
        return None
    entries = []
    for row in entries_raw.values():
        if not isinstance(row, dict):
            continue
        fields = [_s(row, k) for k in ("entity_id", "platform", "id", "unique_id")]
        if all(fields):
            entries.append(IdentityEntry(*fields, _s(row, "device_id"), _s(row, "area_id")))  # type: ignore[arg-type]
    devices = [(d, r) for r in _rows(devices_raw) if (d := _s(r, "id"))]
    return IdentityRegistry(
        tuple(entries),
        {d: a for d, r in devices if (a := _s(r, "area_id"))},
        {d: n for d, r in devices if (n := _s(r, "name"))},
    )


def load_identity(
    conn: HomeAssistantConnection, *, deadline: float | None = None
) -> IdentityRegistry | None:
    """The registry rows that identification needs, cached for a minute; ``None`` = not readable.

    The display list carries no unique ids, and the full list of a big house can pass the message
    cap, so this asks for the full rows of the few entities that matter.
    """
    key = _digest(conn)
    now = time.monotonic()
    with _lock:
        hit = _identity_cache.get(key)
    if hit is not None and now - hit[0] < IDENTITY_TTL_SEC:
        return hit[1]
    stop = min(now + BUDGET_SEC, deadline) if deadline is not None else now + BUDGET_SEC
    try:
        with _signed_in(conn, stop) as ws:
            if ws is None:
                return None
            shown = _rows(_command(ws, 1, "config/entity_registry/list_for_display", stop))
            ids = [e for r in shown if _is_identity_row(r) and (e := _s(r, "ei", "entity_id"))]
            if len(ids) > MAX_IDENTITY_ENTITIES:
                return None
            rows = (
                _command(ws, 2, "config/entity_registry/get_entries", stop, entity_ids=ids)
                if ids
                else {}
            )
            devices = _command(ws, 3, "config/device_registry/list", stop)
        reg = _build_identity(rows, devices)
    except Exception as exc:  # noqa: BLE001 - unreadable is "nobody is identified"
        _log.info("house: the voice entities are not readable (%s)", type(exc).__name__)
        return None
    if reg is not None:
        with _lock:
            _identity_cache[key] = (time.monotonic(), reg)
    return reg
