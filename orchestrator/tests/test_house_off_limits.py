# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The pure check that decides if a Home Assistant service call may be sent (LUM-907, U1–U25)."""

from __future__ import annotations

import pytest
from services.house import names
from services.house import off_limits as ol
from services.house.off_limits import CallSpec
from services.house.off_limits import CheckedCall
from services.house.off_limits import EntityFacts
from services.house.off_limits import Refusal


def facts(*specs) -> dict[str, EntityFacts]:
    out = {}
    for s in specs:
        if isinstance(s, EntityFacts):
            out[s.entity_id] = s
            continue
        eid, *rest = s
        name = rest[0] if rest else eid.split(".", 1)[1].replace("_", " ").title()
        dc = rest[1] if len(rest) > 1 else None
        out[eid] = EntityFacts(eid, eid.split(".", 1)[0], name, dc)
    return out


def run(domain, service, ids, data=None, fs=None, admin=frozenset(), unit="°C"):
    ids = tuple(ids)
    fs = fs if fs is not None else facts(*[(i,) for i in ids])
    return ol.check(CallSpec(domain, service, ids, data or {}), fs, admin, temperature_unit=unit)


def reason(result):
    assert isinstance(result, Refusal), result
    return result.reason


def test_u1_a_plain_allowed_call_is_accepted():
    r = run("light", "turn_on", ["light.kitchen"], {"brightness_pct": 40})
    assert isinstance(r, CheckedCall)
    assert r.data == {"brightness_pct": 40}
    assert r.entity_ids == ("light.kitchen",)


def test_u2_data_out_of_range_or_on_the_wrong_service():
    assert reason(run("light", "turn_on", ["light.kitchen"], {"brightness_pct": 150})) == (
        "data_not_allowed"
    )
    assert reason(run("switch", "turn_on", ["switch.coffee"], {"brightness_pct": 40})) == (
        "data_not_allowed"
    )


@pytest.mark.parametrize(
    "domain,service,eid",
    [
        ("lock", "unlock", "lock.front_door"),
        ("lock", "lock", "lock.front_door"),
        ("alarm_control_panel", "alarm_disarm", "alarm_control_panel.house_alarm"),
        ("light", "turn_off", "lock.front_door"),  # a lock named under another service
    ],
)
def test_u3_locks_and_alarms_are_off_limits_under_any_service(domain, service, eid):
    assert reason(run(domain, service, [eid], fs={})) == "off_limits"


def test_u4_word_rule_applies_to_actuators_and_garage_everywhere():
    for eid, name in (
        ("switch.garage_door_opener", "Garage door opener"),
        ("switch.front_door_strike", "Front door strike"),
        ("switch.alarm_siren", "Alarm siren"),
    ):
        assert reason(run("switch", "turn_on", [eid], fs=facts((eid, name)))) == "off_limits"
    assert isinstance(run("switch", "turn_off", ["switch.coffee"]), CheckedCall)
    assert isinstance(run("light", "turn_on", ["light.front_door"]), CheckedCall)
    assert reason(run("light", "turn_on", ["light.garage"])) == "off_limits"
    assert isinstance(run("switch", "turn_on", ["switch.doorbell_chime"]), CheckedCall)


@pytest.mark.parametrize(
    "device_class,off",
    [("garage", True), ("gate", True), ("door", True), ("blind", False), (None, False)],
)
def test_u5_cover_classes(device_class, off):
    r = run("cover", "open_cover", ["cover.x"], fs=facts(("cover.x", "Thing", device_class)))
    assert (reason(r) == "off_limits") if off else isinstance(r, CheckedCall)


def test_u6_the_admin_list_names_only_what_it_lists():
    admin = frozenset({"switch.freezer"})
    assert reason(run("switch", "turn_off", ["switch.freezer"], admin=admin)) == "off_limits"
    assert isinstance(run("switch", "turn_off", ["switch.coffee"], admin=admin), CheckedCall)


