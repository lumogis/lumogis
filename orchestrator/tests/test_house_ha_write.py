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
from services.house import steps
from services.house import targets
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


def failure_code(entity="kitchen light", action="turn_off", **kw):
    """The fixed code of a command whose post fails."""
    checked = ha_write.prepare(entity, action, **kw).work.checked
    error = ha_write.run_calls(checked).error
    assert str(error) == error.code  # no URL, no token, no upstream text
    return error.code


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
    assert result.words.count("light.") == 5 == len(result.choices)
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
    result = ha_write.act("kitchen light", "turn_off")
    assert not result.ok and result.failed == ("light.kitchen",) and not result.unsure
    assert result.words == "light.kitchen didn't work."
    assert failure_code() == code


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
    result = ha_write.act("kitchen light", "turn_off")
    assert not result.ok and result.unsure == ("light.kitchen",) and not result.failed
    assert result.words == "I'm not sure about light.kitchen."
    assert failure_code() == "timeout"
    monkeypatch.setattr(
        HAWriter, "default_transport", httpx.MockTransport(make(httpx.ConnectError("secret")))
    )
    assert ha_write.act("kitchen light", "turn_off").failed == ("light.kitchen",)
    assert failure_code() == "unreachable"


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
    assert ha_write.act("light.group_all", "turn_off").ok
    assert house_ha.calls[-1][2] == {"entity_id": ["light.group_all"]}
    # "all lights" is only kind words: no helper group of that name stands for them.
    assert ha_write.act("all lights", "turn_off").words.startswith("which one:")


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


def test_a_room_called_den_narrows_a_command(house_ha, monkeypatch):
    reg = registry_mod.Registry("full", {"d": "Den"}, {"light.study": "d"})
    use_registry(monkeypatch, reg)
    assert ha_write.act("light", "turn_off", room="den").entity_ids == ("light.study",)


# -- several devices (LUM-1214) ---------------------------------------------------------------

OFFICE = registry_mod.Registry(
    "full",
    {"o": "Office"},
    {e: "o" for e in ("light.desk", "light.ceiling", "switch.freezer", "climate.office")},
)


def office(monkeypatch, *states, **kw):
    """A house with these states behind the client and the writer, all in the Office."""
    fake = fakes.FakeHA(states=list(states), **kw)
    fakes.connect(monkeypatch, ha=fake)
    monkeypatch.setattr(HAWriter, "default_transport", httpx.MockTransport(fake))
    ids = [s["entity_id"] for s in states]
    use_registry(monkeypatch, registry_mod.Registry("full", {"o": "Office"}, {e: "o" for e in ids}))
    return fake


def lamp(eid, name, state_="on", pct=None, **kw):
    if pct is not None:
        kw["brightness"] = round(pct * 255 / 100)
    return state(eid, state_, name, **kw)


def lights(**kw):
    return (lamp("light.desk", "Desk lamp", **kw), lamp("light.ceiling", "Ceiling light", **kw))


def test_two_lights_are_one_post(house_ha, monkeypatch):
    fake = office(monkeypatch, *lights())
    r = ha_write.act("the lights", "turn_off", area_hint="o")
    assert fake.calls == [("light", "turn_off", {"entity_id": ["light.ceiling", "light.desk"]})]
    assert r.words == "Done: turned off light.ceiling, light.desk."
    assert r.ok and r.done == r.entity_ids == r.picked == ("light.ceiling", "light.desk")
    assert r.names == {"light.ceiling": "Ceiling light", "light.desk": "Desk lamp"}


