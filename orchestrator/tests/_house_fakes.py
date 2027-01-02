# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Fake Home Assistant and Frigate for the house unit tests (``httpx.MockTransport``).

The fakes answer the way the real services do on the paths the house code reads
(``GET /api/states`` returns every entity with every attribute, history lists carry
the entity id only on their first row, Frigate returns newest first), so a test that
passes here is not passing on an invented shape.
"""

from __future__ import annotations

import json
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from email.utils import format_datetime

import httpx
from services.house import connection

HA_URL = "http://10.0.0.5:8123"
FR_URL = "http://10.0.0.6:5000"
TOKEN = "t" * 40

#: What the fake Frigate serves as an image: only the first three bytes matter to Core.
JPEG = b"\xff\xd8\xff\xe0"
#: What Frigate 0.16 and 0.17 may answer at ``thumbnail.jpg``: the stored WebP, as it is.
WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8 "


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def state(eid, state_, name=None, dc=None, changed=None, **attrs):
    a = {"friendly_name": name or eid.split(".", 1)[1].replace("_", " ").title(), **attrs}
    if dc:
        a["device_class"] = dc
    return {
        "entity_id": eid,
        "state": state_,
        "attributes": a,
        "last_changed": iso(changed or datetime(2026, 12, 22, 17, 9, tzinfo=timezone.utc)),
    }


HOUSE_STATES = [
    state("lock.front_door", "locked", "Front door"),
    state("switch.garage_door_opener", "off", "Garage door opener"),
    state("binary_sensor.back_door", "on", "Back door", dc="door"),
    state("light.porch", "off", "Porch"),
    state("sensor.indoor_temperature", "21.5", "Indoor temperature", unit_of_measurement="°C"),
    state("person.mum", "Clinic", "Mum", latitude=12.3, longitude=45.6),
]


class FakeHA:
    """Records every request; answers from the tables it was built with."""

    def __init__(
        self,
        states=None,
        logbook=None,
        history=None,
        tz="Asia/Kolkata",
        fail=None,
        temperature_unit="°C",
        calendars=None,
        post_fail=None,
    ):
        self.states = list(HOUSE_STATES if states is None else states)
        self.logbook = list(logbook or [])
        self.history = history or []
        self.tz = tz
        self.fail = fail or {}  # path prefix -> status code or Exception
        self.temperature_unit = temperature_unit
        #: entity id -> status code or Exception for any service call that names it: Home
        #: Assistant fails the whole call, not only that device.
        self.post_fail = dict(post_fail or {})
        #: entity id -> rows of ``GET /api/calendars/<id>``, as Home Assistant sends them.
        self.calendars = dict(calendars or {})
        #: Home Assistant's clock: the ``Date`` header it puts on every reply (LUM-1111).
        self.clock: datetime | None = None
        self.requests: list[httpx.Request] = []
        #: engine id -> what ``POST /api/stt/<id>`` answers; an unknown engine is 404.
        self.stt: dict[str, dict] = {}
        #: ``(domain, service, json body)`` of every ``POST /api/services/...`` answered 2xx.
        self.calls: list[tuple[str, str, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        for prefix, what in self.fail.items():
            if path.startswith(prefix):
                if isinstance(what, Exception):
                    raise what
                return httpx.Response(what, text="")
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401)
        if path == "/api/":
            return httpx.Response(200, json={"message": "API running."})
        if request.method == "POST" and path.startswith("/api/stt/"):
            # Home Assistant refuses a header without all six fields with 400.
            fields = dict(
                part.strip().split("=", 1)
                for part in request.headers.get("x-speech-content", "").split(";")
                if "=" in part
            )
            answer = self.stt.get(path.removeprefix("/api/stt/"))
            if answer is None:
                return httpx.Response(404)
            need = {"format", "codec", "sample_rate", "bit_rate", "channel", "language"}
            if set(fields) != need:
                return httpx.Response(400, text="")
            return httpx.Response(200, json=answer)
        if request.method == "POST" and path.startswith("/api/services/"):
            domain, _, service_name = path.removeprefix("/api/services/").partition("/")
            body = json.loads(request.content or b"{}")
            for eid in body.get("entity_id", []):
                what = self.post_fail.get(eid)
                if isinstance(what, Exception):
                    raise what
                if what:
                    return httpx.Response(what, text="")
            self.calls.append((domain, service_name, body))
            return httpx.Response(
                200, json=[s for s in self.states if s["entity_id"] in body.get("entity_id", [])]
            )
        if path == "/api/config":
            return httpx.Response(
                200,
                json={
                    "time_zone": self.tz,
                    "version": "2026.12.3",
                    "unit_system": {"temperature": self.temperature_unit},
                },
            )
        if path == "/api/states":
            headers = {"date": format_datetime(self.clock, usegmt=True)} if self.clock else {}
            return httpx.Response(200, json=self.states, headers=headers)
        if path.startswith("/api/states/"):
            eid = path.removeprefix("/api/states/")
            for s in self.states:
                if s["entity_id"] == eid:
                    return httpx.Response(200, json=s)
            return httpx.Response(404, json={"message": "Entity not found."})
        if path.startswith("/api/calendars/"):
            # Home Assistant answers 400 without both times or for what is no calendar.
            rows = self.calendars.get(path.removeprefix("/api/calendars/"))
            if rows is None or not {"start", "end"} <= set(request.url.params):
                return httpx.Response(400, text="")
            return httpx.Response(200, json=rows)
        if path.startswith("/api/logbook/"):
            return httpx.Response(200, json=self.logbook)
        if path.startswith("/api/history/period/"):
            return httpx.Response(200, json=self.history)
        return httpx.Response(404)

    @property
    def gets(self):
        return [r for r in self.requests if r.method == "GET" and r.url.path.startswith("/api/")]

    @property
    def posts(self):
        return [r for r in self.requests if r.method == "POST"]


class FakeFrigate:
    def __init__(self, events=None, cameras=("driveway", "front_door"), auth=False):
        self.events = list(events or [])
        #: event id -> bytes; absent ids get ``JPEG + b"snapshot-<id>"`` / ``b"thumb-<id>"``.
        self.snapshots: dict[str, bytes] = {}
        self.thumbnails: dict[str, bytes] = {}
        self.cameras = list(cameras)
        self.auth = auth
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/api/login":
            return httpx.Response(200, headers={"set-cookie": "frigate_token=a.b.c; Path=/"})
        if self.auth and "frigate_token=" not in request.headers.get("cookie", ""):
            return httpx.Response(401)
        if path == "/api/version":
            return httpx.Response(200, text="0.16.0-test")
        if path == "/api/config":
            return httpx.Response(200, json={"cameras": {c: {} for c in self.cameras}})
        if path == "/api/events":
            q = request.url.params
            evs = self.events
            if q.get("labels"):
                evs = [e for e in evs if e["label"] in q["labels"].split(",")]
            if q.get("cameras"):
                evs = [e for e in evs if e["camera"] in q["cameras"].split(",")]
            evs = sorted(evs, key=lambda e: -e["start_time"])
            return httpx.Response(200, json=evs[: int(q.get("limit", "100"))])
        if path.startswith("/api/events/"):
            return self._event(path.removeprefix("/api/events/"))
        return httpx.Response(404)

    def _event(self, rest: str) -> httpx.Response:
        """One event, its snapshot (404 when it has none) or its thumbnail, as Frigate does."""
        eid, _, what = rest.partition("/")
        ev = next((e for e in self.events if e["id"] == eid), None)
        if ev is None:
            return httpx.Response(404, json={"success": False, "message": "Event not found"})
        if not what:
            return httpx.Response(200, json=ev)
        if what == "snapshot.jpg" and ev.get("has_snapshot", True):
            body = self.snapshots.get(eid, JPEG + f"snapshot-{eid}".encode())
        elif what == "thumbnail.jpg":
            body = self.thumbnails.get(eid, JPEG + f"thumb-{eid}".encode())
        else:
            return httpx.Response(404, json={"success": False, "message": "Not found"})
        return httpx.Response(200, content=body, headers={"content-type": "image/jpeg"})

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


def connect(monkeypatch, ha=None, frigate=None, excluded=(), ha_off=False, rooms=None, set_up=None):
    """Make the household look connected, with the fakes behind every client the service builds."""
    from services.house import frigate_client
    from services.house import ha_client
    from services.house import registry

    # No unit test opens a socket for the room lists: *rooms* is what they would have said.
    monkeypatch.setattr(registry, "load", lambda conn, deadline=None: rooms)
    monkeypatch.setattr(
        connection,
        "load_home_assistant",
        lambda: connection.HomeAssistantConnection(HA_URL, TOKEN),
    )
    monkeypatch.setattr(
        connection,
        "load_frigate",
        lambda: (
            connection.FrigateConnection(FR_URL, excluded_cameras=tuple(excluded))
            if frigate is not None
            else None
        ),
    )
    monkeypatch.setattr(connection, "load_excluded_cameras", lambda: tuple(excluded))
    monkeypatch.setattr(connection, "house_available", lambda: not ha_off)
    monkeypatch.setattr(
        connection, "house_set_up", lambda: not ha_off if set_up is None else set_up
    )
    if ha is not None:
        monkeypatch.setattr(ha_client.HAClient, "default_transport", httpx.MockTransport(ha))
    if frigate is not None:
        monkeypatch.setattr(
            frigate_client.FrigateClient, "default_transport", httpx.MockTransport(frigate)
        )


def event(cam, label, start, end=None, fp=False, **extra):
    d = {
        "id": f"{start.timestamp():.0f}-{cam}-{label}",
        "camera": cam,
        "label": label,
        "sub_label": None,
        "zones": [],
        "start_time": start.timestamp(),
        "end_time": (end or start + timedelta(seconds=20)).timestamp(),
        "false_positive": fp,
        "thumbnail": None,
        "data": {"top_score": 0.9},
    }
    d.update(extra)
    return d


__all__ = ["JPEG", "WEBP", "FakeFrigate", "FakeHA", "connect", "event", "iso", "json", "state"]
