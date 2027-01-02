# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Home Assistant's room lists over a WebSocket, against a real local socket (LUM-907, G-tests)."""

from __future__ import annotations

import json
import threading
import time

import pytest
from services.house import connection
from services.house import names
from services.house import registry
from services.house.connection import HomeAssistantConnection
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Response
from websockets.sync.server import serve

AREAS = [{"area_id": "kitchen", "name": "Kitchen"}, {"area_id": "garage", "name": "Garage"}]
DEVICES = [
    {"id": "dev1", "name": "Shelly 1", "name_by_user": "Gate controller", "area_id": "garage"},
]
ENTITIES = {
    "entities": [
        {"ei": "light.kitchen", "ai": "kitchen"},
        {"ei": "switch.relay", "di": "dev1"},  # area only through its device
    ]
}
TOKEN = "t" * 40


class FakeSocket:
    """A Home Assistant WebSocket that answers per command; records what it was asked."""

    def __init__(self, refuse=(), auth_ok=True, redirect=False, delay=0.0):
        self.refuse = set(refuse)
        self.auth_ok = auth_ok
        self.redirect = redirect
        self.delay = delay
        self.location = "http://169.254.169.254/"
        self.connections = 0
        self.frames: list[dict] = []
        self.results = {
            "config/area_registry/list": AREAS,
            "config/device_registry/list": DEVICES,
            "config/entity_registry/list_for_display": ENTITIES,
        }

    def handler(self, ws):
        self.connections += 1
        ws.send(json.dumps({"type": "auth_required", "ha_version": "2026.12.2"}))
        auth = json.loads(ws.recv())
        self.frames.append(auth)
        if not self.auth_ok or auth.get("access_token") != TOKEN:
            ws.send(json.dumps({"type": "auth_invalid", "message": "Invalid password"}))
            return
        ws.send(json.dumps({"type": "auth_ok"}))
        while True:  # until the client closes
            try:
                msg = json.loads(ws.recv())
            except ConnectionClosed:
                return
            self.frames.append(msg)
            time.sleep(self.delay)
            ws.send(json.dumps({"id": msg["id"], "type": "event", "event": {}}))  # noise first
            if msg["type"] in self.refuse:
                ws.send(
                    json.dumps(
                        {
                            "id": msg["id"],
                            "type": "result",
                            "success": False,
                            "error": {"code": "unauthorized"},
                        }
                    )
                )
            else:
                ws.send(
                    json.dumps(
                        {
                            "id": msg["id"],
                            "type": "result",
                            "success": True,
                            "result": self.results[msg["type"]],
                        }
                    )
                )

    def process_request(self, connection_, request):
        if self.redirect:
            return Response(302, "Found", Headers(Location=self.location))
        return None


@pytest.fixture
def server():
    started = []

    def start(fake: FakeSocket) -> HomeAssistantConnection:
        srv = serve(fake.handler, "127.0.0.1", 0, process_request=fake.process_request)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        started.append(srv)
        port = srv.socket.getsockname()[1]
        return HomeAssistantConnection(f"http://127.0.0.1:{port}", TOKEN)

    registry._clear()
    yield start
    for srv in started:
        srv.shutdown()
    registry._clear()


def test_all_three_lists_give_the_full_level_and_device_inherited_areas(server):
    fake = FakeSocket()
    reg = registry.load(server(fake))
    assert reg is not None and reg.level == "full"
    assert [f["type"] for f in fake.frames[1:]] == [
        "config/area_registry/list",
        "config/device_registry/list",
        "config/entity_registry/list_for_display",
    ]
    assert fake.frames[0] == {"type": "auth", "access_token": TOKEN}
    assert reg.area_of("light.kitchen") == "kitchen"
    assert reg.area_of("switch.relay") == "garage"  # through its device
    assert reg.area_name_of("switch.relay") == "Garage"
    assert reg.device_name_of("switch.relay") == "Gate controller"  # the user's name wins
    assert reg.area_of("light.unknown") is None


def test_a_refused_device_list_leaves_entities_only(server):
    reg = registry.load(server(FakeSocket(refuse={"config/device_registry/list"})))
    assert reg is not None and reg.level == "entities_only"
    assert reg.area_of("light.kitchen") == "kitchen"
    assert reg.area_of("switch.relay") is None  # its area would come from its device


@pytest.mark.parametrize(
    "refused", ["config/area_registry/list", "config/entity_registry/list_for_display"]
)
def test_a_refused_area_or_entity_list_is_nothing(server, refused):
    reg = registry.load(server(FakeSocket(refuse={refused})))
    assert reg is None
    assert registry.level_of(reg) == "none"