@pytest.mark.parametrize(
    "domain,service",
    [
        ("script", "turn_on"),
        ("scene", "turn_on"),
        ("automation", "trigger"),
        ("homeassistant", "turn_on"),
        ("input_boolean", "turn_on"),
        ("button", "press"),
        ("alarmo", "arm"),
    ],
)
def test_u7_everything_not_listed_is_refused(domain, service):
    assert reason(run(domain, service, [f"{domain}.x"])) == "service_not_allowed"


@pytest.mark.parametrize("key", ["area_id", "device_id", "floor_id", "label_id", "all"])
def test_u8_nothing_may_widen_the_target(key):
    assert reason(run("light", "turn_off", ["light.kitchen"], {key: "kitchen"})) == (
        "target_not_allowed"
    )
    assert reason(run("light", "turn_off", ["light.kitchen"], {"entity_id": "all"})) == (
        "target_not_allowed"
    )


def test_u9_a_code_key_is_never_allowed():
    assert reason(run("switch", "turn_on", ["switch.coffee"], {"code": "1234"})) == (
        "data_not_allowed"
    )


def test_u10_groups_are_expanded_and_every_member_checked():
    grp = EntityFacts(
        "light.group_downstairs", "light", "Downstairs", members=("light.kitchen", "light.hall")
    )
    ok = facts(grp, ("light.kitchen",), ("light.hall",))
    assert isinstance(run("light", "turn_off", ["light.group_downstairs"], fs=ok), CheckedCall)

    bad = facts(
        EntityFacts(
            "light.group_downstairs",
            "light",
            "Downstairs",
            members=("light.kitchen", "switch.garage_door_opener"),
        ),
        ("light.kitchen",),
        ("switch.garage_door_opener", "Garage door opener"),
    )
    assert reason(run("light", "turn_off", ["light.group_downstairs"], fs=bad)) == "off_limits"

    missing = facts(grp, ("light.kitchen",))
    assert reason(run("light", "turn_off", ["light.group_downstairs"], fs=missing)) == (
        "group_unreadable"
    )

    deep = facts(
        EntityFacts("light.g1", "light", "G1", members=("light.g2",)),
        EntityFacts("light.g2", "light", "G2", members=("light.g3",)),
        EntityFacts("light.g3", "light", "G3", members=("light.g4",)),
        EntityFacts("light.g4", "light", "G4", members=("light.kitchen",)),
        ("light.kitchen",),
    )
    assert reason(run("light", "turn_off", ["light.g1"], fs=deep)) == "group_unreadable"


def test_u10_a_group_over_twenty_members_is_unreadable():
    members = tuple(f"light.m{i}" for i in range(21))
    fs = facts(EntityFacts("light.big", "light", "Big", members=members), *[(m,) for m in members])
    assert reason(run("light", "turn_off", ["light.big"], fs=fs)) == "group_unreadable"


def test_u11_u21_target_count_and_shape():
    too_many = [f"light.l{i}" for i in range(21)]
    assert reason(run("light", "turn_off", too_many)) == "too_many"
    twenty_dupes = [f"light.l{i}" for i in range(20)] + ["light.l0"]
    r = run("light", "turn_off", twenty_dupes)
    assert isinstance(r, CheckedCall) and len(r.entity_ids) == 20
    for bad in (
        "Light.Kitchen",
        " light.kitchen",
        "light.kitchen.",
        "all",
        "light.a,light.b",
        "light.kitchen\n",
    ):
        assert reason(run("light", "turn_off", [bad], fs={})) == "target_not_allowed", bad
    assert reason(run("light", "turn_off", [], fs={})) == "target_not_allowed"
    r = run("light", "turn_off", ["light.kitchen", "light.kitchen"])
    assert isinstance(r, CheckedCall) and r.entity_ids == ("light.kitchen",)


def test_u12_an_entity_not_read_is_unknown():
    assert reason(run("light", "turn_off", ["light.kitchen"], fs={})) == "unknown_entity"


def test_u13_a_checked_call_cannot_be_built_by_hand():
    with pytest.raises(TypeError):
        CheckedCall("light", "turn_on", ("light.kitchen",), {}, _token=object())
    with pytest.raises(TypeError):
        CheckedCall("light", "turn_on", ("light.kitchen",), {})  # type: ignore[call-arg]