def test_one_value_is_one_post_and_two_values_are_two(house_ha, monkeypatch):
    fake = office(monkeypatch, *lights(pct=60))
    r = ha_write.act("the lights", "dimmer", area_hint="o")
    assert r.words == "Done: set the brightness of light.ceiling, light.desk to 35 percent."
    assert len(fake.calls) == 1
    fake = office(
        monkeypatch, lamp("light.desk", "Desk lamp", pct=80), lamp("light.ceiling", "C", pct=60)
    )
    connection.clear_cache()
    r = ha_write.act("the lights", "dimmer", area_hint="o")
    assert sorted((c[2]["entity_id"][0], c[2]["brightness_pct"]) for c in fake.calls) == [
        ("light.ceiling", 35),
        ("light.desk", 55),
    ]
    assert "light.ceiling to 35 percent" in r.words and "light.desk to 55 percent" in r.words


def test_off_limits_one_is_left_out_and_the_other_switched(house_ha, monkeypatch):
    fake = office(monkeypatch, *lights())
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset({"light.desk"}))
    r = ha_write.act("the lights", "turn_off", area_hint="o")
    assert fake.calls == [("light", "turn_off", {"entity_id": ["light.ceiling"]})]
    assert r.words == "Done: turned off light.ceiling. I'm not allowed to operate light.desk."
    assert r.left_out == (ha_write.LeftOut("light.desk", "off_limits"),)
    assert r.picked == ("light.ceiling", "light.desk")


def test_an_offline_one_is_left_out(house_ha, monkeypatch):
    fake = office(
        monkeypatch,
        lamp("light.desk", "Desk lamp", "unavailable"),
        lamp("light.ceiling", "Ceiling light"),
    )
    r = ha_write.act("the lights", "turn_off", area_hint="o")
    assert r.words == "Done: turned off light.ceiling. light.desk is offline."
    assert len(fake.posts) == 1
    r = ha_write.act("desk lamp", "turn_off", area_hint="o")
    assert r.refusal.reason == "offline" and r.words == "That device is offline."
    assert len(fake.posts) == 1


def test_one_off_limits_device_is_refused_in_todays_words(house_ha, monkeypatch):
    fake = office(monkeypatch, *lights())
    monkeypatch.setattr(
        ha_write, "admin_off_limits_ids", lambda: frozenset({"light.desk", "light.ceiling"})
    )
    r = ha_write.act("the lights", "dimmer", area_hint="o")
    assert r.refusal.reason == "off_limits" and r.words == "I'm not allowed to operate that."
    assert fake.posts == []


@pytest.mark.parametrize(
    "state_,pct,action,reason,words",
    [
        ("off", None, "dimmer", "is_off", "That's off already."),
        ("on", 100, "brighter", "at_limit", "That's as far as it goes."),
        ("on", None, "brighter", "no_level", "I can't tell how it's set right now."),
    ],
)
def test_nothing_to_step(house_ha, monkeypatch, state_, pct, action, reason, words):
    fake = office(monkeypatch, *lights(state_=state_, pct=pct))
    r = ha_write.act("the lights", action, area_hint="o")
    assert (r.refusal.reason, r.words, fake.posts) == (reason, words, [])
    assert r.picked == ("light.ceiling", "light.desk")  # remembered all the same


def test_a_dark_one_stays_dark_and_is_not_mentioned(house_ha, monkeypatch):
    fake = office(
        monkeypatch, lamp("light.desk", "Desk lamp", pct=80), lamp("light.ceiling", "C", "off")
    )
    r = ha_write.act("the lights", "dimmer", area_hint="o")
    assert r.words == "Done: set the brightness of light.desk to 55 percent."
    assert r.left_out == () and len(fake.posts) == 1


def test_brighter_with_all_off_turns_them_on(house_ha, monkeypatch):
    fake = office(monkeypatch, *lights(state_="off"))
    assert ha_write.act("the lights", "brighter", area_hint="o").ok
    assert fake.calls == [("light", "turn_on", {"entity_id": ["light.ceiling", "light.desk"]})]


def test_warmer_reads_the_unit_and_the_devices_limits(house_ha, monkeypatch):
    fake = office(
        monkeypatch,
        state("climate.office", "heat", "Thermostat", temperature=68, max_temp=69),
        temperature_unit="°F",
    )
    connection.clear_cache()
    assert ha_write.act("thermostat", "warmer", area_hint="o").ok
    assert fake.calls[-1][2] == {"entity_id": ["climate.office"], "temperature": 69}


