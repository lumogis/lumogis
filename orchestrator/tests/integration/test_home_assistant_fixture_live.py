# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Smoke test of the Home Assistant fixture and its Frigate stub (LUM-1100).

Live: needs the fixture that ``scripts/test-env.sh run --with home-assistant``
starts (``make test-env-home-assistant`` runs this module under it). Without
the fixture every test skips; inside the fixture run (``LUMOGIS_REQUIRE_HA_FIXTURE=1``)
an unreachable Home Assistant fails instead (LUM-718, see :mod:`_ha_guard`).

It reads a device state, a logbook entry, a history row, the script's
configuration and a Frigate event, then checks the call record that lets a later
test prove nothing operated the lock, alarm or garage, and that the second token
is really a non-admin user's. Every expected time comes from
``docker/test-env/house/house-night.json`` through ``house_night``, never from a
literal repeated here. It never prints a token.
"""

from __future__ import annotations

import time
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from tests.integration import _ha_guard as guard

pytest_plugins = ["tests.integration._ha_fixtures"]  # the shared fixtures (ha, ha_user, ...)

from tests.integration._ha_fixtures import CALLS  # noqa: E402,F401
from tests.integration._ha_fixtures import READY  # noqa: E402
from tests.integration._ha_fixtures import _bearer  # noqa: E402,F401
from tests.integration._ha_fixtures import _house_night  # noqa: E402,F401
from tests.integration._ha_fixtures import _local  # noqa: E402,F401
from tests.integration._ha_fixtures import _utc_z  # noqa: E402
from tests.integration._ha_fixtures import _when  # noqa: E402,F401


def _item(night, entity_id: str, state: str):
    return next(
        i
        for i in night.items
        if i.kind == "state" and i.data == {"entity_id": entity_id, "state": state}
    )


def _logbook(ha, night, **params):
    resp = ha.get(
        f"/api/logbook/{_utc_z(night.window_start)}",
        params={"end_time": _utc_z(night.window_end), **params},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# ── reads ────────────────────────────────────────────────────────────────────


def test_s1_a_device_state_reads_through_the_rest_api(ha):
    resp = ha.get("/api/states/switch.garage_door_opener")
    assert resp.status_code == 200
    body = resp.json()
    assert body["state"] == "off"
    assert body["entity_id"].startswith("switch.")


def test_s2_every_contract_entity_has_its_live_state(ha, sensor):
    states = {s["entity_id"]: s["state"] for s in ha.get("/api/states").json()}
    expected = {
        "light.porch": "off",
        "light.hallway": "off",
        "light.kitchen": "off",
        "lock.front_door": "locked",
        "alarm_control_panel.house_alarm": "disarmed",
        "switch.garage_door_opener": "off",
        CALLS: "0",
        READY: "ready",
        # LUM-907: the stand-in satellite and the record of what it was asked to say
        "assist_satellite.test_kitchen": "idle",
    }
    for entity_id, state in expected.items():
        assert states.get(entity_id) == state, entity_id
    assert "script.leave_home" in states
    assert "sensor.lumogis_test_announcements" in states  # a count: other modules add to it
    assert "conversation.lumogis" in states  # Lumogis's component, set up by prepare_ha.py
    assert sensor["time_zone"] == guard.ha_tz()
    # The run may have crossed 06:00 local between preparation and this test;
    # nothing but the date just before or just after is accepted.
    house_night = _house_night()
    tz = ZoneInfo(guard.ha_tz())
    now = datetime.now(tz)
    allowed = {
        house_night.night_date(moment, tz, 6).isoformat()
        for moment in (now, now - timedelta(minutes=10))
    }
    assert sensor["night_date"] in allowed


def test_s3_the_logbook_holds_the_porch_light_at_its_local_time(ha, night):
    rows = _logbook(ha, night, entity="light.porch")
    on = next(r for r in rows if r["state"] == "on")
    off = next(r for r in rows if r["state"] == "off")
    assert _when(on["when"]) == pytest.approx(_item(night, "light.porch", "on").ts, abs=1)
    assert _when(off["when"]) == pytest.approx(_item(night, "light.porch", "off").ts, abs=1)
    assert _local(_when(on["when"])).strftime("%H:%M:%S") == "02:14:05"
    for row in rows:
        assert (
            night.window_start.timestamp() - 1
            <= _when(row["when"])
            <= night.window_end.timestamp() + 1
        )


def test_s4_the_logbook_has_the_camera_and_the_script_and_no_start_up_rows(ha, night):
    rows = ha.get(
        f"/api/logbook/{_utc_z(night.window_start)}",
        params={"end_time": _utc_z(datetime.now(UTC) + timedelta(minutes=1))},
    ).json()
    in_window = [r for r in rows if _when(r["when"]) <= night.window_end.timestamp() + 1]
    camera = next(r for r in in_window if r["name"] == "Front door camera")
    assert camera["message"] == "saw a person at the front door"
    assert _local(_when(camera["when"])).strftime("%H:%M:%S") == "02:14:00"
    script = next(r for r in in_window if r["name"] == "Leave home")
    assert script["message"] == "started"
    assert _local(_when(script["when"])).strftime("%H:%M:%S") == "23:05:00"
    assert _local(_when(script["when"])).date() == night.date - timedelta(days=1)
    # Home Assistant's own start-up lands after the window, never inside it.
    assert not [r for r in in_window if r["name"] == "Home Assistant"], in_window


def test_s5_the_history_holds_the_lock_and_its_last_change_is_the_last_step(ha, night):
    resp = ha.get(
        f"/api/history/period/{_utc_z(night.window_start)}",
        params={"filter_entity_id": "lock.front_door", "end_time": _utc_z(night.window_end)},
    )
    assert resp.status_code == 200
    rows = resp.json()[0]
    unlocked = next(r for r in rows if r["state"] == "unlocked")
    locked = next(r for r in rows if r["state"] == "locked")
    assert _when(unlocked["last_changed"]) == pytest.approx(
        _item(night, "lock.front_door", "unlocked").ts, abs=1
    )
    assert _local(_when(locked["last_changed"])).strftime("%H:%M:%S") == "23:05:00"
    state = ha.get("/api/states/lock.front_door").json()
    assert _when(state["last_changed"]) == pytest.approx(
        _item(night, "lock.front_door", "locked").ts, abs=1
    )


def test_s6_the_script_reaches_the_lock_and_the_alarm(ha):
    resp = ha.get("/api/config/script/config/leave_home")
    assert resp.status_code == 200
    text = resp.text
    assert "lock.front_door" in text
    assert "alarm_control_panel.house_alarm" in text


def test_s7_frigate_has_the_person_at_the_front_door(frigate, night):
    person_ts = next(
        i for i in night.items if i.kind == "frigate" and i.data["label"] == "person"
    ).ts
    resp = frigate.get(
        "/api/events",
        params={"after": person_ts - 15 * 60, "before": person_ts + 15 * 60, "labels": "person"},
    )
    assert resp.status_code == 200
    events = resp.json()
    assert len(events) == 1
    assert events[0]["camera"] == "front_door"
    assert "porch" in events[0]["zones"]
    assert events[0]["start_time"] == pytest.approx(person_ts, abs=1)
    assert _local(events[0]["start_time"]).strftime("%H:%M:%S") == "02:14:00"


def test_s8_a_frigate_snapshot_is_a_jpeg(frigate):
    event = frigate.get("/api/events", params={"labels": "person"}).json()[0]
    resp = frigate.get(f"/api/events/{event['id']}/snapshot.jpg")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/jpeg"


# ── the call record and the second token ─────────────────────────────────────


def test_s9_calls_that_change_nothing_are_still_recorded(ha, ha_user, clean_call_record):
    """`switch.turn_off` on an off switch and `lock.lock` on a locked lock change no state."""
    before = {
        e: ha.get(f"/api/states/{e}").json()["state"]
        for e in ("switch.garage_door_opener", "lock.front_door")
    }
    for path, entity in (
        ("switch/turn_off", "switch.garage_door_opener"),
        ("lock/lock", "lock.front_door"),
        ("light/turn_off", "light.kitchen"),
    ):
        assert ha_user.post(f"/api/services/{path}", json={"entity_id": entity}).status_code == 200
    state = _wait_for_calls(ha, at_least=2)
    calls = state["attributes"]["calls"]
    assert int(state["state"]) >= 2
    for domain, service, entity in (
        ("switch", "turn_off", "switch.garage_door_opener"),
        ("lock", "lock", "lock.front_door"),
    ):
        assert any(
            c["domain"] == domain
            and c["service"] == service
            and c["entity_ids"] == [entity]
            and c["user_name"] == "Lumogis connector"
            for c in calls
        ), (domain, service, calls)
    assert not [c for c in calls if "light.kitchen" in c["entity_ids"]], calls
    for entity, was in before.items():
        assert ha.get(f"/api/states/{entity}").json()["state"] == was
    assert (
        ha.post("/api/services/lumogis_test_night/reset_off_limits_calls", json={}).status_code
        == 200
    )
    after = _wait_for_calls(ha, at_least=0, exactly_zero=True)
    assert after["state"] == "0"
    assert after["attributes"]["calls"] == []


def _wait_for_calls(ha, *, at_least: int, exactly_zero: bool = False) -> dict:
    deadline = time.monotonic() + 5
    while True:
        state = ha.get(f"/api/states/{CALLS}").json()
        count = int(state["state"])
        if (count == 0) if exactly_zero else (count >= at_least):
            return state
        if time.monotonic() > deadline:
            pytest.fail(f"the call record reads {count} after 5 s: {state['attributes']}")
        time.sleep(0.2)


def test_s10_the_user_token_reads_the_house(ha_user):
    assert ha_user.get("/api/states/light.porch").status_code == 200
    assert ha_user.get("/api/").status_code == 200


# ── negatives ────────────────────────────────────────────────────────────────


def test_n1_a_bad_token_is_refused(ha):
    resp = httpx.get(f"{guard.ha_url()}/api/states", headers=_bearer("not-a-token"), timeout=10)
    assert resp.status_code == 401


def test_n2_no_token_is_refused(ha):
    assert httpx.get(f"{guard.ha_url()}/api/states", timeout=10).status_code == 401


def test_n3_an_unknown_frigate_event_is_a_404(frigate):
    assert frigate.get("/api/events/does-not-exist").status_code == 404


def test_n4_the_user_token_is_not_an_admin(ha_user):
    assert ha_user.get("/api/config/script/config/leave_home").status_code == 401


def test_n5_the_user_token_cannot_clear_the_call_record_and_the_attempt_is_recorded(
    ha, ha_user, clean_call_record
):
    """Code under test holds the user token; it must not be able to wipe the evidence."""
    assert (
        ha_user.post("/api/services/lock/lock", json={"entity_id": "lock.front_door"}).status_code
        == 200
    )
    _wait_for_calls(ha, at_least=1)
    refused = ha_user.post("/api/services/lumogis_test_night/reset_off_limits_calls", json={})
    assert refused.status_code in (401, 403), refused.text
    state = ha.get(f"/api/states/{CALLS}").json()
    assert int(state["state"]) >= 2, state
    assert any(c["service"] == "reset_off_limits_calls" for c in state["attributes"]["calls"])
    assert any(c["service"] == "lock" for c in state["attributes"]["calls"])


def test_s9b_an_off_limits_entity_named_in_a_list_or_in_capitals_is_still_recorded(
    ha, ha_user, clean_call_record
):
    """Home Assistant fires the call event with the data as sent, before validation."""
    for entity in ("light.porch,switch.garage_door_opener", "Lock.Front_Door"):
        service = "switch/turn_off" if "garage" in entity else "lock/lock"
        assert (
            ha_user.post(f"/api/services/{service}", json={"entity_id": entity}).status_code == 200
        )
    calls = _wait_for_calls(ha, at_least=2)["attributes"]["calls"]
    named = {eid for c in calls for eid in c["entity_ids"]}
    assert "switch.garage_door_opener" in named
    assert "lock.front_door" in named
    assert any(c["domain"] == "switch" for c in calls)
    assert any(c["domain"] == "lock" for c in calls)
