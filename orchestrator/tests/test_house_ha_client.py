# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``HAClient`` and the state reads: read-only, bounded, and truthful about failure."""

import json
import time
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import httpx
import pytest
from services.house import connection
from services.house import service
from services.house import state as state_mod
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.house.ha_client import HAClient

from tests import _house_fakes as fakes

NOW = datetime(2026, 12, 22, 18, 0, tzinfo=timezone.utc)  # 23:30 on the 22nd in Kolkata


def client(fake):
    return HAClient(
        connection.HomeAssistantConnection(fakes.HA_URL, fakes.TOKEN),
        transport=httpx.MockTransport(fake),
    )


def test_bearer_header_and_no_redirect_follow():
    seen = []

    def handler(req):
        seen.append(req.headers["authorization"])
        return httpx.Response(302, headers={"location": "http://169.254.169.254/"})

    c = HAClient(
        connection.HomeAssistantConnection(fakes.HA_URL, fakes.TOKEN),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(HouseReadError) as exc:
        c.config()
    assert exc.value.code == "bad_response" and len(seen) == 1
    assert seen[0] == f"Bearer {fakes.TOKEN}"


def test_logbook_path_timestamp_plus_encoded():
    fake = fakes.FakeHA()
    start = datetime(2026, 12, 22, 12, 30, tzinfo=timezone.utc)
    client(fake).logbook(start, start + timedelta(hours=12), ["lock.front_door", "light.porch"])
    req = fake.requests[0]
    assert req.url.raw_path.decode().startswith("/api/logbook/2026-12-22T12:30:00%2B00:00?")
    assert b"+" not in req.url.raw_path.split(b"?")[0]
    assert req.url.params["entity"] == "lock.front_door,light.porch"
    assert req.url.params["end_time"] == "2026-12-23T00:30:00+00:00"


def test_history_minimal_response_lists_keyed_by_first_row():
    hist = [
        [
            {
                "entity_id": "light.porch",
                "state": "off",
                "last_changed": "2026-12-22T12:30:00+00:00",
            },
            {"state": "on"},
        ],
        [
            {
                "entity_id": "lock.front_door",
                "state": "locked",
                "last_changed": "2026-12-22T12:30:00+00:00",
            }
        ],
    ]
    fake = fakes.FakeHA(history=hist)
    start = datetime(2026, 12, 22, 12, 30, tzinfo=timezone.utc)
    out = client(fake).history(
        start, start + timedelta(hours=1), ["lock.front_door", "light.porch"]
    )
    assert [s[0]["entity_id"] for s in out] == ["light.porch", "lock.front_door"]
    q = fake.requests[0].url.params
    assert "minimal_response" in q and "no_attributes" in q and "significant_changes_only" in q


def test_body_over_cap_stops_within_one_chunk_and_is_too_large(monkeypatch):
    pulled = []

    def gen():
        for _ in range(500):
            pulled.append(1)
            yield b"x" * 65536

    c = HAClient(
        connection.HomeAssistantConnection(fakes.HA_URL, fakes.TOKEN),
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=gen())),
    )
    with pytest.raises(HouseReadError) as exc:
        c.config()
    assert exc.value.code == "too_large"
    assert len(pulled) <= (8 * 1024 * 1024) // 65536 + 2


def test_only_get_requests():
    fake = fakes.FakeHA()
    c = client(fake)
    start = datetime(2026, 12, 22, 12, 30, tzinfo=timezone.utc)
    c.api_ok()
    c.config()
    c.states_snapshot()
    c.state("lock.front_door")
    c.logbook(start, start + timedelta(hours=1))
    c.history(start, start + timedelta(hours=1), ["lock.front_door"])
    c.is_admin_token()
    assert {r.method for r in fake.requests} == {"GET"}


@pytest.mark.parametrize(
    "probe,error_log,expected",
    [(401, None, False), (404, 200, True), (404, 401, False), (400, None, True)],
)
def test_is_admin_token(probe, error_log, expected):
    def handler(req):
        if req.url.path.endswith("lumogis-admin-probe"):
            return httpx.Response(probe)
        return httpx.Response(error_log or 500)

    c = HAClient(
        connection.HomeAssistantConnection(fakes.HA_URL, fakes.TOKEN),
        transport=httpx.MockTransport(handler),
    )
    assert c.is_admin_token() is expected


