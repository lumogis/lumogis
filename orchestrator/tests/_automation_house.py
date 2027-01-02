# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A fake house for the automation tests: Home Assistant with Lumogis's own service."""

from __future__ import annotations

import copy
import json

import httpx
from services.house import ha_write
from services.house import registry
from services.house.ha_write import HAWriter
from tests._house_fakes import FakeHA
from tests._house_fakes import connect
from tests._house_fakes import state

STATES = [
    state("light.kitchen", "off", "Kitchen light"),
    state("light.hall", "off", "Hall light"),
    state("light.porch", "off", "Porch lamp"),
    state("switch.fan_plug", "off", "Desk plug"),
    state("fan.bedroom", "off", "Bedroom fan"),
    state("climate.living", "heat", "Living heating", temperature=20),
    state("cover.blind", "open", "Office blind", dc="blind"),
    state("cover.garage_door", "closed", "Big door", dc="garage"),
    state("cover.hall_door", "closed", "Hall shutter", dc="door"),
    state("media_player.tv", "idle", "Television"),
    state("vacuum.robo", "docked", "Robot"),
    state("lock.front_door", "locked", "Front door"),
    state("alarm_control_panel.house", "disarmed", "House alarm"),
    state("switch.garage_door_opener", "off", "Garage door opener"),
    state("switch.freezer", "on", "Freezer"),
    state("switch.group", "off", "All plugs", entity_id=["switch.fan_plug"]),
    state(
        "switch.bad_group",
        "off",
        "Mixed plugs",
        entity_id=["switch.fan_plug", "switch.garage_door_opener"],
    ),
    state("script.open_all", "off", "Open all"),
    state("scene.night", "scening", "Night scene"),
    state("automation.other", "on", "Other automation"),
    state("binary_sensor.back_door", "off", "Back door", dc="door"),
    state("binary_sensor.hall_motion", "off", "Hall motion", dc="motion"),
    state("sensor.temp", "21", "Temperature"),
    state("camera.drive", "idle", "Driveway"),
    state("binary_sensor.drive_motion", "off", "Driveway motion", dc="motion"),
]

ADMIN = frozenset({"switch.freezer"})


class AutomationHA(FakeHA):
    """``GET /api/services`` and ``POST /api/services/lumogis/save_automation`` beside the rest.

    ``result``: what the component answers; an exception or status code fails the post.
    ``component``: called with the ticket, as the real one fetches the automation.
    """

    def __init__(self, states=None, has_component=True, result="saved", component=None, **kw):
        super().__init__(states=copy.deepcopy(STATES if states is None else states), **kw)
        self.has_component = has_component
        self.result = result
        self.component = component
        self.saved: list[dict] = []
        self.tickets: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/services" and request.method == "GET":
            self.requests.append(request)
            services = [{"domain": "light", "services": {"turn_on": {}}}]
            if self.has_component:
                services.append({"domain": "lumogis", "services": {"save_automation": {}}})
            return httpx.Response(200, json=services)
        if path == "/api/services/lumogis/save_automation":
            self.requests.append(request)
            body = json.loads(request.content)
            self.tickets.append(body["ticket"])
            if isinstance(self.result, Exception):
                raise self.result
            if isinstance(self.result, int):
                return httpx.Response(self.result, text="")
            if self.component:
                self.saved.append(self.component(body["ticket"]))
            return httpx.Response(
                200,
                json={"changed_states": [], "service_response": {"result": self.result}},
            )
        return super().__call__(request)


NO_ROOMS = registry.Registry("full", {}, {})


def house(monkeypatch, *, rooms=NO_ROOMS, excluded=(), admin=ADMIN, **kw) -> AutomationHA:
    """``rooms=None``: the room lists can't be read."""
    fake = AutomationHA(**kw)
    connect(monkeypatch, ha=fake, excluded=excluded, rooms=rooms)
    monkeypatch.setattr(HAWriter, "default_transport", httpx.MockTransport(fake))
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: admin)
    return fake


def rooms(**areas) -> registry.Registry:
    """``rooms(Kitchen=("light.kitchen",))``."""
    ids = {name: f"a{n}" for n, name in enumerate(areas)}
    return registry.Registry(
        "full",
        {ids[name]: name for name in areas},
        {eid: ids[name] for name, eids in areas.items() for eid in eids},
    )
