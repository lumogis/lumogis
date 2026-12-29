# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The devices just talked about (LUM-1214), and "to 20" against a step."""

from __future__ import annotations

import pytest
from services.house.targets import Recent
from services.speaker import CONVERSATION_TTL_SEC
from services.speaker import recent
from services.speaker.tools import to_target
from services.speaker.tools import validate_act_args

KEY = ("copy-1", None)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(recent.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(recent, "_entries", {})
    return now


def _note(*switched, offered=(), first=True, key=KEY):
    recent.note(key, switched=switched, offered=offered, first=first)


def test_it_is_gone_with_the_conversation_copy(clock):
    _note("light.a")
    clock[0] += CONVERSATION_TTL_SEC - 1
    assert recent.get(KEY) == Recent(("light.a",), "switched")
    clock[0] += 1
    assert recent.get(KEY) is None


def test_it_is_per_conversation_and_member():
    _note("light.a")
    assert recent.get(("copy-1", "anna")) is None and recent.get(("copy-2", None)) is None


def test_the_first_command_of_a_turn_replaces_also_with_nothing():
    _note("light.a")
    _note()
    assert recent.get(KEY) is None


def test_later_commands_of_a_turn_add_up():
    _note("light.a")
    _note("switch.b", "light.a", first=False)
    _note(first=False)
    assert recent.get(KEY) == Recent(("light.a", "switch.b"), "switched")


@pytest.mark.parametrize("asked_first", [True, False])
def test_after_a_which_one_only_what_was_offered_counts(asked_first):
    asked = {"offered": ("light.b", "light.c")}
    if asked_first:
        _note(**asked)
        _note("light.a", first=False)
    else:
        _note("light.a")
        _note(first=False, **asked)
    assert recent.get(KEY) == Recent(("light.b", "light.c"), "offered")


def test_the_oldest_entry_goes_at_the_cap():
    for i in range(recent.MAX_ENTRIES + 1):
        _note("light.a", key=(f"copy-{i}", None))
    assert recent.get(("copy-0", None)) is None
    assert len(recent._entries) == recent.MAX_ENTRIES


def test_clear():
    _note("light.a")
    recent.clear(KEY)
    assert recent.get(KEY) is None


@pytest.mark.parametrize(
    "said,action,value,expect",
    [
        ("dim them to 20", "dimmer", 20.0, "set_brightness"),
        ("Mach sie dunkler, auf 20 Prozent", "dimmer", 20.0, "set_brightness"),
        ("turn it up to 30%", "louder", 30.0, "set_volume"),
        ("warmer, to 21,5", "warmer", 21.5, "set_temperature"),
        ("make them 20 darker", "dimmer", 20.0, "dimmer"),
        ("dim them to 200", "dimmer", 20.0, "dimmer"),
        ("dim them to 20", "dimmer", None, "dimmer"),
        ("set it to 20", "set_brightness", 20.0, "set_brightness"),
    ],
)
def test_to_or_auf_before_the_number_is_the_target(said, action, value, expect):
    assert to_target(said, action, value) == expect


@pytest.mark.parametrize(
    "said,action,value,expect",
    [
        ("make the desk lamp 10 percent darker", "set_brightness", 10.0, "dimmer"),
        ("10% brighter", "set_brightness", 10.0, "brighter"),
        ("10 per cent dimmer please", "set_brightness", 10.0, "dimmer"),
        ("2 degrees warmer", "set_temperature", 2.0, "warmer"),
        ("1 degree colder", "set_temperature", 1.0, "cooler"),
        ("2°C cooler", "set_temperature", 2.0, "cooler"),
        ("10 louder", "set_volume", 10.0, "louder"),
        ("turn it 10 percent quieter", "set_volume", 10.0, "quieter"),
        ("25 percent faster", "set_fan_speed", 25.0, "fan_faster"),
        ("25 percent slower", "set_fan_speed", 25.0, "fan_slower"),
        ("mach die Lampe 10 Prozent dunkler", "set_brightness", 10.0, "dimmer"),
        ("um 10 % heller", "set_brightness", 10.0, "brighter"),
        ("2 Grad wärmer", "set_temperature", 2.0, "warmer"),
        ("1,5 Grad Kälter", "set_temperature", 1.5, "cooler"),
        ("2 grad kühler", "set_temperature", 2.0, "cooler"),
        ("10 lauter", "set_volume", 10.0, "louder"),
        ("10 Prozent leiser", "set_volume", 10.0, "quieter"),
        ("25 Prozent schneller", "set_fan_speed", 25.0, "fan_faster"),
        ("25 Prozent langsamer", "set_fan_speed", 25.0, "fan_slower"),
        # another kind's comparative: warmer light is no brightness
        ("make the lamp 10 percent warmer", "set_brightness", 10.0, "set_brightness"),
        ("10 Prozent lauter", "set_brightness", 10.0, "set_brightness"),
        # the number is not the value, or not directly before the comparative
        ("10 percent darker", "set_brightness", 20.0, "set_brightness"),
        ("110 percent darker", "set_brightness", 10.0, "set_brightness"),
        ("set the 10 lamps darker", "set_brightness", 10.0, "set_brightness"),
        ("darker, 10 percent", "set_brightness", 10.0, "set_brightness"),
        ("10 percent darker", "set_brightness", None, "set_brightness"),
        # the model's step stays, and "to 20" wins
        ("10 percent darker", "dimmer", 10.0, "dimmer"),
        ("10 percent darker", "brighter", 10.0, "brighter"),
        ("dim it to 20, 20 percent darker", "set_brightness", 20.0, "set_brightness"),
        ("auf 20 Prozent dunkler", "set_brightness", 20.0, "set_brightness"),
    ],
)
def test_a_number_before_a_comparative_is_the_step(said, action, value, expect):
    assert to_target(said, action, value) == expect


def test_the_entity_may_name_several_devices():
    args = {"action": "turn_on", "entity": "x" * 160}
    assert validate_act_args(args)
    assert not validate_act_args({**args, "entity": "x" * 161})