def test_connection_and_client_repr_hide_secrets():
    ha = connection.HomeAssistantConnection(fakes.HA_URL, fakes.TOKEN)
    fr = connection.FrigateConnection(fakes.FR_URL, "u", "pw-secret-123", "PEM-SECRET")
    for text in (repr(ha), repr(fr), repr(HAClient(ha))):
        assert fakes.TOKEN not in text and "pw-secret-123" not in text and "PEM-SECRET" not in text


def test_states_index_cached_and_keyed_on_token_hash():
    fake = fakes.FakeHA()
    c = client(fake)
    c.states_index()
    c.states_index()
    assert len([r for r in fake.requests if r.url.path == "/api/states"]) == 1
    other = HAClient(
        connection.HomeAssistantConnection(fakes.HA_URL, "z" * 40),
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[])),
    )
    assert other.cached_index() is None  # another token never sees the first token's index


def test_since_local_today_vs_earlier_day():
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Kolkata")
    now = datetime(2026, 12, 23, 3, 0, tzinfo=timezone.utc)  # 08:30 on the 23rd
    assert state_mod.since_local("2026-12-23T01:00:00+00:00", tz, now) == "06:30"
    assert state_mod.since_local("2026-12-22T17:09:00+00:00", tz, now) == "Tue 22 Dec 22:39"


# --- read_state ------------------------------------------------------------------------


def lines(result):
    return json.loads(state_mod.render(result))["things"]


def test_summary_uses_one_states_read_and_words(monkeypatch):
    fake = fakes.FakeHA()
    fakes.connect(monkeypatch, ha=fake)
    out = service.read_state([], now=NOW)
    assert len(fake.gets) == 2 and [r.url.path for r in fake.gets].count("/api/states") == 1
    text = lines(out)
    assert "Front door (lock): locked since 22:39" in text
    assert (
        "Garage door opener (switch): off since 22:39 — an opener switch; "
        "it does not show whether the door is open" in text
    )
    assert "Back door (door): open since 22:39" in text
    assert not any("Porch" in t or "Indoor" in t for t in text)


def test_named_things_read_one_state_each_and_person_is_home_or_away(monkeypatch):
    fake = fakes.FakeHA()
    fakes.connect(monkeypatch, ha=fake)
    out = service.read_state(["mum", "indoor temperature", "shed"], now=NOW)
    text = lines(out)
    assert "Mum (person): away since 22:39" in text
    assert "Indoor temperature (sensor): 21.5 °C since 22:39" in text
    assert out.not_found == ["shed"]
    assert "12.3" not in json.dumps(text)


def test_state_404_goes_to_not_found_and_drops_index(monkeypatch):
    """The thing is removed between the read of all states and its own."""
    fakes.connect(monkeypatch, ha=fakes.FakeHA())
    c = service.HAClient(connection.HomeAssistantConnection(fakes.HA_URL, fakes.TOKEN))

    def gone(self, entity_id, **kwargs):
        raise service.HouseReadError("not_found")

    monkeypatch.setattr(service.HAClient, "state", gone)
    out = service.read_state(["mum"], now=NOW)
    assert out.not_found == ["mum"] and c.cached_index() is None


def test_index_unreadable_falls_back_to_entity_ids(monkeypatch):
    fake = fakes.FakeHA(fail={"/api/states": 500})
    fake.fail = {"/api/states?": 500}
    fakes.connect(monkeypatch, ha=fake)

    def handler(req):
        if req.url.path == "/api/states":
            return httpx.Response(200, content=b"not json")
        return fake(req)

    from services.house.ha_client import HAClient as H

    monkeypatch.setattr(H, "default_transport", httpx.MockTransport(handler))
    out = service.read_state(["lock.front_door", "garage"], now=NOW)
    assert any("Front door" in t for t in lines(out))
    assert out.not_read == ["garage"] and "couldn't list" in " ".join(out.notes)
    with pytest.raises(HouseReadError):
        service.read_state([], now=NOW)


