# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The component's own rules on an automation (ADR 454), without Core and without Home Assistant.

``automation_rules.py`` and ``api.py`` are loaded by path. The live path is
``integration/test_house_automations_live.py``.
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import os
import stat
import sys
from pathlib import Path

import pytest
import yaml
from aiohttp import ClientSession
from aiohttp import web
from aiohttp.test_utils import TestServer

ROOT = Path(__file__).resolve().parents[2]
COMP = ROOT / "clients" / "home-assistant" / "custom_components" / "lumogis"

_spec = importlib.util.spec_from_file_location(
    "lumogis_automation_rules", COMP / "automation_rules.py"
)
rules = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = rules
_spec.loader.exec_module(rules)

ID = "lumogis_" + "0123456789abcdef" * 2

HOUSE = {
    "light.kitchen": rules.Device(),
    "light.hall": rules.Device(),
    "switch.fan_plug": rules.Device("outlet"),
    "switch.garage": rules.Device("garage"),
    "switch.gate": rules.Device("gate"),
    "switch.group": rules.Device(group=True),
    "climate.living": rules.Device(),
    "cover.blind": rules.Device("blind"),
    "cover.garage_door": rules.Device("garage"),
    "cover.hall_door": rules.Device("door"),
    "cover.drive_gate": rules.Device("gate"),
    "lock.front_door": rules.Device(),
    "alarm_control_panel.house": rules.Device(),
    "script.open_all": rules.Device(),
    "scene.night": rules.Device(),
    "automation.other": rules.Device(),
    "binary_sensor.back_door": rules.Device("door"),
}


def call(domain, service, *ids, **data):
    return {"domain": domain, "service": service, "entity_ids": list(ids), "data": data}


def payload(*actions, **changes):
    return {
        "v": 1,
        "id": ID,
        "alias": "Turn off Kitchen light, every day at 23:00",
        "description": "Made in Lumogis.",
        "start": {"kind": "time", "at": "23:00"},
        "weekdays": [],
        "actions": list(actions) or [call("light", "turn_off", "light.kitchen")],
        **changes,
    }


def build(p, **kw):
    return rules.build(p, HOUSE.get, **kw)


def test_the_table_is_cores():
    from services.house import off_limits

    assert rules.ALLOWED == {d: dict(s) for d, s in off_limits.ALLOWED.items()}
    assert rules.FAHRENHEIT_RANGE == off_limits.TEMPERATURE_RANGE["°F"]
    assert (
        rules.ALLOWED["climate"]["set_temperature"]["temperature"]
        == (off_limits.TEMPERATURE_RANGE["°C"])
    )
    for never in ("lock", "alarm_control_panel", "script", "scene", "automation", "homeassistant"):
        assert never not in rules.ALLOWED


OFF_LIMITS = {
    "lock": call("lock", "unlock", "lock.front_door"),
    "lock-lock": call("lock", "lock", "lock.front_door"),
    "lock-as-light": call("light", "turn_off", "lock.front_door"),
    "alarm": call("alarm_control_panel", "alarm_disarm", "alarm_control_panel.house"),
    "garage-switch": call("switch", "turn_on", "switch.garage"),
    "gate-switch-off": call("switch", "turn_off", "switch.gate"),
    "garage-cover": call("cover", "open_cover", "cover.garage_door"),
    "garage-cover-close": call("cover", "close_cover", "cover.garage_door"),
    "door-cover": call("cover", "open_cover", "cover.hall_door"),
    "gate-cover": call("cover", "stop_cover", "cover.drive_gate"),
    "script": call("script", "turn_on", "script.open_all"),
    "scene": call("scene", "turn_on", "scene.night"),
    "automation": call("automation", "turn_off", "automation.other"),
    "homeassistant": call("homeassistant", "turn_on", "light.kitchen"),
    "toggle": call("light", "toggle", "light.kitchen"),
    "data-entity": call("light", "turn_on", "light.kitchen", entity_id=1),
    "data-code": call("light", "turn_on", "light.kitchen", code=1),
    "group": call("switch", "turn_on", "switch.group"),
    "beside-allowed": call("switch", "turn_on", "switch.fan_plug", "switch.garage"),
    "unknown": call("light", "turn_off", "light.nowhere"),
    "too-many": call("light", "turn_off", *["light.kitchen"] * 21),
    "no-devices": call("light", "turn_off"),
}


@pytest.mark.parametrize("name", OFF_LIMITS)
def test_never_an_action(name):
    with pytest.raises(rules.Refused):
        build(payload(OFF_LIMITS[name]))
    with pytest.raises(rules.Refused):
        build(payload(call("light", "turn_off", "light.kitchen"), OFF_LIMITS[name]))


def test_time_start():
    assert build(payload(weekdays=["mon", "fri"])) == {
        "id": ID,
        "alias": "Turn off Kitchen light, every day at 23:00",
        "description": "Made in Lumogis.",
        "triggers": [{"trigger": "time", "at": "23:00:00"}],
        "conditions": [{"condition": "time", "weekday": ["mon", "fri"]}],
        "actions": [{"action": "light.turn_off", "target": {"entity_id": ["light.kitchen"]}}],
        "mode": "single",
    }