def test_u14_call_for_maps_actions():
    c = ol.call_for("set_brightness", ["light.kitchen"], 40)
    assert (c.domain, c.service, dict(c.data)) == ("light", "turn_on", {"brightness_pct": 40})
    assert reason(ol.call_for("open", ["lock.front_door"])) == "service_not_allowed"
    v = ol.call_for("set_volume", ["media_player.tv"], 30)
    assert (v.service, dict(v.data)) == ("volume_set", {"volume_level": 0.3})
    assert reason(ol.call_for("turn_on", ["light.a", "switch.b"])) == "service_not_allowed"
    assert reason(ol.call_for("set_brightness", ["light.kitchen"], None)) == "data_not_allowed"
    assert ol.call_for("turn_off", ["fan.a"]).service == "turn_off"
    assert reason(ol.call_for("turn_on", ["cover.blind"])) == "service_not_allowed"
    assert reason(ol.call_for("play", ["light.a"])) == "service_not_allowed"
    assert reason(ol.call_for("toggle", ["light.a"])) == "service_not_allowed"


def test_u15_has_word_unchanged_and_has_any_word_is_whole_token():
    assert names.has_word("Garage door opener", "switch.x")
    assert names.has_word("Thing", "switch.back_door")
    assert not names.has_word("Doorbell", "switch.doorbell")
    custom = frozenset({"lock"})
    assert names.has_any_word("Door lock", "switch.x", custom)
    assert not names.has_any_word("Clock", "switch.clock", custom)
    assert not names.has_any_word(
        "Haustür", "switch.x", frozenset({"haustur"})
    )  # no fold by default
    assert names.has_any_word("Haustür", "switch.x", frozenset({"haustur"}), fold_text=True)
    assert names.fold("Zoë") == "zoe"


@pytest.mark.parametrize(
    "eid,name,off",
    [
        ("switch.garagedoor", "Whatever", True),
        ("switch.x1", "GarageDoor", True),
        ("switch.frontdoor_relay", "Relay", True),
        ("cover.garagentor", "Tor", True),
        ("light.garagelight", "Lamp", True),
        ("switch.outdoor_lights", "Outdoor lights", False),
        ("switch.doorbell_chime", "Doorbell chime", False),
        ("switch.clock_radio", "Clock radio", False),
    ],
)
def test_u16_run_together_names(eid, name, off):
    domain = eid.split(".", 1)[0]
    svc = "open_cover" if domain == "cover" else "turn_on"
    r = run(domain, svc, [eid], fs=facts((eid, name)))
    assert (reason(r) == "off_limits") if off else isinstance(r, CheckedCall)


def test_u17_folded_non_ascii_names_and_the_pinned_residual():
    assert (
        reason(
            run("cover", "open_cover", ["cover.hof"], fs=facts(("cover.hof", "Garagentor (Hof)")))
        )
        == "off_limits"
    )
    assert (
        reason(run("switch", "turn_on", ["switch.t"], fs=facts(("switch.t", "Haustür Öffner"))))
        == "off_limits"
    )
    # the stated other-language residual: pinned so a change is deliberate
    assert isinstance(
        run("switch", "turn_on", ["switch.t"], fs=facts(("switch.t", "Haustür"))), CheckedCall
    )


def test_u18_area_rule_is_for_switch_and_cover_and_needs_a_known_area():
    relay = EntityFacts("switch.shelly1_ab12cd", "switch", "Relay 3", area_name="Garage")
    assert reason(run("switch", "turn_on", [relay.entity_id], fs=facts(relay))) == "off_limits"
    plain = EntityFacts("switch.shelly1_ab12cd", "switch", "Relay 3")
    assert isinstance(run("switch", "turn_on", [plain.entity_id], fs=facts(plain)), CheckedCall)
    lamp = EntityFacts("light.ceiling", "light", "Ceiling", area_name="Garage")
    assert isinstance(run("light", "turn_on", [lamp.entity_id], fs=facts(lamp)), CheckedCall)


