# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Saving an automation on a real, throwaway Home Assistant (ADR 454).

Live: needs ``scripts/test-env.sh run --with home-assistant`` (``make test-env-home-assistant``).
The component fetches from ``lumogis-stub``, which gives out what a test plants there; the last
test lets Core's own code make the card and the press, with the stub only passing on what Core
put behind its one-time number.
"""

from __future__ import annotations

import os
import secrets
import time
from collections.abc import Iterator
from uuid import uuid4

import httpx
import pytest
from services.house import automations
from services.house import connection
from services.house import ha_write

from tests.integration import _ha_guard as guard

pytest_plugins = ["tests.integration._ha_fixtures"]

STUB_URL = os.environ.get("LUMOGIS_TEST_STUB_URL", "http://lumogis-stub:5100")
SERVICE = "/api/services/lumogis/save_automation?return_response"
HAND = "lumogis_test_hand_written"
CALLS = "sensor.lumogis_test_off_limits_calls"


@pytest.fixture
def stub() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=STUB_URL, timeout=10) as client:
        try:
            client.post("/api/stub/reset").raise_for_status()
        except httpx.HTTPError as exc:
            guard.require_ha(exc, what="lumogis-stub")
        yield client
        client.post("/api/stub/reset")


def _file(ha) -> str:
    r = ha.post("/api/services/lumogis_test_night/read_automations?return_response", json={})
    r.raise_for_status()
    return r.json()["service_response"]["text"]


def _set_file(ha, text: str) -> None:
    ha.post(
        "/api/services/lumogis_test_night/empty_automations", json={"text": text}
    ).raise_for_status()


@pytest.fixture
def automations_file(ha) -> Iterator[str]:
    """The file as it was; put back afterwards."""
    before = _file(ha)
    yield before
    _set_file(ha, before)


@pytest.fixture
def record(ha) -> Iterator[None]:
    ha.post("/api/services/lumogis_test_night/reset_off_limits_calls", json={}).raise_for_status()
    yield
    assert ha.get(f"/api/states/{CALLS}").json()["state"] == "0"


def _call(domain, service, *ids, **data):
    return {"domain": domain, "service": service, "entity_ids": list(ids), "data": data}


def _payload(*actions, start=None) -> dict:
    return {
        "v": 1,
        "id": f"lumogis_{uuid4().hex}",
        "alias": "Turn on Kitchen, test",
        "description": "Made in Lumogis.",
        "start": start or {"kind": "time", "at": "03:17"},
        "weekdays": [],
        "actions": list(actions) or [_call("light", "turn_on", "light.kitchen")],
    }


def _save(ha_user, stub, payload: dict) -> str:
    ticket = secrets.token_urlsafe(32)
    stub.post(
        "/api/stub/automation", json={"ticket": ticket, "payload": payload}
    ).raise_for_status()
    r = ha_user.post(SERVICE, json={"ticket": ticket})
    r.raise_for_status()
    return r.json()["service_response"]["result"]


def _loaded(ha, automation_id: str) -> str | None:
    """The state of the automation with this id, by its attribute."""
    for state in ha.get("/api/states").json():
        if state["entity_id"].startswith("automation.") and state["attributes"].get("id") == (
            automation_id
        ):
            return state["state"]
    return None


def test_saved_through_the_ordinary_account_and_loaded(ha, ha_user, stub, automations_file, record):
    payload = _payload()
    assert _save(ha_user, stub, payload) == "saved"
    assert _loaded(ha, payload["id"]) == "on"
    after = _file(ha)
    assert after.startswith(automations_file) and after.count(payload["id"]) == 1
    assert _loaded(ha, HAND) == "on"
    assert _save(ha_user, stub, payload) == "already"
    assert _file(ha) == after


def test_a_file_that_holds_only_an_empty_list(ha, ha_user, stub, automations_file, record):
    _set_file(ha, "# mine\n[]\n")
    payload = _payload()
    assert _save(ha_user, stub, payload) == "saved"
    assert _loaded(ha, payload["id"]) == "on"
    assert _file(ha).startswith("# mine\n- ")


@pytest.mark.parametrize(
    "start",
    [
        {"kind": "sunset", "offset_minutes": -30},
        {"kind": "sunrise", "offset_minutes": 0},
        {"kind": "device", "entity_id": "binary_sensor.hall_sensor", "to": "on", "for_minutes": 0},
        {"kind": "device", "entity_id": "binary_sensor.left_sash", "to": "off", "for_minutes": 5},
        {"kind": "device", "entity_id": "lock.front_door", "to": "unlocked", "for_minutes": 0},
    ],
)
def test_sun_and_state_starts_are_accepted(ha, ha_user, stub, automations_file, record, start):
    payload = _payload(start=start)
    assert _save(ha_user, stub, payload) == "saved"
    assert _loaded(ha, payload["id"]) == "on"


def test_a_state_start_really_switches_the_light(ha, ha_user, stub, automations_file, record):
    def toggle(service: str, entity_id: str) -> None:
        ha.post(f"/api/services/input_boolean/{service}", json={"entity_id": entity_id})

    toggle("turn_off", "input_boolean.hall_sensor")
    toggle("turn_off", "input_boolean.kitchen_light")
    start = {
        "kind": "device",
        "entity_id": "binary_sensor.hall_sensor",
        "to": "on",
        "for_minutes": 0,
    }
    assert _save(ha_user, stub, _payload(start=start)) == "saved"
    toggle("turn_on", "input_boolean.hall_sensor")
    deadline = time.monotonic() + 10
    while ha.get("/api/states/light.kitchen").json()["state"] != "on":
        assert time.monotonic() < deadline, "the automation did not switch the light"
        time.sleep(0.2)
    toggle("turn_off", "input_boolean.hall_sensor")
    toggle("turn_off", "input_boolean.kitchen_light")


@pytest.mark.parametrize(
    "action",
    [
        _call("lock", "unlock", "lock.front_door"),
        _call("alarm_control_panel", "alarm_disarm", "alarm_control_panel.house_alarm"),
        _call("script", "turn_on", "script.leave_home"),
    ],
)
def test_the_component_refuses_it_by_itself(ha, ha_user, stub, automations_file, record, action):
    payload = _payload(action)
    assert _save(ha_user, stub, payload) == "refused"
    assert _file(ha) == automations_file and _loaded(ha, payload["id"]) is None


def test_a_made_up_number_saves_nothing(ha, ha_user, stub, automations_file, record):
    r = ha_user.post(SERVICE, json={"ticket": secrets.token_urlsafe(32)})
    assert r.json()["service_response"] == {"result": "no_ticket"}
    assert _file(ha) == automations_file


def test_from_core_to_the_house(ha, ha_user, stub, automations_file, record, monkeypatch):
    """Core's own code makes the card and the press against this house."""
    monkeypatch.setattr(
        connection,
        "load_home_assistant",
        lambda: connection.HomeAssistantConnection(guard.ha_url(), guard.ha_user_token()),
    )
    monkeypatch.setattr(connection, "load_excluded_cameras", lambda: ())
    monkeypatch.setattr(connection, "house_available", lambda: True)
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset())
    monkeypatch.setattr(automations, "write_audit", lambda entry: None)
    issue = automations._issue

    def planted(payload: dict) -> str:
        ticket = issue(payload)
        stub.post("/api/stub/automation", json={"ticket": ticket, "payload": payload})
        return ticket

    monkeypatch.setattr(automations, "_issue", planted)
    connection.clear_cache()
    from models.house_automations import TimeStart

    automation, lines, _ = automations.prepare(
        TimeStart(kind="time", at="23:00"),
        [],
        [automations.Wish("turn_off", None, "kitchen", "")],
        "Turn off the kitchen light at 11 every night.",
        deadline=time.monotonic() + 12,
    )
    request_id = uuid4()
    assert automations.save("u1", request_id, automation, lines) == "saved"
    assert _loaded(ha, f"lumogis_{request_id.hex}") == "on"
    connection.clear_cache()
