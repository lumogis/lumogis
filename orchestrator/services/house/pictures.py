# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Camera pictures in chat: references on an answer's step, read from Frigate when shown.

A step keeps only the event id, the line the model read, the event's start time and whether
it was a person. The picture, or the link to Frigate's own page for the event, is read each
time the answer is opened and first comes on screen, so neither is stored and excluding a
camera later also hides its old pictures.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlparse

from services.house import connection
from services.house.compaction import TimelineResult
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.house.frigate_client import FrigateClient

_log = logging.getLogger(__name__)

MAX_PICTURES = 4
MAX_PICTURE_BYTES = 5 * 1024 * 1024
PICTURE_DEADLINE_SEC = 10.0
#: Always ``fullmatch``: no ``/``, ``%`` or leading dot can reach the upstream path.
EVENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

BUSY_WAIT_SEC = 2.0
# Apart from the house reads' two slots, so opening a chat never makes a question "busy".
_slots = threading.BoundedSemaphore(MAX_PICTURES)


class PictureGone(Exception):
    """Unknown event, odd id or excluded camera: one answer, so none says which."""


# --- which events an answer gets ----------------------------------------------------------


def references(result: TimelineResult) -> list[dict]:
    """``{event_id, caption, person, at}`` of the camera lines the model read: people if any,
    else the rest; the newest :data:`MAX_PICTURES`, oldest first."""
    cams = [
        it
        for it in result.items
        if it.source == "camera" and it.frigate_id and EVENT_ID.fullmatch(it.frigate_id)
    ]
    people = [it for it in cams if it.rank == 0]
    newest = sorted(
        # By instant: aware times in one zone compare by wall clock, which repeats an hour.
        people or cams,
        key=lambda it: it.at_local.timestamp(),
    )[-MAX_PICTURES:]
    return [
        {
            "event_id": it.frigate_id,
            "caption": it.text,
            "person": it.rank == 0,
            "at": it.at_local.timestamp(),
        }
        for it in newest
    ]


# The tool returns only a string; this carries the references of the one call beside it.
_box: ContextVar[list[dict] | None] = ContextVar("house_pictures", default=None)


@contextmanager
def collecting() -> Iterator[list[dict]]:
    """A fresh list for one tool call. No ``yield`` of a streamed turn inside."""
    box: list[dict] = []
    token = _box.set(box)
    try:
        yield box
    finally:
        _box.reset(token)


def offer(result: TimelineResult) -> bool:
    """Hand the references to the call in progress; True when there were any to hand over."""
    box = _box.get()
    if box is None:
        return False
    try:
        found = references(result)
    except Exception as exc:  # noqa: BLE001 — a picture never costs the answer
        _log.debug("house pictures: none offered (%s)", type(exc).__name__)
        return False
    box.extend(found)
    return bool(found)


def accepted(box: list[dict], tool_result: str) -> list[dict]:
    """The references of a result the model really got: the guards replace a withheld one."""
    if not box:  # any other tool's result is never parsed
        return []
    try:
        body = json.loads(tool_result)
    except (ValueError, TypeError, RecursionError):
        return []
    if not isinstance(body, dict) or not isinstance(body.get("lines"), list):
        return []
    return box[:MAX_PICTURES]


# --- reading one event when it is shown ---------------------------------------------------


@contextmanager
def _slot() -> Iterator[None]:
    if not _slots.acquire(timeout=BUSY_WAIT_SEC):
        raise HouseBusy()
    try:
        yield
    finally:
        _slots.release()


@contextmanager
def _gone_on_404() -> Iterator[None]:
    try:
        yield
    except HouseReadError as exc:
        if exc.code == "not_found":
            raise PictureGone() from None
        raise


def _open(event_id: str, deadline: float) -> tuple[FrigateClient, connection.FrigateConnection]:
    """Every check a read of *event_id* needs, on the event Frigate returns now."""
    if not EVENT_ID.fullmatch(event_id):
        raise PictureGone()
    if not connection.house_available():
        raise HouseNotConnected("off")
    excluded = connection.load_excluded_cameras()
    conn = connection.load_frigate()
    if conn is None:
        raise HouseNotConnected("off")
    client = FrigateClient(conn)
    with _gone_on_404():
        camera = client.event(event_id, deadline=deadline).get("camera")
    if not isinstance(camera, str) or camera.lower() in {c.lower() for c in excluded}:
        raise PictureGone()
    return client, conn


def _media_type(body: bytes) -> str:
    """By the first bytes: a snapshot is a JPEG, Frigate 0.16 and 0.17 keep thumbnails as WebP."""
    if body.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    raise HouseReadError("bad_response")


def picture(event_id: str) -> tuple[bytes, str]:
    """The event's picture and its media type, JPEG or WebP."""
    with _slot():
        deadline = time.monotonic() + PICTURE_DEADLINE_SEC
        client, _conn = _open(event_id, deadline)
        with _gone_on_404():
            body = client.event_image(event_id, deadline=deadline, max_bytes=MAX_PICTURE_BYTES)
    return body, _media_type(body)


def _reachable_by_others(host: str) -> bool:
    """Can a phone open this host, as far as its spelling tells?"""
    host = host.rstrip(".")
    if host in ("localhost", "host.docker.internal"):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." in host  # a bare name such as ``frigate`` only the server knows
    return not (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


def link(event_id: str) -> str | None:
    """Frigate's page for the event, or None when only the server can open its address."""
    with _slot():
        _client, conn = _open(event_id, time.monotonic() + PICTURE_DEADLINE_SEC)
    if not _reachable_by_others(urlparse(conn.base_url).hostname or ""):
        return None
    return f"{conn.base_url}/explore?event_id={event_id}"
