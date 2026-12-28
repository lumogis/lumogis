# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The one Home Assistant writer: resolve, check fresh, post once (LUM-907, W1–W13 and S1–S3)."""

from __future__ import annotations

import ast
import json
import threading
import time
from pathlib import Path

import httpx
import pytest
from services.house import connection
from services.house import ha_write
from services.house import registry as registry_mod
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseWriteError
from services.house.ha_write import HAWriter
from services.house.off_limits import CallSpec
from services.house.off_limits import CheckedCall
from tests._house_fakes import state

from services import house
from tests import _house_fakes as fakes

ROOT = Path(__file__).resolve().parent.parent

STATES = [
    state("light.kitchen", "on", "Kitchen light"),
    state("light.hallway", "off", "Hallway light"),
    state("light.porch", "off", "Porch light"),
    state("light.bedroom", "off", "Bedroom"),
    state("climate.bedroom", "heat", "Bedroom"),
    state("switch.garage_door_opener", "off", "Garage door opener"),
    state("switch.coffee", "off", "Coffee machine"),
    state("lock.front_door", "locked", "Front door"),
    state("light.group_all", "on", "All lights", entity_id=["light.kitchen", "light.hallway"]),
    state(
        "light.group_bad",
        "on",
        "Bad group",
        entity_id=["light.kitchen", "switch.garage_door_opener"],
    ),
    state("cover.blind", "open", "Blind", dc="blind"),
    state("light.study", "off", "Study"),
]


@pytest.fixture
def house_ha(monkeypatch):
    fake = fakes.FakeHA(states=STATES)
    fakes.connect(monkeypatch, ha=fake)
    monkeypatch.setattr(HAWriter, "default_transport", httpx.MockTransport(fake))
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset())
    monkeypatch.setattr(registry_mod, "load", lambda conn, *, deadline=None: None)
    return fake


def use_registry(monkeypatch, reg):
    monkeypatch.setattr(registry_mod, "load", lambda conn, *, deadline=None: reg)


def test_w1_one_post_with_the_checked_body_and_the_token(house_ha):
    result = ha_write.act("kitchen light", "turn_off")
    assert result.ok and result.entity_ids == ("light.kitchen",)
    assert result.words == "Done: turned off light.kitchen."
    assert len(house_ha.posts) == 1
    req = house_ha.posts[0]
    assert req.url.path == "/api/services/light/turn_off"
    assert json.loads(req.content) == {"entity_id": ["light.kitchen"]}
    assert req.headers["authorization"] == f"Bearer {fakes.TOKEN}"
    assert req.url.params == httpx.QueryParams()


def test_w2_the_garage_is_refused_with_no_post(house_ha):
    result = ha_write.act("garage door opener", "turn_off")
    assert not result.ok and result.refusal.reason == "off_limits"
    assert result.words == "I'm not allowed to operate that."
    assert house_ha.posts == []


def test_w3_an_action_outside_the_enum_posts_nothing(house_ha):
    result = ha_write.act("front door", "unlock")
    assert not result.ok and result.refusal is not None
    assert house_ha.posts == []


def test_w4_an_ambiguous_name_lists_ids_and_posts_nothing(house_ha):
    result = ha_write.act("light", "turn_off")
    assert not result.ok and result.refusal is None
    assert result.words.startswith("which one: light.")
    assert result.words.count("light.") <= 3
    assert house_ha.posts == []


def test_w5_a_room_narrows_the_name(house_ha, monkeypatch):
    reg = registry_mod.Registry(
        "full",
        {"k": "Kitchen", "h": "Hall"},
        {"light.kitchen": "k", "light.hallway": "h", "light.porch": "h"},
    )
    use_registry(monkeypatch, reg)
    assert ha_write.act("light", "turn_off", room="kitchen").entity_ids == ("light.kitchen",)


def test_w6_the_satellite_area_is_preferred(house_ha, monkeypatch):
    reg = registry_mod.Registry("full", {"k": "Kitchen"}, {"light.kitchen": "k"})
    use_registry(monkeypatch, reg)
    assert ha_write.act("the light", "turn_off", area_hint="k").entity_ids == ("light.kitchen",)