def test_state_deadline_names_unread(monkeypatch):
    fake = fakes.FakeHA()
    fakes.connect(monkeypatch, ha=fake)
    real = time.monotonic
    ticks = {"n": 0}

    def clock():
        ticks["n"] += 1
        return real() + (60.0 if ticks["n"] > 12 else 0.0)

    monkeypatch.setattr(time, "monotonic", clock)
    out = service.read_state(["mum", "front door", "porch"], now=NOW)
    assert out.not_read  # the later names were skipped, not silently dropped


def test_one_failed_read_keeps_the_other_answers(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(fail={"/api/states/lock.front_door": 500}))
    out = service.read_state(["front door", "porch"], now=NOW)
    assert out.not_read == ["front door"]
    assert [ln.entity_id for ln in out.lines] == ["light.porch"]


def test_every_read_failing_is_still_an_error(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(fail={"/api/states/": 500}))
    with pytest.raises(HouseReadError):
        service.read_state(["front door", "porch"], now=NOW)


def test_not_connected_raises(monkeypatch):
    def nope():
        raise HouseNotConnected("not_configured")

    monkeypatch.setattr(connection, "load_home_assistant", nope)
    with pytest.raises(HouseNotConnected):
        service.read_state([], now=NOW)


def test_excluded_camera_entity_never_in_state_or_summary(monkeypatch):
    states = fakes.HOUSE_STATES + [
        fakes.state(
            "binary_sensor.driveway_person_occupancy", "on", "Driveway person", dc="occupancy"
        ),
        fakes.state("lock.driveway_gate", "locked", "Driveway gate"),
    ]
    fake = fakes.FakeHA(states=states)
    fakes.connect(monkeypatch, ha=fake, excluded=["Driveway"])
    named = service.read_state(["driveway"], now=NOW)
    summary = service.read_state([], now=NOW)
    for result in (named, summary):  # the gate's lock is no camera
        said = [t for t in lines(result) if "Driveway" in t]
        assert len(said) == 1 and "Driveway gate" in said[0]


# -- LUM-907: the reads the off-limits check stands on ---------------------------------------


def test_entity_detail_reads_name_class_and_a_groups_members():
    fake = fakes.FakeHA(
        states=[
            fakes.state("cover.door", "closed", "Back gate", dc="gate"),
            fakes.state("light.all", "on", "All", entity_id=["light.a", "light.b"]),
            fakes.state("light.a", "on", "  "),
        ]
    )
    c = client(fake)
    d = c.entity_detail("cover.door")
    assert (d.friendly_name, d.device_class, d.members, d.state) == (
        "Back gate",
        "gate",
        None,
        "closed",
    )
    assert c.entity_detail("light.all").members == ("light.a", "light.b")
    assert c.entity_detail("light.a").friendly_name == ""  # blank is not a name
    assert all(r.method == "GET" for r in fake.requests)


@pytest.mark.parametrize("members", [[1, 2], {"a": 1}, 7])
def test_entity_detail_refuses_a_group_it_cannot_read(members):
    fake = fakes.FakeHA(states=[fakes.state("light.all", "on", "All", entity_id=members)])
    with pytest.raises(HouseReadError) as exc:
        client(fake).entity_detail("light.all")
    assert exc.value.code == "bad_response"


def test_entity_detail_a_missing_entity_is_not_found_and_nothing_is_cached():
    fake = fakes.FakeHA(states=[fakes.state("light.a", "on", "A")])
    c = client(fake)
    with pytest.raises(HouseReadError) as exc:
        c.entity_detail("light.zzz")
    assert exc.value.code == "not_found"
    c.entity_detail("light.a")
    c.entity_detail("light.a")
    assert len([r for r in fake.requests if r.url.path.endswith("light.a")]) == 2  # fresh each time


@pytest.mark.parametrize("unit,expected", [("°C", "°C"), ("°F", "°F"), ("K", None), (None, None)])
def test_temperature_unit_is_one_of_two_or_none(unit, expected):
    fake = fakes.FakeHA(temperature_unit=unit)
    assert client(fake).temperature_unit() == expected