def test_a_volume_step_is_sent_as_a_level(house_ha, monkeypatch):
    fake = office(monkeypatch, state("media_player.tv", "playing", "TV", volume_level=0.3))
    r = ha_write.act("tv", "louder", area_hint="o")
    assert fake.calls[-1][2] == {"entity_id": ["media_player.tv"], "volume_level": 0.4}
    assert r.words == "Done: set the volume of media_player.tv to 40 percent."


def test_a_step_on_a_group_reaches_only_its_lit_members(house_ha, monkeypatch):
    fake = office(
        monkeypatch,
        lamp("light.group", "Office lights", entity_id=["light.desk", "light.ceiling"]),
        lamp("light.desk", "Desk lamp", pct=80),
        lamp("light.ceiling", "Ceiling light", "off"),
    )
    r = ha_write.act("office lights", "dimmer")
    assert fake.calls == [("light", "turn_on", {"entity_id": ["light.desk"], "brightness_pct": 55})]
    assert r.done == ("light.desk",)
    ha_write.act("office lights", "turn_off")
    assert fake.calls[-1][2] == {"entity_id": ["light.group"]}


def many(n):
    return [lamp(f"light.l{i:02}", f"L{i}") for i in range(n)]


def test_more_than_four_are_counted_and_twenty_one_refused(house_ha, monkeypatch):
    fake = office(monkeypatch, *many(8))
    assert ha_write.act("lights", "turn_off", area_hint="o").words == "Done: turned off 8 devices."
    fake = office(monkeypatch, *many(21))
    connection.clear_cache()
    r = ha_write.act("lights", "turn_off", area_hint="o")
    assert r.refusal.reason == "too_many"
    assert r.words == "That's too many devices at once. Name a room."
    assert fake.posts == []


def test_a_group_of_twenty_one_dark_or_lit_is_still_refused(house_ha, monkeypatch):
    members = many(11)
    groups = [
        lamp("light.g1", "One", entity_id=[f"light.l{i:02}" for i in range(11)]),
        lamp("light.g2", "Two", entity_id=[f"light.m{i:02}" for i in range(10)]),
    ]
    more = [lamp(f"light.m{i:02}", f"M{i}") for i in range(10)]
    states = [*groups, *members, *more]
    for s in states:
        s["attributes"]["brightness"] = 200
    fake = office(monkeypatch, *states)
    r = ha_write.act("light.g1 and light.g2", "dimmer")
    assert r.refusal.reason == "too_many" and fake.posts == []


def test_a_failed_joint_post_is_split_and_names_the_failed_one(house_ha, monkeypatch):
    fake = office(monkeypatch, *lights(), post_fail={"light.desk": 400})
    r = ha_write.act("the lights", "turn_off", area_hint="o")
    assert [json.loads(p.content)["entity_id"] for p in fake.posts] == [
        ["light.ceiling", "light.desk"],
        ["light.ceiling"],
        ["light.desk"],
    ]
    assert r.words == "Done: turned off light.ceiling. light.desk didn't work."
    assert (r.done, r.failed, r.unsure) == (("light.ceiling",), ("light.desk",), ())


def test_when_every_device_fails_the_result_names_them(house_ha, monkeypatch):
    office(monkeypatch, *lights(), post_fail={"light.desk": 400, "light.ceiling": 400})
    r = ha_write.act("the lights", "turn_off", area_hint="o")
    assert not r.ok and r.failed == ("light.ceiling", "light.desk") == r.picked
    assert r.words == "light.ceiling, light.desk didn't work."
    assert [c.service for c in r.calls] == ["turn_off"]
    assert failure_code("the lights", area_hint="o") == "rejected"