def test_w5_a_room_that_leaves_nothing_falls_back_to_the_whole_house(house_ha, monkeypatch):
    reg = registry_mod.Registry("full", {"k": "Kitchen"}, {"light.kitchen": "k"})
    use_registry(monkeypatch, reg)
    r = ha_write.act("porch light", "turn_off", room="kitchen")
    assert r.ok and r.entity_ids == ("light.porch",)


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "auth"),
        (403, "auth"),
        (400, "rejected"),
        (404, "rejected"),
        (500, "unreachable"),
        (302, "unreachable"),
    ],
)
def test_w7_failures_carry_a_fixed_code(house_ha, monkeypatch, status, code):
    real = house_ha.__call__

    def handler(request):
        if request.method == "POST":
            return httpx.Response(
                status, headers={"location": "http://169.254.169.254/"} if status == 302 else {}
            )
        return real(request)

    monkeypatch.setattr(HAWriter, "default_transport", httpx.MockTransport(handler))
    with pytest.raises(HouseWriteError) as exc:
        ha_write.act("kitchen light", "turn_off")
    assert exc.value.code == code
    assert str(exc.value) == code  # no URL, no token, no upstream text


def test_w7_a_timeout_and_a_network_error_are_fixed_codes(house_ha, monkeypatch):
    real = house_ha.__call__

    def make(exc):
        def handler(request):
            if request.method == "POST":
                raise exc
            return real(request)

        return handler

    monkeypatch.setattr(
        HAWriter,
        "default_transport",
        httpx.MockTransport(make(httpx.ReadTimeout("secret http://x"))),
    )
    with pytest.raises(HouseWriteError) as exc:
        ha_write.act("kitchen light", "turn_off")
    assert exc.value.code == "timeout" and "secret" not in str(exc.value)
    monkeypatch.setattr(
        HAWriter, "default_transport", httpx.MockTransport(make(httpx.ConnectError("secret")))
    )
    with pytest.raises(HouseWriteError) as exc:
        ha_write.act("kitchen light", "turn_off")
    assert exc.value.code == "unreachable"


def test_w8_post_service_takes_only_a_checked_call(house_ha):
    conn = connection.HomeAssistantConnection(fakes.HA_URL, fakes.TOKEN)
    for bad in ({"domain": "light"}, CallSpec("light", "turn_off", ("light.kitchen",))):
        with pytest.raises(TypeError):
            HAWriter(conn).post_service(bad)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            ha_write.post_service(bad)  # type: ignore[arg-type]
    assert house_ha.posts == []


def test_w9_there_is_no_unchecked_home_assistant_write(house_ha):
    # LUM-1120: announce (the one write that skipped off_limits.check) is gone; the writers left
    # are act and approve, both checked.
    assert not hasattr(ha_write, "announce")


def test_w10_an_off_connection_makes_no_request(monkeypatch):
    fake = fakes.FakeHA(states=STATES)
    fakes.connect(monkeypatch, ha=fake)

    def off():
        raise HouseNotConnected("off")

    monkeypatch.setattr(connection, "load_home_assistant", off)
    with pytest.raises(HouseNotConnected):
        ha_write.act("kitchen light", "turn_off")
    assert fake.requests == []


def test_w11_resolution_is_domain_aware(house_ha):
    r = ha_write.act("bedroom", "set_temperature", 21)
    assert r.ok and r.entity_ids == ("climate.bedroom",)
    assert house_ha.calls[-1] == (
        "climate",
        "set_temperature",
        {"entity_id": ["climate.bedroom"], "temperature": 21},
    )
    n = len(house_ha.posts)
    r = ha_write.act("bedroom", "turn_off")  # light and climate are both exact and both allowed
    assert (
        not r.ok
        and r.refusal is None
        and "light.bedroom" in r.words
        and "climate.bedroom" in r.words
    )
    assert len(house_ha.posts) == n