def test_a_refused_sign_in_is_nothing(server):
    assert registry.load(server(FakeSocket(auth_ok=False))) is None


def test_a_redirect_is_not_followed_and_the_token_goes_nowhere_else(server):
    target = FakeSocket()  # a second server a redirect would point at
    target_conn = server(target)
    redirecting = FakeSocket(redirect=True)
    redirecting.location = target_conn.base_url.replace("http://", "ws://") + "/api/websocket"
    conn = server(redirecting)
    assert registry.load(conn) is None
    assert target.connections == 0 and target.frames == []


def test_a_message_over_the_cap_is_nothing(server, monkeypatch):
    monkeypatch.setattr(registry, "MAX_MESSAGE_BYTES", 2048)
    fake = FakeSocket()
    fake.results["config/area_registry/list"] = [
        {"area_id": f"a{i}", "name": "x" * 100} for i in range(100)
    ]
    assert registry.load(server(fake)) is None


def test_a_failure_caused_by_a_short_caller_deadline_is_not_remembered(server):
    fake = FakeSocket(delay=1.5)
    conn = server(fake)
    assert registry.load(conn, deadline=time.monotonic() + 0.5) is None
    fake.delay = 0.0
    assert registry.load(conn) is not None  # not cached as "unreadable"


def test_nothing_listening_is_nothing():
    registry._clear()
    assert registry.load(HomeAssistantConnection("http://127.0.0.1:9", TOKEN)) is None


def test_the_answer_is_cached_and_the_clearer_forgets_it(server):
    fake = FakeSocket()
    conn = server(fake)
    registry.load(conn)
    registry.load(conn)
    assert fake.connections == 1
    connection.clear_cache()
    registry.load(conn)
    assert fake.connections == 2


def test_a_failure_is_cached_briefly_so_a_refusing_house_costs_one_attempt(server):
    fake = FakeSocket(auth_ok=False)
    conn = server(fake)
    registry.load(conn)
    registry.load(conn)
    assert fake.connections == 1


def test_the_budget_bounds_a_slow_house(server):
    fake = FakeSocket(delay=3.0)
    start = time.monotonic()
    assert registry.load(server(fake), deadline=time.monotonic() + 1.0) is None
    assert time.monotonic() - start < 2.5


def test_the_websocket_address_follows_the_checked_base_url():
    assert registry._ws_url("http://10.0.0.5:8123") == "ws://10.0.0.5:8123/api/websocket"
    assert registry._ws_url("https://ha.example/base/") == "wss://ha.example/base/api/websocket"
    assert registry._ws_url("ftp://x") is None


def test_area_for_name_exact_loose_ambiguous_and_folded():
    reg = registry.Registry(
        "full", {"a": "Living room", "b": "Kitchen", "c": "Küche", "d": "Guest room"}
    )
    assert registry.area_for_name(reg, "kitchen") == "b"
    assert registry.area_for_name(reg, "kuche") == "c"  # spoken text drops the umlaut
    assert registry.area_for_name(reg, "living") == "a"
    assert registry.area_for_name(reg, "room") is None  # two areas fit: do not guess
    assert registry.area_for_name(reg, "attic") is None
    assert registry.area_for_name(None, "kitchen") is None


def test_aliases_and_entity_flags_are_read_and_may_be_missing():
    areas = [{"area_id": "a", "name": "Living Room", "aliases": ["Lounge"]}]
    entities = {
        "entities": [
            {"ei": "switch.hidden", "hb": True},
            {"ei": "switch.child_lock", "ec": 0},
            {"ei": "sensor.battery", "ec": 1},
            {"ei": "light.plain"},
        ]
    }
    reg = registry._build(areas, [], entities)
    assert reg.area_aliases == {"a": ("Lounge",)}
    assert reg.skip == {"switch.hidden", "switch.child_lock"}
    assert reg.diagnostic == {"sensor.battery"}
    bare = registry._build([{"area_id": "a", "name": "Hall"}], None, {"entities": []})
    assert bare.area_aliases == {} and bare.skip == bare.diagnostic == frozenset()


def test_in_area_never_treats_no_known_area_as_a_match():
    reg = registry.Registry("full", {"k": "Kitchen"}, {"light.a": "k"})
    refs = [
        names.EntityRef("light.a", "A", "light", None, 1),
        names.EntityRef("light.b", "B", "light", None, 1),
    ]
    assert [r.entity_id for r in registry.in_area(reg, "k", refs)] == ["light.a"]
    assert registry.in_area(reg, None, refs) == []
    assert registry.in_area(None, "k", refs) == []