def test_a_timeout_is_not_repeated(house_ha, monkeypatch):
    fake = office(monkeypatch, *lights(), post_fail={"light.desk": httpx.ReadTimeout("x")})
    r = ha_write.act("the lights", "turn_off", area_hint="o")
    assert not r.ok and r.unsure == ("light.ceiling", "light.desk") and len(fake.posts) == 1
    assert r.words == "I'm not sure about light.ceiling, light.desk."


def test_a_timeout_is_the_error_to_tell_whatever_failed_before_it(house_ha, monkeypatch):
    fail = {"light.desk": 400, "light.ceiling": httpx.ReadTimeout("x")}
    _, checked = checked_two(monkeypatch, post_fail=fail)
    ran = ha_write.run_calls(checked)
    assert (ran.failed, ran.unsure) == (("light.desk",), ("light.ceiling",))
    assert ran.error.code == "timeout"  # "it may have been done" wins over "rejected"


def test_one_unsure_and_one_done(house_ha, monkeypatch):
    fake = office(
        monkeypatch,
        lamp("light.desk", "Desk lamp", pct=80),
        lamp("light.ceiling", "Ceiling light", pct=60),
        post_fail={"light.desk": httpx.ReadTimeout("x")},
    )
    r = ha_write.act("the lights", "dimmer", area_hint="o")
    assert r.words.endswith("I'm not sure about light.desk.") and r.unsure == ("light.desk",)
    assert len(fake.posts) == 2


def test_a_refused_token_ends_the_command(house_ha, monkeypatch):
    fake = office(
        monkeypatch,
        lamp("light.desk", "Desk lamp", pct=80),
        lamp("light.ceiling", "Ceiling light", pct=60),
        post_fail={"light.desk": 401, "light.ceiling": 401},
    )
    r = ha_write.act("the lights", "dimmer", area_hint="o")
    assert r.failed == ("light.ceiling", "light.desk") and len(fake.posts) == 1
    assert failure_code("the lights", "dimmer", area_hint="o") == "auth"


def checked_two(monkeypatch, **kw):
    fake = office(monkeypatch, *lights(pct=80), **kw)
    specs = [
        CallSpec("light", "turn_off", ("light.desk",), {}),
        CallSpec("light", "turn_off", ("light.ceiling",), {}),
    ]
    checked = ha_write.recheck_all(specs).checked
    assert len(checked) == 2 and fake.posts == []
    return fake, checked


def test_recheck_all_and_run_calls(house_ha, monkeypatch):
    fake, checked = checked_two(monkeypatch)
    ran = ha_write.run_calls(checked)
    assert ran.done == ("light.desk", "light.ceiling") and ran.error is None
    assert len(fake.posts) == 2
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset({"light.ceiling"}))
    specs = [c.spec for c in checked]
    assert ha_write.recheck_all(specs).reason == "off_limits"
    assert ha_write.recheck_all([]).reason == "target_not_allowed"
    with pytest.raises(TypeError):
        ha_write.run_calls(specs)


def test_the_deadline_is_looked_at_before_every_post(house_ha, monkeypatch):
    fake, checked = checked_two(monkeypatch)
    now = [time.monotonic()]
    monkeypatch.setattr(ha_write.time, "monotonic", lambda: now[0])
    real = HAWriter.post_service

    def slow(self, call, *, deadline=None):
        out = real(self, call, deadline=deadline)
        now[0] += 4.5
        return out

    monkeypatch.setattr(HAWriter, "post_service", slow)
    ran = ha_write.run_calls(checked, deadline=now[0] + 5)
    assert ran.done == ("light.desk",) and ran.failed == ("light.ceiling",)
    assert ran.error.code == "timeout" and len(fake.posts) == 1


def test_under_two_seconds_nobody_is_retried_alone(house_ha, monkeypatch):
    fake = office(monkeypatch, *lights(), post_fail={"light.desk": 400})
    checked = ha_write.prepare("the lights", "turn_off", area_hint="o").checked
    ran = ha_write.run_calls([checked], deadline=time.monotonic() + 1.5)
    assert ran.failed == ("light.ceiling", "light.desk") and len(fake.posts) == 1