def test_u19_device_name_counts():
    relay = EntityFacts("switch.relay", "switch", "Relay", device_name="Gate controller")
    assert reason(run("switch", "turn_on", [relay.entity_id], fs=facts(relay))) == "off_limits"


@pytest.mark.parametrize(
    "value,ok",
    [
        (True, False),
        (float("nan"), False),
        (float("inf"), False),
        ("40", False),
        (-0.0, False),
        (100.0000001, False),
        (1, True),
        (100, True),
    ],
)
def test_u20_data_values(value, ok):
    r = run("light", "turn_on", ["light.kitchen"], {"brightness_pct": value})
    assert isinstance(r, CheckedCall) if ok else reason(r) == "data_not_allowed"


def test_u22_domain_mismatch():
    assert reason(run("light", "turn_on", ["switch.coffee"])) == "service_not_allowed"


def test_u23_group_members_of_another_domain():
    fs = facts(
        EntityFacts("light.group", "light", "Group", members=("switch.coffee",)), ("switch.coffee",)
    )
    assert reason(run("light", "turn_off", ["light.group"], fs=fs)) == "service_not_allowed"


@pytest.mark.parametrize(
    "domain", ["light", "switch", "fan", "cover", "climate", "media_player", "vacuum"]
)
def test_u24_toggle_is_not_a_service(domain):
    assert reason(run(domain, "toggle", [f"{domain}.x"])) == "service_not_allowed"


@pytest.mark.parametrize(
    "value,unit,ok",
    [(22, "°C", True), (68, "°C", False), (68, "°F", True), (22, "°F", False), (22, None, False)],
)
def test_u25_temperature_follows_homes_own_unit(value, unit, ok):
    r = run("climate", "set_temperature", ["climate.hall"], {"temperature": value}, unit=unit)
    assert isinstance(r, CheckedCall) if ok else reason(r) == "data_not_allowed"


def test_args_hash_covers_every_part_of_the_call():
    base = CallSpec("light", "turn_on", ("light.a",), {"brightness_pct": 40})
    same = CallSpec("light", "turn_on", ("light.a",), {"brightness_pct": 40})
    assert base.args_hash == same.args_hash
    for other in (
        CallSpec("light", "turn_off", ("light.a",), {}),
        CallSpec("light", "turn_on", ("light.b",), {"brightness_pct": 40}),
        CallSpec("light", "turn_on", ("light.a",), {"brightness_pct": 41}),
    ):
        assert other.args_hash != base.args_hash


def test_a_checked_call_cannot_be_forged_by_replace_or_edited_afterwards():
    import dataclasses

    ok = run("light", "turn_on", ["light.kitchen"], {"brightness_pct": 40})
    with pytest.raises(TypeError):
        dataclasses.replace(ok, entity_ids=("lock.front_door",))
    with pytest.raises(TypeError):
        ok.data["code"] = "1234"  # type: ignore[index]


def test_a_number_too_big_for_a_float_is_out_of_range_not_a_crash():
    assert reason(run("light", "turn_on", ["light.kitchen"], {"brightness_pct": 10**400})) == (
        "data_not_allowed"
    )


@pytest.mark.parametrize(
    "action",
    [
        "brighter",
        "dimmer",
        "warmer",
        "cooler",
        "louder",
        "quieter",
        "fan_faster",
        "fan_slower",
    ],
)
def test_relative_actions_have_one_domain_and_no_call_of_their_own(action):
    (domain,) = ol.ACTION_DOMAINS[action]
    assert reason(ol.call_for(action, [f"{domain}.x"], 1)) == "service_not_allowed"


def test_one_of_keeps_only_a_device_that_was_checked():
    checked = run("light", "turn_on", ["light.a", "light.b"], {"brightness_pct": 40})
    one = ol.one_of(checked, "light.b")
    assert isinstance(one, CheckedCall)
    assert (one.entity_ids, one.data) == (("light.b",), {"brightness_pct": 40})
    with pytest.raises(ValueError):
        ol.one_of(checked, "light.c")