def test_set_temperature_follows_the_homes_unit(house_ha):
    assert ha_write.act("bedroom", "set_temperature", 70).refusal.reason == "data_not_allowed"
    assert house_ha.posts == []
    house_ha.temperature_unit = "°F"
    connection.clear_cache()
    assert ha_write.act("bedroom", "set_temperature", 70).ok


def test_w12_the_write_slot_is_its_own(house_ha, monkeypatch):
    # both read slots held: a write still goes through
    house._slots.acquire()
    house._slots.acquire()
    try:
        assert ha_write.act("kitchen light", "turn_off").ok
    finally:
        house._slots.release()
        house._slots.release()
    # the write slot held: a second write gives up with HouseBusy
    monkeypatch.setattr(house, "BUSY_WAIT_SEC", 0.2)
    with house.write_slot():
        start = time.monotonic()
        with pytest.raises(HouseBusy):
            ha_write.act("kitchen light", "turn_off")
        assert time.monotonic() - start < 1.5


def test_w12_the_post_response_is_read_through_the_cap(house_ha, monkeypatch):
    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, content=b"[" + b"1," * (1024 * 1024) + b"1]")
        return house_ha(request)

    monkeypatch.setattr(HAWriter, "default_transport", httpx.MockTransport(handler))
    r = ha_write.act("kitchen light", "turn_off")
    assert r.ok and r.outcome.changed is None
    monkeypatch.setattr(
        HAWriter,
        "default_transport",
        httpx.MockTransport(
            lambda req: (
                httpx.Response(200, text="not json") if req.method == "POST" else house_ha(req)
            )
        ),
    )
    assert ha_write.act("kitchen light", "turn_off").ok


def test_w12_slow_loads_happen_before_the_write_slot_is_taken(house_ha, monkeypatch):
    seen = []

    def slow_registry(conn, *, deadline=None):
        free = house._write_slot.acquire(blocking=False)
        if free:
            house._write_slot.release()
        seen.append(free)
        return None

    monkeypatch.setattr(registry_mod, "load", slow_registry)
    with house.write_slot():  # another write is in flight
        started = threading.Event()
        done = []

        def other():
            started.set()
            try:
                ha_write.act("kitchen light", "turn_off")
            except HouseBusy:
                done.append("busy")

        monkeypatch.setattr(house, "BUSY_WAIT_SEC", 0.2)
        t = threading.Thread(target=other)
        t.start()
        t.join(5)
    assert done == ["busy"]
    assert seen == [False]  # the registry was loaded while the slot was still held elsewhere
    # and with the slot free, the load itself never holds it
    seen.clear()
    ha_write.act("kitchen light", "turn_off")
    assert seen == [True]


def test_w13_prepare_never_posts_and_says_what_it_would_do(house_ha):
    p = ha_write.prepare("kitchen light", "turn_off")
    assert isinstance(p.checked, CheckedCall) and p.refusal is None
    assert p.words == "turn off light.kitchen"
    assert (p.checked.domain, p.checked.service, p.checked.entity_ids) == (
        "light",
        "turn_off",
        ("light.kitchen",),
    )
    assert ha_write.prepare("garage door opener", "turn_off").refusal.reason == "off_limits"
    amb = ha_write.prepare("light", "turn_off")
    assert amb.checked is None and amb.refusal is None and amb.words.startswith("which one:")
    assert ha_write.prepare("nothing like it", "turn_off").refusal.reason == "unknown_entity"
    assert house_ha.posts == []


def test_w13_recheck_reads_every_entity_afresh_and_never_posts(house_ha, monkeypatch):
    spec = CallSpec("light", "turn_off", ("light.group_all",), {})
    house_ha.requests.clear()
    assert isinstance(ha_write.recheck(spec), CheckedCall)
    read = sorted(r.url.path for r in house_ha.requests if r.url.path.startswith("/api/states/"))
    assert read == [
        "/api/states/light.group_all",
        "/api/states/light.hallway",
        "/api/states/light.kitchen",
    ]
    # renamed to something off limits since the request was stored
    house_ha.states = [
        state("light.kitchen", "on", "Garage light") if s["entity_id"] == "light.kitchen" else s
        for s in house_ha.states
    ]
    assert (
        ha_write.recheck(CallSpec("light", "turn_off", ("light.kitchen",), {})).reason
        == "off_limits"
    )
    # added to the admin's list since
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset({"light.hallway"}))
    assert (
        ha_write.recheck(CallSpec("light", "turn_off", ("light.hallway",), {})).reason
        == "off_limits"
    )
    # gone
    assert (
        ha_write.recheck(CallSpec("light", "turn_off", ("light.nowhere",), {})).reason
        == "unknown_entity"
    )
    assert house_ha.posts == []