def test_prepare_with_several_calls(house_ha, monkeypatch):
    office(monkeypatch, lamp("light.desk", "Desk lamp", pct=80), lamp("light.ceiling", "C", pct=60))
    p = ha_write.prepare("the lights", "dimmer", area_hint="o")
    assert p.checked is None and p.refusal is None and len(p.work.checked) == 2
    assert p.words == (
        "set the brightness of light.ceiling to 35 percent, light.desk to 55 percent"
    )


def test_every_call_is_checked_again_with_the_value_it_sends(house_ha, monkeypatch):
    fake = office(monkeypatch, *lights(pct=60))
    real = ha_write.steps.values

    def wrong(*args):
        return {i: (a, 150) for i, (a, _) in real(*args).items()}

    monkeypatch.setattr(ha_write.steps, "values", wrong)
    r = ha_write.act("the lights", "dimmer", area_hint="o")
    assert r.refusal.reason == "data_not_allowed" and fake.posts == []


def test_the_words_name_at_most_four():
    left = [ha_write.LeftOut(f"light.l{i}", "off_limits") for i in range(6)]
    left.append(ha_write.LeftOut(None, "unknown_entity"))
    assert ha_write.left_out_words(left) == (
        "I'm not allowed to operate light.l0, light.l1, light.l2, light.l3 and 2 more. "
        "I couldn't find one of them."
    )


def test_a_part_that_was_not_found_is_said(house_ha, monkeypatch):
    office(monkeypatch, *lights())
    r = ha_write.act("desk lamp and the unicorn", "turn_off", area_hint="o")
    assert r.words == "Done: turned off light.desk. I couldn't find one of them."
    assert r.left_out == (ha_write.LeftOut(None, "unknown_entity"),)


def test_levels_are_only_finite_numbers(house_ha, monkeypatch):
    from services.house.ha_client import HAClient

    office(
        monkeypatch,
        state(
            "light.desk",
            "on",
            "D",
            brightness=128,
            volume_level=True,
            temperature="20",
            percentage=None,
            min_temp=10**400,
            max_temp=30,
        ),
    )
    conn = connection.HomeAssistantConnection(fakes.HA_URL, fakes.TOKEN)
    assert HAClient(conn).entity_detail("light.desk").levels == {
        "brightness": 50.0,
        "max_temp": 30.0,
    }


def test_which_one_offers_five_and_says_there_are_more(house_ha, monkeypatch):
    office(monkeypatch, *many(7))
    r = ha_write.act("the light", "turn_off", area_hint="o")
    assert r.words == "which one: " + ", ".join(f"light.l{i:02}" for i in range(5)) + " and more"
    assert r.choices == tuple(f"light.l{i:02}" for i in range(5))


# -- an approval of a step (C24) ------------------------------------------------------------


def stored_step(monkeypatch, action, before, after, value=None):
    """The calls a step came to in the house *before*, re-checked in the house *after*."""
    office(monkeypatch, *before)
    work = ha_write.prepare(
        "the fan" if before[0]["entity_id"].startswith("fan.") else "the lights",
        action,
        value,
        area_hint="o",
    ).work
    fake = office(monkeypatch, *after)
    specs = [c.spec for c in work.checked]
    return fake, specs, ha_write.recheck_all(specs, step=action in steps.RELATIVE)


def desk(state_="on", pct=None):
    return lamp("light.desk", "Desk lamp", state_, pct)


def ceiling(state_="on", pct=None):
    return lamp("light.ceiling", "Ceiling light", state_, pct)


@pytest.mark.parametrize("action", ["dimmer", "brighter"])
def test_a_step_leaves_out_a_light_switched_off_since(house_ha, monkeypatch, action):
    fake, specs, got = stored_step(
        monkeypatch,
        action,
        (desk(pct=80), ceiling(pct=80)),
        (desk("off"), ceiling(pct=80)),
    )
    assert [c.entity_ids for c in got.checked] == [("light.ceiling",)]
    assert isinstance(got.checked[0], CheckedCall) and got.checked[0].data == specs[0].data
    assert got.left_out == (ha_write.LeftOut("light.desk", "is_off"),) and fake.posts == []
    assert ha_write.left_out_words(got.left_out) == "light.desk is off already."


