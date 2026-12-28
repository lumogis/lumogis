# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""One reading of a few entities with Home Assistant's own clock (LUM-1111)."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone

import httpx
import pytest
from services.house.connection import HomeAssistantConnection
from services.house.errors import HouseReadError
from services.house.ha_client import HAClient

from tests import _house_fakes as fakes

NOW = datetime(2026, 12, 23, 8, 0, 5, tzinfo=timezone.utc)


def client(handler) -> HAClient:
    conn = HomeAssistantConnection(fakes.HA_URL, fakes.TOKEN)
    return HAClient(conn, transport=httpx.MockTransport(handler))


def test_only_the_asked_entities_and_the_clock():
    house = fakes.FakeHA()
    house.clock = NOW
    ids = frozenset({"light.porch", "sensor.not_there"})
    states, clock = client(house).raw_states(ids)
    assert list(states) == ["light.porch"] and states["light.porch"]["state"] == "off"
    assert clock == NOW and len(house.requests) == 1


@pytest.mark.parametrize("header", [None, "", "yesterday"])
def test_no_usable_clock_is_none(header):
    headers = {} if header is None else {"date": header}
    c = client(lambda r: httpx.Response(200, json=[], headers=headers))
    assert c.raw_states(frozenset())[1] is None


def test_a_misshapen_entity_is_not_there():
    body = [
        {"entity_id": "a.b", "state": 5, "attributes": {}},
        {"entity_id": "a.c", "state": "x", "attributes": None},
        "noise",
    ]
    c = client(lambda r: httpx.Response(200, json=body))
    assert c.raw_states(frozenset({"a.b", "a.c"}))[0] == {}
    with pytest.raises(HouseReadError):
        client(lambda r: httpx.Response(200, json={})).raw_states(frozenset())