def test_a_group_with_an_off_limits_member_is_refused_before_any_post(house_ha):
    r = ha_write.act("bad group", "turn_off")
    assert not r.ok and r.refusal.reason == "off_limits"
    assert house_ha.posts == []
    assert ha_write.act("all lights", "turn_off").ok
    assert house_ha.calls[-1][2] == {"entity_id": ["light.group_all"]}


def test_the_admin_list_is_read_fail_closed(monkeypatch):
    import settings_store

    import config

    class Store:
        def fetch_one(self, q, p=None):
            raise RuntimeError("db down")

    monkeypatch.setattr(config, "get_metadata_store", lambda: Store())
    with pytest.raises(ha_write.HouseReadError):
        ha_write.admin_off_limits_ids()
    monkeypatch.setattr(settings_store, "get_setting", lambda k, s: '[" Switch.Freezer "]')
    assert ha_write.admin_off_limits_ids() == frozenset({"switch.freezer"})  # case and spaces
    for bad in ('["switch.freezer","BAD ID"]', '["switch.freezer", 7]', json.dumps(["a.b"] * 201)):
        monkeypatch.setattr(settings_store, "get_setting", lambda k, s, bad=bad: bad)
        with pytest.raises(ha_write.HouseReadError):  # a typo must not read as "protected"
            ha_write.admin_off_limits_ids()
    monkeypatch.setattr(settings_store, "get_setting", lambda k, s: '{"not": "a list"}')
    with pytest.raises(ha_write.HouseReadError):
        ha_write.admin_off_limits_ids()
    monkeypatch.setattr(settings_store, "get_setting", lambda k, s: None)
    assert ha_write.admin_off_limits_ids() == frozenset()


def test_a_repr_never_shows_the_token(house_ha):
    conn = connection.HomeAssistantConnection(fakes.HA_URL, fakes.TOKEN)
    assert fakes.TOKEN not in repr(HAWriter(conn))


# -- static tripwires (S1–S3) ---------------------------------------------------------------


def _strings_and_calls(path: Path):
    tree = ast.parse(path.read_text())
    consts = {
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }
    attrs = {
        n.func.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }
    return consts, attrs


def test_s1_the_read_client_stays_get_only():
    consts, attrs = _strings_and_calls(ROOT / "services/house/ha_client.py")
    assert not ({"POST", "PUT", "DELETE", "PATCH"} & consts)
    assert not ({"post", "put", "delete", "patch"} & attrs)


def test_s2_only_the_writer_builds_a_services_url():
    hits = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if rel.parts[0] == "tests" or "locks-bundled" in rel.parts:
            continue
        if "/api/services/" in path.read_text():
            hits.append(str(rel))
    assert hits == ["services/house/ha_write.py"]


def test_s3_the_writer_never_names_a_widening_key():
    tree = ast.parse((ROOT / "services/house/ha_write.py").read_text())
    keys = {
        k.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Dict)
        for k in n.keys
        if isinstance(k, ast.Constant) and isinstance(k.value, str)
    }
    assert not ({"code", "area_id", "device_id", "floor_id", "label_id"} & keys)


def test_a_room_is_not_crowded_out_by_five_same_named_lights_elsewhere(house_ha, monkeypatch):
    many = [state(f"light.room{i}_ceiling", "off", f"Room{i} ceiling light") for i in range(7)]
    many.append(state("light.kitchen_ceiling", "off", "Kitchen ceiling light"))
    fake = fakes.FakeHA(states=many)
    fakes.connect(monkeypatch, ha=fake)
    monkeypatch.setattr(HAWriter, "default_transport", httpx.MockTransport(fake))
    reg = registry_mod.Registry("full", {"k": "Kitchen"}, {"light.kitchen_ceiling": "k"})
    use_registry(monkeypatch, reg)
    for kwargs in ({"room": "kitchen"}, {"area_hint": "k"}):
        r = ha_write.act("ceiling light", "turn_off", **kwargs)
        assert r.ok and r.entity_ids == ("light.kitchen_ceiling",), kwargs