def test_a_step_with_everything_off_since_is_is_off(house_ha, monkeypatch):
    fake, _, got = stored_step(monkeypatch, "dimmer", (desk(pct=80),), (desk("off"),))
    assert got.reason == "is_off" and fake.posts == []


def test_brighter_that_switched_on_still_does(house_ha, monkeypatch):
    _, _, got = stored_step(monkeypatch, "brighter", (desk("off"),), (desk("off"),))
    assert [(c.service, dict(c.data)) for c in got.checked] == [("turn_on", {})]
    assert got.left_out == ()


def test_a_value_the_person_said_is_sent_to_a_lamp_that_is_off(house_ha, monkeypatch):
    _, _, got = stored_step(
        monkeypatch, "set_brightness", (desk(pct=80),), (desk("off"),), value=20
    )
    assert [dict(c.data) for c in got.checked] == [{"brightness_pct": 20}]


def test_a_fan_slowed_and_switched_off_since_stays_off(house_ha, monkeypatch):
    def fan(state_):
        return state("fan.desk", state_, "Desk fan", percentage=75)

    _, specs, got = stored_step(monkeypatch, "fan_slower", (fan("on"),), (fan("off"),))
    assert specs[0].service == "set_percentage" and got.reason == "is_off"


def test_a_device_off_limits_by_now_refuses_all_though_it_is_off(house_ha, monkeypatch):
    office(monkeypatch, desk(pct=80), ceiling(pct=80))
    specs = [c.spec for c in ha_write.prepare("the lights", "dimmer", area_hint="o").work.checked]
    office(monkeypatch, desk("off"), ceiling(pct=80))
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset({"light.desk"}))
    assert ha_write.recheck_all(specs, step=True).reason == "off_limits"


# -- a name in the person's sentence settles "which one" (C28) ------------------------------

SENTENCE = "It's too dark in here, set the office lights to 100%"
MEMBERS = ("light.one", "light.two")


def grouped(monkeypatch, *more, members=("Office light 1", "Office light 2")):
    return office(
        monkeypatch,
        lamp("light.group", "Office lights", pct=50, entity_id=list(MEMBERS)),
        *(lamp(i, n, pct=50) for i, n in zip(MEMBERS, members)),
        lamp("light.desk", "Desk lamp", pct=50),
        *more,
    )


def told(entity="light", action="set_brightness", utterance=SENTENCE, **kw):
    value = 100 if action == "set_brightness" else None
    kw.setdefault("area_hint", "o")
    return ha_write.act(entity, action, value, utterance=utterance, **kw)


@pytest.mark.parametrize("members", [("Office light 1", "Office light 2"), ("Left", "Right")])
@pytest.mark.parametrize(
    "entity,kw",
    [("light", {}), ("office light", {}), ("light", {"room": "office"})],
)
@pytest.mark.parametrize("action", ["set_brightness", "turn_on", "dimmer"])
def test_the_group_named_in_the_sentence_is_taken(
    house_ha, monkeypatch, members, entity, kw, action
):
    grouped(monkeypatch, members=members)
    said = "turn on the office lights" if action == "turn_on" else SENTENCE
    r = told(entity, action, said, **kw)
    assert r.ok and r.choices == ()
    assert r.done == (MEMBERS if action == "dimmer" else ("light.group",))


def test_only_the_room_passed_on_is_settled_by_the_sentence_too(house_ha, monkeypatch):
    grouped(monkeypatch)
    done = told("office", "turn_on", utterance="turn on the office lights").done
    assert done == ("light.group",)
    assert told("office", "turn_on", utterance="turn on the office").refusal.reason == "say_which"