@pytest.mark.parametrize(
    ("start", "trigger"),
    [
        ({"kind": "sunset", "offset_minutes": 0}, {"trigger": "sun", "event": "sunset"}),
        (
            {"kind": "sunrise", "offset_minutes": -90},
            {"trigger": "sun", "event": "sunrise", "offset": "-01:30:00"},
        ),
        (
            {"kind": "sunset", "offset_minutes": 45},
            {"trigger": "sun", "event": "sunset", "offset": "00:45:00"},
        ),
        (
            {
                "kind": "device",
                "entity_id": "binary_sensor.back_door",
                "to": "on",
                "for_minutes": 0,
            },
            {
                "trigger": "state",
                "entity_id": ["binary_sensor.back_door"],
                "to": "on",
                "not_from": ["unavailable", "unknown"],
            },
        ),
        (
            {"kind": "device", "entity_id": "lock.front_door", "to": "locked", "for_minutes": 20},
            {
                "trigger": "state",
                "entity_id": ["lock.front_door"],
                "to": "locked",
                "not_from": ["unavailable", "unknown"],
                "for": {"minutes": 20},
            },
        ),
    ],
)
def test_each_start(start, trigger):
    assert build(payload(start=start))["triggers"] == [trigger]


def test_data_and_fahrenheit():
    p = payload(call("climate", "set_temperature", "climate.living", temperature=70))
    with pytest.raises(rules.Refused):
        build(p)
    assert build(p, fahrenheit=True)["actions"][0]["data"] == {"temperature": 70}


def _start(**changes):
    return {
        "kind": "device",
        "entity_id": "binary_sensor.back_door",
        "to": "on",
        "for_minutes": 0,
    } | changes


@pytest.mark.parametrize(
    "bad",
    [
        payload(extra=1),
        {k: v for k, v in payload().items() if k != "description"},
        payload(v=2),
        payload(v=True),
        payload(id="lumogis_1"),
        payload(id="mine"),
        payload(alias="{{ states('x') }}"),
        payload(alias="{% if 1 %}"),
        payload(alias="two\nlines"),
        payload(alias=""),
        payload(alias="x" * 121),
        payload(description="{{ 1 }}"),
        payload(start={"kind": "time", "at": "24:00"}),
        payload(start={"kind": "time", "at": "{{ now() }}"}),
        payload(start={"kind": "time", "at": "23:00", "x": 1}),
        payload(start={"kind": "sunset", "offset_minutes": 181}),
        payload(start={"kind": "sunset", "offset_minutes": 1.5}),
        payload(start={"kind": "template", "value_template": "x"}),
        payload(start=_start(entity_id="{{ x }}")),
        payload(start=_start(entity_id="binary_sensor.gone")),
        payload(start=_start(to="{{ 1 }}")),
        payload(start=_start(to="locked")),
        payload(start=_start(for_minutes=1441)),
        payload(start=_start(entity_id="light.kitchen", to="off")),  # also switched
        payload(weekdays=["mon", "mon"]),
        payload(weekdays=["funday"]),
        payload(call("light", "turn_off", "light.{{x}}")),
        payload(call("light", "turn_off", "Light.Kitchen")),
        payload(call("light", "turn_on", "light.kitchen", brightness_pct=0)),
        payload(call("light", "turn_on", "light.kitchen", brightness_pct="{{ 1 }}")),
        payload(call("light", "turn_on", "light.kitchen", brightness_pct=True)),
        payload(actions=[]),
        payload(*[call("light", "turn_off", "light.kitchen")] * 11),
    ],
)
def test_refused(bad):
    with pytest.raises(rules.Refused):
        build(bad)


# -- the file ---------------------------------------------------------------------------------

BLOCK = b"- id: lumogis_x\n  alias: Ours\n"
HAND = b"""# My own automations.  Keep!
- id: '1'
  alias: Night   # by hand
  description: !secret night_text
  triggers: []
  actions: []
"""


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_constructor("!secret", lambda loader, node: node.value)


def _read(data: bytes) -> list:
    return yaml.load(data, Loader=_Loader) or []


@pytest.mark.parametrize(
    "old",
    [
        HAND,
        HAND.rstrip(b"\n"),
        HAND + b"# a last word\n",
        HAND.replace(b"\n", b"\r\n"),
        b"",
        b"# nothing yet\n",
    ],
)
def test_append_keeps_every_byte_before(old):
    new = rules.append(old, BLOCK, empty=not _read(old))
    assert new.startswith(old) and new.endswith(BLOCK)
    assert [a["id"] for a in _read(new)] == [a["id"] for a in _read(old)] + ["lumogis_x"]