# -- the voice and phone entities (LUM-1111) --------------------------------------------------


def _entry(eid, platform, rid, uid, device=None, area=None):
    return {
        "entity_id": eid, "platform": platform, "id": rid, "unique_id": uid,
        "device_id": device, "area_id": area, "original_name": None,
    }  # fmt: skip


@pytest.fixture
def voice_house():
    fake = FakeSocket()
    fake.results["config/entity_registry/list_for_display"] = {
        "entities": [
            {"ei": "light.kitchen", "pl": "hue"},
            {"ei": "assist_satellite.kitchen", "pl": "esphome", "di": "dev1"},
            {"ei": "sensor.kitchen_speaker", "pl": "voxprint", "di": "dev1"},
            {"ei": "sensor.anna_phone_area", "pl": "bermuda", "di": "dev1"},
        ]
    }
    fake.results["config/entity_registry/get_entries"] = {
        "assist_satellite.kitchen": _entry(
            "assist_satellite.kitchen", "esphome", "r1", "m", "dev1"
        ),
        "sensor.kitchen_speaker": _entry(
            "sensor.kitchen_speaker", "voxprint", "r2", "e-r1", "dev1"
        ),
        "sensor.anna_phone_area": _entry(
            "sensor.anna_phone_area", "bermuda", "r3", "irk", None, "x"
        ),
        "sensor.gone": None,
    }
    return fake


def test_the_identity_registry_asks_only_for_the_entities_it_needs(server, voice_house):
    reg = registry.load_identity(server(voice_house))
    asked = [f for f in voice_house.frames if f.get("type") == "config/entity_registry/get_entries"]
    assert [f["entity_ids"] for f in asked] == [
        ["assist_satellite.kitchen", "sensor.kitchen_speaker", "sensor.anna_phone_area"]
    ]
    assert reg.entry("sensor.kitchen_speaker").unique_id == "e-r1"
    assert reg.area_of("assist_satellite.kitchen") == "garage"  # through its device
    assert reg.area_of("sensor.anna_phone_area") == "x"
    assert reg.area_of("light.kitchen") is None
    # The integration's own name, not the one typed over it: it is matched to the voice sensor.
    assert reg.device_names["dev1"] == "Shelly 1"


@pytest.mark.parametrize(
    "refused",
    [
        "config/entity_registry/list_for_display",
        "config/entity_registry/get_entries",
        "config/device_registry/list",
    ],
)
def test_an_identity_registry_with_a_part_refused_never_names_an_area(server, voice_house, refused):
    voice_house.refuse = {refused}
    reg = registry.load_identity(server(voice_house))
    assert reg is None or reg.entries == ()


def test_the_display_list_tells_which_integration_made_an_entity(server, voice_house):
    reg = registry.load(server(voice_house))
    assert reg.entity_platform["sensor.kitchen_speaker"] == "voxprint"


ASSISTANTS = {
    "pipelines": [{"id": "p1", "name": "Home", "stt_engine": "stt.whisper", "stt_language": "en"}],
    "preferred_pipeline": "p1",
}


def _assistants(fake, conn):
    return registry.load_assistants(conn, deadline=time.monotonic() + 3)


def test_the_assistants_are_read_with_the_preferred_one(server):
    fake = FakeSocket()
    fake.results["assist_pipeline/pipeline/list"] = ASSISTANTS
    assert _assistants(fake, server(fake)) == (ASSISTANTS["pipelines"], "p1")
    assert [f["type"] for f in fake.frames[1:]] == ["assist_pipeline/pipeline/list"]


@pytest.mark.parametrize("kind", ["command", "auth"])
def test_refused_assistants_are_not_readable(server, kind):
    fake = FakeSocket(refuse={"assist_pipeline/pipeline/list"}, auth_ok=kind != "auth")
    fake.results["assist_pipeline/pipeline/list"] = ASSISTANTS
    assert _assistants(fake, server(fake)) is None


@pytest.mark.parametrize("result", [None, [], {"pipelines": "x"}, {"preferred_pipeline": "p1"}])
def test_assistants_of_a_wrong_shape_are_not_readable(server, result):
    fake = FakeSocket()
    fake.results["assist_pipeline/pipeline/list"] = result
    assert _assistants(fake, server(fake)) is None