def test_prepare_takes_it_too_and_without_the_sentence_it_asks(house_ha, monkeypatch):
    fake = grouped(monkeypatch)
    ready = ha_write.prepare("light", "dimmer", area_hint="o", utterance=SENTENCE)
    assert ready.checked.entity_ids == MEMBERS
    assert told(utterance="").choices and fake.posts == []


@pytest.mark.parametrize(
    "utterance",
    [
        "set the office light to 100%",
        "set the light to 100%",
        "turn on a light but not the office lights",
        "all lights except the office lights",
        "set the office lights and the desk lamp to 100%",
    ],
)
def test_the_sentence_does_not_settle_it(house_ha, monkeypatch, utterance):
    fake = grouped(monkeypatch)
    r = told(utterance=utterance)
    assert r.choices and fake.posts == []


@pytest.mark.parametrize(
    "entity,kw",
    [
        ("desk lamp", {}),  # a word that isn't in the name
        ("light", {"room": "kitchen"}),  # not the device's room
        # the model answers its own "which one" of this turn
        ("light", {"recent": targets.Recent(("light.group", "light.desk"), "asked")}),
    ],
)
def test_the_first_question_stands(house_ha, monkeypatch, entity, kw):
    cooks = ("light.cook", "light.sink")
    fake = grouped(monkeypatch, lamp("light.desk2", "Desk lamp"), *(lamp(i, i) for i in cooks))
    placed = {i: "o" for i in ("light.group", "light.desk", "light.desk2", *MEMBERS)}
    areas = {"o": "Office", "k": "Kitchen"}
    use_registry(
        monkeypatch, registry_mod.Registry("full", areas, placed | {i: "k" for i in cooks})
    )
    plain = told(entity, utterance="", **kw)
    r = told(entity, **kw)
    assert r.choices and (r.words, r.choices, fake.posts) == (plain.words, plain.choices, [])


def test_two_devices_with_the_name_still_ask(house_ha, monkeypatch):
    fake = grouped(monkeypatch, lamp("light.other", "Office lights"))
    assert told().choices and fake.posts == []


def test_a_named_device_that_cannot_do_it_is_not_taken(house_ha, monkeypatch):
    fake = office(
        monkeypatch, state("switch.office", "off", "Office lights"), *lights(), lamp("light.c", "C")
    )
    assert told().choices and fake.posts == []


def test_an_off_limits_device_named_in_full_is_still_refused(house_ha, monkeypatch):
    fake = grouped(monkeypatch)
    monkeypatch.setattr(ha_write, "admin_off_limits_ids", lambda: frozenset({"light.group"}))
    r = told()
    assert r.refusal.reason == "off_limits" and fake.posts == []


def test_the_longest_name_in_the_sentence_wins(house_ha, monkeypatch):
    grouped(monkeypatch, lamp("light.back", "Back office lights", pct=50))
    assert told(utterance="set the back office lights to 100%").done == ("light.back",)


def placed_or_not(monkeypatch, placed):
    """The Office lights group, in the office or in no room, a kitchen beside it, and plugs."""
    cooks = ("light.cook", "light.sink")
    plugs = ("switch.freezer", "switch.desk")
    fake = grouped(
        monkeypatch,
        *(lamp(i, i) for i in cooks),
        *(state(i, "on", f"{i.split('.')[1].title()} plug") for i in plugs),
    )
    rooms_of = {i: "o" for i in ("light.desk", *MEMBERS, *plugs)} | {i: "k" for i in cooks}
    if placed:
        rooms_of["light.group"] = "o"
    areas = {"o": "Office", "k": "Kitchen"}
    use_registry(monkeypatch, registry_mod.Registry("full", areas, rooms_of))
    return fake