def test_a_2xx_whose_body_stream_breaks_still_counts_as_done(house_ha, monkeypatch):
    class Breaking(httpx.SyncByteStream):
        def __iter__(self):
            raise httpx.ReadTimeout("secret")
            yield b""

    monkeypatch.setattr(
        HAWriter,
        "default_transport",
        httpx.MockTransport(
            lambda req: (
                httpx.Response(200, stream=Breaking()) if req.method == "POST" else house_ha(req)
            )
        ),
    )
    r = ha_write.act("kitchen light", "turn_off")
    assert r.ok and r.outcome.changed is None


def test_group_reads_stop_at_the_cap_and_the_group_is_refused(house_ha, monkeypatch):
    members = [f"light.m{i}" for i in range(21)]
    states = [state("light.big", "on", "Big", entity_id=members)] + [
        state(m, "on", m) for m in members
    ]
    fake = fakes.FakeHA(states=states)
    fakes.connect(monkeypatch, ha=fake)
    monkeypatch.setattr(HAWriter, "default_transport", httpx.MockTransport(fake))
    r = ha_write.act("big", "turn_off")
    assert not r.ok and r.refusal.reason == "group_unreadable" and fake.posts == []
    assert len([q for q in fake.requests if q.url.path.startswith("/api/states/light")]) <= (
        ha_write.MAX_FACT_READS + 1
    )


def test_w14_a_light_named_by_its_room_is_still_the_room_light(house_ha):
    """The fixture house names its lights "Kitchen", "Hallway": speech says "the kitchen light"."""
    result = ha_write.act("the study light", "turn_on")
    assert result.ok and result.entity_ids == ("light.study",)
    assert json.loads(house_ha.posts[0].content) == {"entity_id": ["light.study"]}


def test_w14b_the_kind_word_does_not_cross_domains(house_ha):
    """ "study fan" must not become the study light: the fallback stays in the action's domains."""
    result = ha_write.act("study fan", "turn_on")
    assert (
        not result.ok and result.refusal is not None and result.refusal.reason == "unknown_entity"
    )
    assert house_ha.posts == []


def test_w14c_only_the_kind_word_in_a_known_room_is_that_rooms_device(house_ha, monkeypatch):
    reg = registry_mod.Registry("full", {"s": "Study"}, {"light.study": "s"})
    use_registry(monkeypatch, reg)
    result = ha_write.act("the lamp", "turn_off", area_hint="s")
    assert result.ok and result.entity_ids == ("light.study",)


def _bare_writer() -> HAWriter:
    return HAWriter(connection.HomeAssistantConnection(fakes.HA_URL, fakes.TOKEN))


def test_a_post_with_under_a_second_left_is_never_sent(house_ha):
    with pytest.raises(HouseWriteError) as exc:
        _bare_writer()._post(
            "light", "turn_off", {"entity_id": ["light.kitchen"]}, deadline=time.monotonic() + 0.2
        )
    assert exc.value.code == "timeout"
    assert house_ha.posts == []


def test_a_post_with_time_left_is_sent_and_its_read_wait_is_cut_to_the_deadline(
    house_ha, monkeypatch
):
    seen = []
    real = house_ha.__call__

    def handler(request):
        if request.method == "POST":
            seen.append(request.extensions["timeout"]["read"])
        return real(request)

    monkeypatch.setattr(HAWriter, "default_transport", httpx.MockTransport(handler))
    out = _bare_writer()._post(
        "light", "turn_off", {"entity_id": ["light.kitchen"]}, deadline=time.monotonic() + 2.0
    )
    assert out.status == 200
    assert len(seen) == 1 and 0.5 <= seen[0] <= 2.0