@pytest.mark.parametrize(
    ("old", "kept"),
    [
        (b"[]\n", b""),
        (b"[]", b""),
        (b"# before\n[]\n# after\n", b"# before\n# after\n"),
        (b"---\n  []  \r\n", b"---\n"),
    ],
)
def test_append_takes_out_only_the_empty_list(old, kept):
    new = rules.append(old, BLOCK, empty=True)
    assert new == kept + BLOCK and [a["id"] for a in _read(new)] == ["lumogis_x"]


@pytest.mark.parametrize("old", [b"[] # mine\n", b"[\n]\n", b"{}\n", b"[]\n[]\n", b"null\n"])
def test_append_refuses_what_it_cannot_add_to(old):
    with pytest.raises(rules.NotEditable):
        rules.append(old, BLOCK, empty=True)


@pytest.mark.parametrize("before", [HAND, HAND.rstrip(b"\n"), b"", b"# x\n[]\n"])
def test_take_back(before):
    after = rules.append(before, BLOCK, empty=not _read(before))
    assert rules.take_back(after, before, after) == before


def test_take_back_after_someone_else_wrote():
    after = rules.append(HAND, BLOCK, empty=False)
    edited = after.replace(b"Night", b"Late")
    assert rules.take_back(edited, HAND, after) == HAND.replace(b"Night", b"Late")
    assert rules.take_back(after + b"- id: '2'\n", HAND, after) is None
    assert rules.take_back(HAND, HAND, after) is None


# -- fetching it from Lumogis -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "got"),
    [
        (200, b'{"v": 1}', {"v": 1}),
        (404, b'{"error":"unknown_ticket"}', None),
        (302, b"", None),
        (200, b"<html>", None),
        (200, b"[1]", None),
        (200, b"x" * (70 * 1024), None),
    ],
)
def test_fetch(status, body, got):
    api_spec = importlib.util.spec_from_file_location("lumogis_automation_api", COMP / "api.py")
    api = importlib.util.module_from_spec(api_spec)
    api_spec.loader.exec_module(api)
    seen = []

    async def handler(request):
        seen.append((request.headers.get("Authorization"), await request.json()))
        return web.Response(status=status, body=body, headers={"Location": "/elsewhere"})

    async def run():
        app = web.Application()
        app.router.add_post("/api/v1/house/automation", handler)
        async with TestServer(app) as server, ClientSession() as session:
            client = api.LumogisClient(session, str(server.make_url("")), "lspk_t")
            return await client.fetch_automation("t" * 43)

    assert asyncio.run(run()) == got
    assert seen == [("Bearer lspk_t", {"ticket": "t" * 43})]


# -- the two pieces of ``automations.py`` that need no Home Assistant to run -------------------


def _piece(name: str, **seen):
    tree = ast.parse((COMP / "automations.py").read_text())
    node = next(n for n in tree.body if getattr(n, "name", "") == name)
    module = ast.Module(body=[node], type_ignores=[])
    scope = {"asyncio": asyncio, "os": os, "stat": stat, "ConfigEntry": object, **seen}
    exec(compile(module, "automations.py", "exec"), scope)  # noqa: S102 - our own file
    return scope[name]


@pytest.mark.parametrize(("had", "private"), [(0o600, True), (0o640, False), (None, False)])
def test_a_private_file_is_written_private(tmp_path, had, private):
    path = tmp_path / "automations.yaml"
    if had is not None:
        path.write_bytes(b"[]\n")
        path.chmod(had)
    wrote = []

    def atomic(name, data, private=False, mode="w"):
        wrote.append(private)
        Path(name).write_bytes(data)

    _piece("_write", write_utf8_file_atomic=atomic)(str(path), b"- a: 1\n")
    assert wrote == [private] and (had is None or stat.S_IMODE(path.stat().st_mode) == had)


def test_the_entry_that_knows_the_number_is_not_held_up():
    class Entry:
        def __init__(self, answer, delay):
            async def fetch(ticket):
                await asyncio.sleep(delay)
                return answer

            self.runtime_data = type("Data", (), {"fetch_automation": staticmethod(fetch)})

    fetch = _piece("_fetch")

    async def run(*entries):
        return await asyncio.wait_for(fetch(list(entries), "t"), 2)

    assert asyncio.run(run(Entry(None, 30), Entry({"v": 1}, 0))) == {"v": 1}
    assert asyncio.run(run(Entry(None, 0), Entry({"v": 1}, 0.01))) == {"v": 1}
    assert asyncio.run(run(Entry(None, 0))) is None and asyncio.run(run()) is None


def _self(service, to, entity="light.kitchen"):
    start = {"kind": "device", "entity_id": entity, "to": to, "for_minutes": 30}
    return payload(call(entity.split(".")[0], service, entity), start=start)


def test_the_start_device_may_be_switched_back():
    assert build(_self("turn_off", "on"))["actions"][0]["action"] == "light.turn_off"


@pytest.mark.parametrize(
    ("service", "to"), [("turn_on", "on"), ("turn_off", "off"), ("turn_on", "off")]
)
def test_the_start_device_may_not_be_switched_otherwise(service, to):
    with pytest.raises(rules.Refused):
        build(_self(service, to))