@pytest.mark.parametrize("placed", [True, False])
@pytest.mark.parametrize(
    "utterance,entity,action",
    [
        ("turn off the office lights and turn on the one in here", "light", "turn_on"),
        ("turn off the one in here, don't touch the office lights", "light", "turn_off"),
        ("don't turn off the office lights", "light", "turn_off"),
        ("turn on the lamp instead of the office lights", "light", "turn_on"),
        ("if the office lights are on, turn on the lamp", "light", "turn_on"),
        ("the office lights are too bright, turn on the lamp in here", "light", "turn_on"),
        ("the office lights are fine, make it brighter in here", "light", "brighter"),
        ("turn on one of the office lights", "light", "turn_on"),
        ("turn off everything besides the office lights", "light", "turn_off"),
        ("turn on the office lights and the fan", "office", "turn_on"),
        ("turn on the main office lights", "light", "turn_on"),
        ("set the back office lights to 100%", "light", "set_brightness"),
        ("the office lights are off, turn on the light", "light", "turn_on"),
        ("never turn off the freezer plug", "plug", "turn_off"),
        ("turn off the other one, the freezer plug stays on", "plug", "turn_off"),
        # a second command made of small words only
        ("turn off the office lights, make it brighter in here", "light", "brighter"),
        ("turn the office lights off, turn it on in here", "light", "turn_on"),
        ("office lights off, on in here", "light", "turn_on"),
        ("mach die office lights aus, mach die hier an", "light", "turn_on"),
        ("office lights aus, hier heller", "light", "brighter"),
        ("it's too dark in here, the office lights are fine", "light", "brighter"),
        ("Office lights aus, die an", "light", "turn_on"),
        ("it's too late to turn on the office lights", "light", "turn_on"),
        ("turn on the little office lights", "light", "turn_on"),
        ("is the freezer plug off", "plug", "turn_off"),
        ("turn on the office lights at 8", "light", "turn_on"),
        ("turn on office light 1, 2", "office light", "turn_on"),
    ],
)
def test_more_than_a_plain_command_asks(house_ha, monkeypatch, placed, utterance, entity, action):
    fake = placed_or_not(monkeypatch, placed)
    r = told(entity, action, utterance)
    assert (r.choices or r.refusal.reason == "say_which") and fake.posts == []
    if utterance == "the office lights are off, turn on the light":
        # A second call of the same turn, with a word the person said.
        own = targets.said_by_person("office", utterance)
        again = told("office", action, utterance, recent=targets.Recent(r.choices, "asked", own))
        assert not again.ok and fake.posts == []


@pytest.mark.parametrize("placed", [True, False])
@pytest.mark.parametrize(
    "utterance,entity,action,value,done",
    [
        (SENTENCE, "light", "set_brightness", 100, ("light.group",)),
        (
            "it's too bright now, set the office lights to 20 percent",
            "light",
            "set_brightness",
            20,
            ("light.group",),
        ),
        ("turn on the office lights please", "light", "turn_on", None, ("light.group",)),
        ("can you make the office lights a bit darker", "light", "dimmer", None, MEMBERS),
        ("okay Lumogis, turn the office lights off", "light", "turn_off", None, ("light.group",)),
        ("mach die Office lights an", "light", "turn_on", None, ("light.group",)),
        (
            "es ist zu dunkel hier drin, mach die Office lights heller",
            "light",
            "brighter",
            None,
            MEMBERS,
        ),
        (
            "hier ist es zu dunkel, mach die Office lights heller",
            "light",
            "brighter",
            None,
            MEMBERS,
        ),
        ("turn off the freezer plug", "plug", "turn_off", None, ("switch.freezer",)),
    ],
)
def test_a_plain_command_is_settled(
    house_ha, monkeypatch, placed, utterance, entity, action, value, done
):
    placed_or_not(monkeypatch, placed)
    r = ha_write.act(entity, action, value, area_hint="o", utterance=utterance)
    assert r.ok and r.done == done and r.choices == ()


def test_another_room_passed_by_the_model_asks(house_ha, monkeypatch):
    fake = placed_or_not(monkeypatch, False)
    r = told(utterance="set the office lights to 100%", room="kitchen")
    assert r.choices and fake.posts == []
