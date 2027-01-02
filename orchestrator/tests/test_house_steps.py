# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What a relative command comes to, and which one of several it can only be (LUM-1214)."""

from __future__ import annotations

import pytest
from services.house import steps
from services.house.off_limits import EntityFacts


def device(entity_id, state="on", **levels):
    return EntityFacts(entity_id, entity_id.split(".")[0], entity_id, state=state, levels=levels)


def one(action, f, value=None, unit="°C"):
    return steps.values(action, value, [f.entity_id], {f.entity_id: f}, unit)[f.entity_id]


def light(pct, state="on"):
    return device("light.a", state, **({} if pct is None else {"brightness": pct}))


def fan(pct, state="on", step=None):
    levels = {} if pct is None else {"percentage": pct}
    return device("fan.a", state, **levels, **({"percentage_step": step} if step else {}))


def player(pct, state="playing"):
    return device("media_player.a", state, **({} if pct is None else {"volume_level": pct}))


def heat(temp, lo=None, hi=None, state="heat"):
    levels = {"temperature": temp, "min_temp": lo, "max_temp": hi}
    return device("climate.a", state, **{k: v for k, v in levels.items() if v is not None})


@pytest.mark.parametrize(
    "action,f,value,expect",
    [
        ("brighter", light(10), None, ("set_brightness", 15)),
        ("brighter", light(20), None, ("set_brightness", 30)),
        ("brighter", light(50), None, ("set_brightness", 75)),
        ("brighter", light(90), None, ("set_brightness", 100)),
        ("brighter", light(100), None, "at_limit"),
        ("brighter", light(None), None, "no_level"),
        ("brighter", light(None, "off"), None, ("turn_on", None)),
        ("brighter", light(40), 10, ("set_brightness", 50)),
        ("dimmer", light(100), None, ("set_brightness", 75)),
        ("dimmer", light(31), None, ("set_brightness", 6)),
        ("dimmer", light(30), None, ("set_brightness", 15)),
        ("dimmer", light(8), None, ("set_brightness", 5)),
        ("dimmer", light(5), None, "at_limit"),
        ("dimmer", light(3), None, "at_limit"),  # never brighter than it was
        ("dimmer", light(None, "off"), None, "is_off"),
        ("dimmer", light(None), None, "no_level"),
        ("dimmer", light(80), 0.5, "data_not_allowed"),
        ("dimmer", light(80), 101, "data_not_allowed"),
        ("louder", player(30), None, ("set_volume", 40)),
        ("louder", player(95), None, ("set_volume", 100)),
        ("louder", player(100), None, "at_limit"),
        ("louder", player(None, "off"), None, "no_level"),
        ("quieter", player(5), None, ("set_volume", 0)),
        ("quieter", player(0), None, "at_limit"),
        ("quieter", player(50, "idle"), 20, ("set_volume", 30)),
        ("fan_faster", fan(25), None, ("set_fan_speed", 50)),
        ("fan_faster", fan(33, step=33.333), None, ("set_fan_speed", 66)),
        ("fan_faster", fan(100), None, "at_limit"),
        ("fan_faster", fan(None, "off"), None, ("turn_on", None)),
        ("fan_faster", fan(None), None, "no_level"),
        ("fan_slower", fan(50), None, ("set_fan_speed", 25)),
        ("fan_slower", fan(20), None, ("set_fan_speed", 1)),
        ("fan_slower", fan(33, step=33.333), None, "at_limit"),
        ("fan_slower", fan(None, "off"), None, "is_off"),
        ("warmer", heat(20), None, ("set_temperature", 21)),
        ("warmer", heat(20.3), None, ("set_temperature", 21.5)),
        ("warmer", heat(29.5), None, ("set_temperature", 30)),
        ("warmer", heat(30), None, "at_limit"),
        ("warmer", heat(21, hi=21), None, "at_limit"),
        ("warmer", heat(20, hi=28), 10, ("set_temperature", 28)),
        ("warmer", heat(20), 0.5, ("set_temperature", 20.5)),
        ("warmer", heat(20), 11, "data_not_allowed"),
        ("warmer", heat(None), None, "no_level"),
        ("warmer", heat(19, state="off"), None, ("set_temperature", 20)),
        ("cooler", heat(20), None, ("set_temperature", 19)),
        ("cooler", heat(5), None, "at_limit"),
        ("cooler", heat(4), None, "at_limit"),  # never warmer than it was
        ("cooler", heat(9, lo=7.2), 2, ("set_temperature", 7.5)),
    ],
)
def test_a_step(action, f, value, expect):
    assert one(action, f, value) == expect


@pytest.mark.parametrize(
    "action,f,unit,expect",
    [
        ("warmer", heat(68), "°F", ("set_temperature", 70)),
        ("cooler", heat(42), "°F", ("set_temperature", 41)),
        ("warmer", heat(86), "°F", "at_limit"),
        ("warmer", heat(20), None, "data_not_allowed"),
    ],
)
def test_the_homes_unit(action, f, unit, expect):
    assert one(action, f, unit=unit) == expect


def test_brighter_turns_on_only_when_all_are_off():
    fs = {"light.a": light(None, "off"), "light.b": device("light.b", "on", brightness=50)}
    got = steps.values("brighter", None, list(fs), fs, "°C")
    assert got == {"light.a": "is_off", "light.b": ("set_brightness", 75)}


def test_an_absolute_action_is_the_same_for_all():
    fs = {"light.a": light(10), "light.b": light(None, "off")}
    assert steps.values("set_brightness", 40, list(fs), fs, "°C") == {
        "light.a": ("set_brightness", 40),
        "light.b": ("set_brightness", 40),
    }


@pytest.mark.parametrize(
    "action,unit,expect",
    [
        ("dimmer", "°C", ("set_brightness", 1)),
        ("quieter", "°C", ("set_volume", 0)),
        ("fan_faster", "°C", ("set_fan_speed", 0)),
        ("warmer", "°F", ("set_temperature", 41)),
        ("turn_off", "°C", ("turn_off", 7)),
    ],
)
def test_probe(action, unit, expect):
    assert steps.probe(action, 7 if action == "turn_off" else None, unit) == expect


@pytest.mark.parametrize(
    "action,devices,expect",
    [
        ("turn_off", [light(10), light(None, "off")], 0),
        ("dimmer", [light(None, "off"), light(10)], 1),
        ("turn_off", [light(10), light(20)], None),
        ("turn_on", [light(10), light(None, "off")], 1),
        ("turn_on", [light(None, "off"), light(None, "off")], None),
        ("louder", [player(1, "idle"), player(1, "playing")], 1),
        ("pause", [player(1, "playing"), player(1, "paused")], 0),
        ("turn_off", [heat(None), heat(20)], 1),
        ("set_brightness", [light(10), light(None, "off")], None),
        ("open", [light(10), light(None, "off")], None),
    ],
)
def test_only_one(action, devices, expect):
    fs = {f"x.{i}": f for i, f in enumerate(devices)}
    got = steps.only_one(action, list(fs), fs)
    assert got == (None if expect is None else f"x.{expect}")
