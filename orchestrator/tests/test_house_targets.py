# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Which devices a command means (LUM-1214), on a messy invented house."""

from __future__ import annotations

import pytest
from services.house import names
from services.house import registry
from services.house import targets
from services.house.off_limits import EntityFacts
from services.house.targets import Recent

AREAS = {
    "office": "Office",
    "home": "Home Office",
    "kitchen": "Kitchen",
    "main": "Main Bedroom",
    "kids": "Kids Bedroom",
    "living": "Living and Dining Room",
    "bath": "Bathroom",
    "hall": "Hall",
    "schlaf": "Schlafzimmer",
    "porch": "Porch",
}
#: entity id -> (friendly name, area)
HOUSE = {
    "light.desk": ("Desk lamp", "office"),
    "light.ceiling": ("Ceiling light", "office"),
    "light.office_group": ("Office group", None),
    "light.home_lamp": ("Home Office lamp", "home"),
    "light.kitchen_ceiling": ("Kitchen ceiling light", "kitchen"),
    "light.bed_lamp": ("Bedroom lamp", "main"),
    "light.bed_ceiling": ("Bedroom ceiling light", "main"),
    "light.night": ("Night light", "kids"),
    "light.side1": ("Side lamp", "kitchen"),
    "light.side2": ("Side lamp", "main"),
    "light.side3": ("Side lamp", "kids"),
    "light.side4": ("Side lamp", "living"),
    "light.side5": ("Side lamp", "bath"),
    "light.lonely": ("Salon lamp", None),
    "light.nachttisch": ("Nachttisch Lampe", "schlaf"),
    "light.all": ("All lights", None),
    "switch.hall_relay": ("Hall light", "hall"),
    "switch.hidden": ("Hidden lamp", "office"),
    "switch.indicator": ("Office indicator light", "office"),
    "switch.heater": ("Bathroom heater", "bath"),
    "switch.radio": ("Kitchen radio", "kitchen"),
    "switch.coffee": ("Coffee plug", "kitchen"),
    "switch.iron": ("Iron plug", "kitchen"),
    "switch.kettle": ("Kettle", "kitchen"),
    "media_player.tv": ("Living Room TV", "living"),
    "media_player.speaker": ("Living speaker", "living"),
    "climate.office": ("Office thermostat", "office"),
    "climate.bath": ("Thermostat", "bath"),
    "climate.main": ("Radiator", "main"),
    "fan.office": ("Office fan", "office"),
    "fan.main": ("Fan", "main"),
    "cover.main": ("Bedroom blind", "main"),
    "cover.kids": ("Kids blind", "kids"),
}
GROUPS = {
    "light.office_group": ("light.desk", "light.ceiling"),
    "light.all": ("light.desk", "light.kitchen_ceiling"),
}
OFFICE = ("light.ceiling", "light.desk")


def index(house=HOUSE):
    return names.build_index(
        [{"entity_id": e, "attributes": {"friendly_name": n}} for e, (n, _) in house.items()]
    )


def reg(house=HOUSE):
    placed = {e: a for e, (_, a) in house.items() if a}
    return registry.Registry(
        "full",
        AREAS,
        placed,
        skip=frozenset({"switch.hidden", "switch.indicator"}),
    )


def facts(house=HOUSE, groups=GROUPS, states=None):
    states = states or {}
    out = {}
    for e, (n, _) in house.items():
        domain = e.split(".")[0]
        state = states.get(e, "off")
        levels = {"temperature": 20.0} if domain == "climate" else {}
        out[e] = EntityFacts(e, domain, n, members=groups.get(e), state=state, levels=levels)
    return out


def say(
    entity,
    action="turn_off",
    room=None,
    at="office",
    recent=None,
    *,
    house=HOUSE,
    groups=GROUPS,
    states=None,
    refused=lambda i: None,
    rooms_readable=True,
):
    """``(status, ids)``: "ok" with the devices, else what was asked."""
    registry_ = reg(house) if rooms_readable else None
    picked = targets.pick(entity, action, room, at, index(house), registry_, recent)
    if picked.status != "ok":
        return picked.status, tuple(sorted(picked.choices))
    settled = targets.settle(picked, facts(house, groups, states), registry_, action, refused)
    if settled.which_one:
        return "which_one", tuple(sorted(settled.which_one))
    return "ok", tuple(sorted(settled.ids))


def ok(*ids):
    return "ok", tuple(sorted(ids))


def which(*ids):
    return "which_one", tuple(sorted(ids))


NOT_FOUND = ("not_found", ())
SAY_WHICH = ("say_which", ())

# -- step 1: the full name ------------------------------------------------------------------


@pytest.mark.parametrize(
    "entity,kw,expect",
    [
        ("desk lamp", {}, ok("light.desk")),
        ("the desk lamp", {"at": "kitchen"}, ok("light.desk")),
        ("light.desk", {"at": "kitchen"}, ok("light.desk")),
        ("Kitchen radio", {}, ok("switch.radio")),
        ("hidden lamp", {}, ok("switch.hidden")),  # hidden, but named in full
        # the meant room has something that answers to the words: the far one does not count
        ("ceiling light", {"at": "main"}, ok("light.bed_ceiling")),  # phrase 19
        ("ceiling light", {"at": "kitchen"}, ok("light.kitchen_ceiling")),
        ("side lamp", {"at": "kids"}, ok("light.side3")),
        ("side lamp", {"at": "office"}, which(*(f"light.side{i}" for i in range(1, 6)))),
        # a said room, and the device is placed in another one: ask
        ("desk lamp", {"room": "kitchen"}, which("light.desk")),
        (
            "desk lamp",
            {"room": "kitchen", "recent": Recent(("light.desk",), "offered")},
            ok("light.desk"),
        ),
        # no room of its own: a said room does not matter
        ("salon lamp", {"room": "kitchen"}, ok("light.lonely")),
    ],
)
def test_a_full_name(entity, kw, expect):
    assert say(entity, **kw) == expect


def test_all_lights_is_never_a_group_of_that_name():
    assert say("all lights") == ok(*OFFICE)  # phrase 20: not the whole house
    assert say("all the lights", at="kitchen") == ok("light.kitchen_ceiling", "light.side1")


def test_a_device_called_office_light():  # phrase 21
    house = {**HOUSE, "light.office_one": ("Office light", "office")}
    assert say("the office light", "turn_on", house=house) == ok("light.office_one")


# -- step 2: a list -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entity,kw,expect",
    [
        ("desk lamp and ceiling light", {}, ok(*OFFICE)),  # phrase 29
        ("the desk lamp, the ceiling light", {}, ok(*OFFICE)),
        ("desk lamp & ceiling light", {}, ok(*OFFICE)),
        ("die Schreibtischlampe und desk lamp", {}, ok("light.desk")),  # one part unknown
        ("both the desk lamp and the ceiling light", {}, ok(*OFFICE)),
        ("the desk and ceiling lights", {}, ok(*OFFICE)),
        # phrase 30: a part that is only a room takes the last part's kind
        ("the office and kitchen lights", {}, ok(*OFFICE, "light.kitchen_ceiling", "light.side1")),
        # phrase 32: a room said in one part holds for the others
        (
            "the fan and the lights in the bedroom",
            {"at": "office", "room": None},
            which("fan.main"),
        ),  # "bedroom" is two rooms, and one has a fan: ask
        (
            "the fan and the lights in the main bedroom",
            {},
            ok("fan.main", "light.bed_ceiling", "light.bed_lamp", "light.side2"),
        ),
        ("the kettle and the desk lamp", {"at": "kitchen"}, ok("switch.kettle", "light.desk")),
        # phrase 34: never split inside a room's name
        ("the lights in the living and dining room", {}, ok("light.side4")),
        ("the other one and the unicorn", {}, NOT_FOUND),
        ("desk lamp and the ceiling light", {"room": "kitchen"}, which("light.desk")),
    ],
)
def test_a_list(entity, kw, expect):
    assert say(entity, **kw) == expect


def test_one_unknown_part_is_marked_missing():
    picked = targets.pick("desk lamp and the other one", "turn_off", None, "office", index(), reg())
    assert picked.missing and [p.ids for p in picked.parts] == [("light.desk",)]


def test_one_ambiguous_part_asks_and_nothing_is_done():  # phrase 31
    assert say("desk lamp and the side lamp") == which(*(f"light.side{i}" for i in range(1, 6)))


# -- step 3: the room -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "entity,action,kw,expect",
    [
        ("lights", "turn_off", {"room": "Office"}, ok(*OFFICE)),
        ("office lights", "turn_off", {"at": "kitchen"}, ok(*OFFICE)),
        ("the lights here", "turn_off", {"room": "kitchen"}, ok(*OFFICE)),
        ("lights", "turn_off", {"room": "here", "at": "bath"}, ok("light.side5")),
        ("Lichter im Schlafzimmer", "turn_off", {}, ok("light.nachttisch")),
        ("lights", "turn_off", {"room": "home office"}, ok("light.home_lamp")),
        # "bedroom" fits two rooms: ask, phrases 13 and 14, with and without ``room``
        (
            "the bedroom lights",
            "turn_off",
            {"at": "kitchen"},
            which(
                "light.bed_ceiling", "light.bed_lamp", "light.night", "light.side2", "light.side3"
            ),
        ),
        (
            "lights",
            "turn_off",
            {"at": "kitchen", "room": "bedroom"},
            which(
                "light.bed_ceiling", "light.bed_lamp", "light.night", "light.side2", "light.side3"
            ),
        ),
        ("the bedroom", "warmer", {"at": "kitchen"}, which("climate.main")),
        ("lights", "brighter", {"at": "kids", "room": "bedroom"}, ok("light.night", "light.side3")),
        # the speaker's room has devices with the word in their name: those
        (
            "the bedroom lights",
            "turn_off",
            {"at": "main"},
            ok("light.bed_ceiling", "light.bed_lamp"),
        ),
        # a room Home Assistant does not have: by name only, never a kind alone
        ("lights", "turn_off", {"room": "attic"}, NOT_FOUND),
        ("desk lamp", "turn_off", {"room": "attic"}, ok("light.desk")),
        ("reading corner", "turn_off", {"room": "attic"}, NOT_FOUND),
        # the whole house only when said
        ("all the lights", "turn_off", {"at": "kids"}, ok("light.night", "light.side3")),
        ("the blinds everywhere", "close", {}, ok("cover.kids", "cover.main")),
        ("everything", "turn_off", {}, SAY_WHICH),
        ("turn", "turn_off", {"at": None}, NOT_FOUND),
    ],
)
def test_the_room(entity, action, kw, expect):
    assert say(entity, action, **kw) == expect


def test_the_whole_house_is_said():
    for entity in ("all lights in the house", "alle Lichter im ganzen Haus"):
        status, ids = say(entity)
        assert status == "ok" and "light.night" in ids and "light.desk" in ids, entity


def test_more_than_twenty_is_too_many():
    house = {f"light.l{i}": (f"L{i}", "office") for i in range(21)}
    assert say("lights", house=house, groups={}) == ("too_many", ())
    assert say("the light", house=house, groups={})[0] == "which_one"


def test_unreadable_rooms():
    kw = {"rooms_readable": False}
    assert say("desk lamp", **kw) == ok("light.desk")
    assert say("lights", **kw)[0] == "which_one"
    assert say("lights", room="study", **kw)[0] == "which_one"
    one = {"light.a": ("A", None)}
    assert say("light", room="kitchen", house=one, groups={}, **kw) == which("light.a")
    assert say("kitchen radio", room="kitchen", **kw) == ok("switch.radio")


# -- step 4: what was just talked about -----------------------------------------------------

TWO = Recent(("light.desk", "light.ceiling"), "switched")
OFFERED = Recent(("light.desk", "light.ceiling"), "offered")
SOCKETS = Recent(("switch.coffee", "switch.iron", "switch.kettle"), "offered")
ONE = Recent(("light.desk",), "switched")


@pytest.mark.parametrize(
    "entity,recent,expect",
    [
        ("them", TWO, ok(*OFFICE)),  # phrase 3
        ("it", TWO, ok(*OFFICE)),
        ("both", OFFERED, ok(*OFFICE)),  # phrase 6
        ("die beiden", OFFERED, ok(*OFFICE)),  # phrase 7
        ("die zwei", OFFERED, ok(*OFFICE)),
        ("the two", OFFERED, ok(*OFFICE)),
        ("alle beide", OFFERED, ok(*OFFICE)),  # phrase 41
        ("both of them", OFFERED, ok(*OFFICE)),
        ("them all", OFFERED, ok(*OFFICE)),
        ("beide", SOCKETS, which("switch.coffee", "switch.iron", "switch.kettle")),
        ("all of them", SOCKETS, ok("switch.coffee", "switch.iron", "switch.kettle")),  # 10
        ("them", SOCKETS, which("switch.coffee", "switch.iron", "switch.kettle")),  # phrase 8
        ("it", SOCKETS, which("switch.coffee", "switch.iron", "switch.kettle")),  # phrase 5
        ("es", OFFERED, which(*OFFICE)),
        ("ihn", OFFERED, which(*OFFICE)),
        ("die", OFFERED, which(*OFFICE)),  # phrase 38
        ("that one", Recent(("light.desk",), "offered"), ok("light.desk")),
        ("them", OFFERED, ok(*OFFICE)),
        ("both", ONE, which("light.desk")),
    ],
)
def test_the_devices_just_talked_about(entity, recent, expect):
    assert say(entity, "turn_on", recent=recent) == expect


def test_without_memory_a_pronoun_asks():
    assert say("it", "turn_on") == SAY_WHICH  # phrase 4
    assert say("them") == SAY_WHICH
    assert say("it", "brighter")[0] == "which_one"


def test_a_said_room_narrows_the_memory():
    both = Recent(("light.desk", "light.kitchen_ceiling"), "switched")
    assert say("them", room="kitchen", recent=both) == ok("light.kitchen_ceiling")
    assert say("them", "brighter", room="bathroom", recent=both) == ok("light.side5")


def test_the_memory_is_narrowed_to_the_actions_domains():
    mixed = Recent(("light.desk", "cover.main"), "switched")
    assert say("them", "close", recent=mixed) == ok("cover.main")


@pytest.mark.parametrize(
    "entity", ["the lights", "all the lights", "alle Lichter", "all of the lights"]
)
def test_a_kind_word_never_uses_the_memory(entity):  # phrases 1, 2 and 11
    assert say(entity, recent=ONE) == ok(*OFFICE)


@pytest.mark.parametrize(
    "entity,recent,expect",
    [
        ("these lights", ONE, ok("light.desk")),  # phrase 42
        ("die beiden Lampen", OFFERED, ok(*OFFICE)),
        ("both lights", ONE, ok(*OFFICE)),  # not two remembered: the room, which has two
        ("that lamp", TWO, which(*OFFICE)),  # phrase 43: "that lamp" is one of them
        ("this light", ONE, ok("light.desk")),
        ("these fans", ONE, ok("fan.office")),
    ],
)
def test_a_pointing_word_with_a_kind_tries_the_memory_first(entity, recent, expect):
    assert say(entity, recent=recent) == expect


# -- step 5: a name -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entity,action,kw,expect",
    [
        ("the desk", "turn_off", {}, ok("light.desk")),
        ("salon", "turn_off", {}, ok("light.lonely")),
        ("the night lamp", "turn_off", {}, ok("light.night")),
        ("the night lamp", "turn_off", {"room": "main bedroom"}, which("light.night")),
        ("Nachttisch Lampen", "turn_off", {"at": "schlaf"}, ok("light.nachttisch")),
        ("the side lamps", "turn_off", {"at": "main"}, ok("light.side2")),
        ("the side lamps", "turn_off", {}, which(*(f"light.side{i}" for i in range(1, 6)))),
        (
            "all the plugs",
            "turn_off",
            {"at": "kitchen"},  # sockets are never "all"
            which("switch.coffee", "switch.iron", "switch.kettle", "switch.radio"),
        ),
        ("all the lights except the desk lamp", "turn_off", {}, SAY_WHICH),
        ("unicorn", "turn_off", {}, NOT_FOUND),
        # a kind word that names a device, phrases 15 to 18
        (
            "the TV",
            "turn_off",
            {"at": "living", "states": {"media_player.speaker": "playing"}},
            ok("media_player.tv"),
        ),
        (
            "the TV",
            "louder",
            {"at": "living", "states": {"media_player.speaker": "playing"}},
            ok("media_player.tv"),
        ),
        ("the heater", "turn_off", {"at": "bath"}, ok("switch.heater")),
        ("the radio", "turn_off", {"at": "kitchen"}, ok("switch.radio")),
        ("the heating", "turn_on", {"at": "bath"}, ok("climate.bath")),  # phrase 45
    ],
)
def test_a_name(entity, action, kw, expect):
    assert say(entity, action, **kw) == expect


def test_five_hits_do_not_lose_the_sixth():
    house = {f"light.s{i}": ("Spot", "office") for i in range(6)}
    assert len(say("the spot lights", house=house, groups={})[1]) == 6


def test_blinds_in_the_plural_are_all_of_them():
    house = {**HOUSE, "cover.velux": ("Velux", "main")}
    assert say("the blinds", "close", at="main", house=house) == ok("cover.main", "cover.velux")
    assert say("the blind", "close", at="main", house=house) == ok("cover.main")


# -- step 6: a kind, only a room, or neither ------------------------------------------------


@pytest.mark.parametrize(
    "entity,action,kw,expect",
    [
        ("", "brighter", {}, ok(*OFFICE)),
        ("the office", "dimmer", {}, ok(*OFFICE)),
        ("the office", "turn_off", {}, SAY_WHICH),
        ("it", "warmer", {}, ok("climate.office")),  # phrase 46
        ("the lamp", "turn_off", {}, which(*OFFICE)),  # phrase 36
        ("the light", "turn_on", {"states": {"light.desk": "on"}}, ok("light.ceiling")),  # 35
        ("das Licht", "turn_off", {"states": {"light.desk": "on"}}, ok(*OFFICE)),  # phrase 37, C9
        ("the light", "set_brightness", {"states": {"light.desk": "on"}}, which(*OFFICE)),
        ("both lamps", "turn_off", {}, ok(*OFFICE)),
        (
            "both lamps",
            "turn_off",
            {"at": "main"},
            which("light.bed_ceiling", "light.bed_lamp", "light.side2"),
        ),
        # a lamp on a relay is a light; a heater plug is not the heating
        ("the lights", "turn_off", {"at": "hall"}, ok("switch.hall_relay")),
        ("the heating", "turn_off", {"at": "bath"}, ok("climate.bath")),
        ("the heating", "set_temperature", {"at": "bath"}, ok("climate.bath")),
        # "plug" is in two names, so it is those; "plugs" is every socket
        (
            "the plug",
            "turn_off",
            {"at": "kitchen", "states": {"switch.iron": "on"}},
            which("switch.coffee", "switch.iron"),
        ),
        (
            "the plugs",
            "turn_off",
            {"at": "kitchen"},
            which("switch.coffee", "switch.iron", "switch.kettle", "switch.radio"),
        ),
        (
            "die Steckdosen",
            "turn_off",
            {"at": "kitchen"},  # phrase 40
            which("switch.coffee", "switch.iron", "switch.kettle", "switch.radio"),
        ),
        ("die Ventilatoren", "turn_off", {}, ok("fan.office")),
        ("die Rollläden", "close", {"at": "main"}, ok("cover.main")),
        (
            "the blinds",
            "open",
            {"room": "bedroom", "at": "kitchen"},  # phrase 47
            which("cover.kids", "cover.main"),
        ),
        (
            "the light",
            "turn_off",
            {"at": None},  # phrase 48
            which(
                *(e for e in HOUSE if e.startswith("light.") and e != "light.all"),
                "switch.hall_relay",
            ),
        ),
        ("the fan", "turn_off", {"at": "kitchen"}, which("fan.main", "fan.office")),
        ("the fan", "turn_off", {"room": "kitchen"}, NOT_FOUND),
    ],
)
def test_a_kind_a_room_or_neither(entity, action, kw, expect):
    status, ids = say(entity, action, **kw)
    if expect[0] == "which_one" and kw.get("at", "") is None:
        assert status == "which_one" and ids
    else:
        assert (status, ids) == expect


def test_one_light_and_no_room_known_is_it():
    one = {"light.a": ("A", None)}
    assert say("the light", at=None, house=one, groups={}) == ok("light.a")
    assert say("the lights", at="kitchen", house=one, groups={}) == which("light.a")


# -- groups ---------------------------------------------------------------------------------

WITH_HALL = {**GROUPS, "light.office_group": ("light.desk", "light.ceiling", "switch.hall_relay")}
IN_OFFICE = {**HOUSE, "light.office_group": ("Office group", "office")}


def test_a_group_and_its_members_are_not_counted_twice():
    assert say("both lights", house=IN_OFFICE) == ok(*OFFICE)
    assert say("the lights", house=IN_OFFICE) == ok(*OFFICE)


def test_a_group_with_a_member_in_another_room_is_not_taken_as_a_kind():  # phrase 22
    assert say("the lights", "dimmer", house=IN_OFFICE, groups=WITH_HALL) == ok(*OFFICE)


def test_a_group_named_in_full_is_sent_as_it_is_and_stepped_by_member():  # phrases 23, 24
    bulbs = {f"light.b{i}": (f"Bulb {i}", "office") for i in range(3)}
    house = {**bulbs, "light.big": ("Ceiling light", "office")}
    groups = {"light.big": tuple(bulbs)}
    kw = {"house": house, "groups": groups}
    assert say("ceiling light", **kw) == ok("light.big")
    assert say("ceiling light", "dimmer", **kw) == ok(*bulbs)


def test_a_group_named_in_part_that_reaches_outside_asks():
    kw = {"house": IN_OFFICE, "groups": WITH_HALL}
    assert say("office group", **kw) == ok("light.office_group")  # in full
    assert say("group", "dimmer", **kw) == which("light.office_group")


def test_a_group_just_offered_is_taken_by_its_part_of_a_name():
    recent = Recent(("light.office_group",), "offered")
    kw = {"house": IN_OFFICE, "groups": WITH_HALL, "recent": recent}
    assert say("group", "turn_off", **kw) == ok("light.office_group")


def test_sockets_found_by_a_kind_word_are_never_all():
    assert say("all the plug", at="kitchen") == which("switch.coffee", "switch.iron")


def test_a_refused_group_is_left_out_whole():  # phrase 25
    refused = {"light.office_group": "off_limits"}.get
    picked = targets.pick(
        "office group", "dimmer", None, "office", index(IN_OFFICE), reg(IN_OFFICE)
    )
    settled = targets.settle(picked, facts(IN_OFFICE), reg(IN_OFFICE), "dimmer", refused)
    assert settled.ids == () and settled.left_out == (("light.office_group", "off_limits"),)


def test_the_count_comes_before_the_members():
    groups = {"light.big": ("light.desk", "light.ceiling")}
    house = {**HOUSE, "light.big": ("Big one", "office")}
    del house["light.office_group"]
    assert say("big one", "brighter", house=house, groups=groups) == ok(*OFFICE)


def test_which_one_never_offers_nothing_for_an_unknown_action():
    assert say("desk lamp", "unlock") == NOT_FOUND


# -- the property ---------------------------------------------------------------------------

_PHRASES = (
    "", "lights", "the lights", "all the lights", "both lights", "the lamp", "these lights",
    "alle Lichter", "them", "it", "both", "all of them", "the fan", "the fans", "the heating",
    "the heater", "the radio", "the TV", "the blinds", "the plug", "the switches",
    "the ceiling light", "the side lamps", "side lamp", "group", "the group",
    "lights and fan", "the desk and ceiling lights", "lamp and blinds",
)  # fmt: skip
_ACTIONS = ("turn_off", "turn_on", "brighter", "dimmer", "warmer", "louder", "fan_faster", "close")
_MEMORY = (
    None,
    Recent(("light.desk", "light.night"), "switched"),
    Recent(("light.side1", "light.side2"), "offered"),
)


def _is_named_in_full(phrase, entity_id, house):
    return names.normalise(house[entity_id][0]) == [
        w for w in names.normalise(phrase) if w != "the"
    ]


@pytest.mark.parametrize("room", [None, "office", "kitchen", "main bedroom", "bedroom", "hall"])
def test_nothing_outside_the_meant_room_unless_named_in_full(room):
    house = {**HOUSE, "light.office_group": ("Office group", "office")}
    placed = {e: a for e, (_, a) in house.items() if a}
    meant = {"bedroom": {"main", "kids"}, "main bedroom": {"main"}}
    for hint in ("office", "kitchen", "main"):
        areas = meant.get(room, {room}) if room else {hint}
        for phrase in _PHRASES:
            for action in _ACTIONS:
                for recent in _MEMORY:
                    status, ids = say(
                        phrase, action, room, hint, recent, house=house, groups=WITH_HALL
                    )
                    if status != "ok":
                        continue
                    # A name that only one far device has finds it from the speaker's room.
                    by_name = not room and bool(targets._read(names.normalise(phrase)).name)
                    used_memory = recent is not None and set(ids) <= set(recent.ids) and not room
                    if by_name or used_memory:
                        continue
                    for i in ids:
                        if _is_named_in_full(phrase, i, house):
                            continue
                        under = {i, *WITH_HALL.get(i, ())}
                        outside = {e for e in under if placed.get(e) not in (None, *areas)}
                        assert not outside, (phrase, action, room, hint, recent, i, outside)


# -- changes after the first code review (C1 to C10) ----------------------------------------


def _home(
    areas,
    house,
    entity,
    action="turn_off",
    room=None,
    at=None,
    states=None,
    groups=None,
    recent=None,
):
    """``say`` for a small house of its own: entity id -> (friendly name, area)."""
    idx = index(house)
    registry_ = registry.Registry("full", areas, {e: a for e, (_, a) in house.items() if a})
    picked = targets.pick(entity, action, room, at, idx, registry_, recent)
    if picked.status != "ok":
        return picked.status, tuple(sorted(picked.choices))
    known = facts(house, groups or {}, states)
    settled = targets.settle(picked, known, registry_, action, lambda i: None)
    if settled.which_one:
        return "which_one", tuple(sorted(settled.which_one))
    return "ok", tuple(sorted(settled.ids))


FLAT_AREAS = {"living": "Living Room", "kitchen": "Kitchen"}
FLAT = {
    "light.living_lamp": ("Lamp", "living"),
    "fan.living": ("Fan", "living"),
    "light.spots": ("Spots", "kitchen"),
    "fan.extractor": ("Extractor fan", "kitchen"),
}


@pytest.mark.parametrize(
    "entity,room,expect",
    [
        ("the fan and the kitchen light", None, ok("fan.living", "light.spots")),  # C1
        ("the lamp and the kitchen light", None, ok("light.living_lamp", "light.spots")),
        (
            "the lights in the kitchen and the living room",
            None,
            ok("light.living_lamp", "light.spots"),
        ),
        ("lights", "kitchen and living room", ok("light.living_lamp", "light.spots")),  # C2
        ("lights", "Kitchen & Living Room", ok("light.living_lamp", "light.spots")),
        ("lights", "kitchen and attic", NOT_FOUND),
        ("the fans in the kitchen and the living room", None, ok("fan.extractor", "fan.living")),
    ],
)
def test_a_list_and_its_rooms(entity, room, expect):
    on = {"light.spots": "on"}
    assert _home(FLAT_AREAS, FLAT, entity, room=room, at="living", states=on) == expect


@pytest.mark.parametrize(
    "entity", ["Licht im Wohnzimmer und in der Küche", "Wohnzimmerlicht und Küchenlampe"]
)
def test_german_rooms(entity):  # C2, C9
    areas = {"living": "Wohnzimmer", "kitchen": "Küche", "office": "Büro"}
    house = {
        "light.a": ("Stehlampe", "living"),
        "light.b": ("Spots", "kitchen"),
        "light.c": ("Schreibtisch", "office"),
    }
    assert _home(areas, house, entity, at="office") == ok("light.a", "light.b")


def test_a_compound_that_is_a_devices_name_stays_a_name():
    areas = {"kitchen": "Küche"}
    house = {"light.a": ("Küchenlampe links", "kitchen"), "light.b": ("Decke", "kitchen")}
    assert _home(areas, house, "Küchenlampe", at="kitchen") == ok("light.a")
    assert _home(areas, house, "Küchenlicht") == ok("light.a", "light.b")


def test_the_tv_is_not_the_kitchen_speaker():  # C3
    areas = {"kitchen": "Kitchen", "living": "Living Room"}
    house = {
        "media_player.kitchen": ("Kitchen speaker", "kitchen"),
        "media_player.tv": ("Living Room TV", "living"),
    }
    assert _home(areas, house, "the TV", "louder", at="kitchen") == which("media_player.tv")
    for entity in ("the music", "the media", "the speaker"):
        assert _home(areas, house, entity, "louder", at="kitchen") == ok("media_player.kitchen")
    assert _home(areas, house, "der Fernseher", "louder", at="living") == ok("media_player.tv")


@pytest.mark.parametrize("entity", ["the main light", "the garden lights"])
def test_a_first_word_of_a_rooms_name_is_no_room(entity):  # C4
    areas = {"main": "Main Bedroom", "shed": "Garden Shed", "office": "Office"}
    house = {
        "light.bed": ("Ceiling", "main"),
        "light.shed": ("Bulb", "shed"),
        "light.desk": ("Desk lamp", "office"),
    }
    assert _home(areas, house, entity, at="office") == NOT_FOUND
    assert _home(areas, house, "the bedroom lights", at="office") == ok("light.bed")
    assert _home(areas, house, "the shed lights", at="office") == ok("light.shed")


@pytest.mark.parametrize(
    "entity,action",
    [
        ("the vacuum", "start_cleaning"),
        ("it", "warmer"),
        ("the heating", "turn_off"),
        ("", "cooler"),
    ],
)
def test_the_only_one_in_the_house_needs_no_room(entity, action):  # C5
    areas = {"office": "Office", "hall": "Hall"}
    house = {
        "vacuum.robbie": ("Robbie", "hall"),
        "climate.hall": ("Thermostat", "hall"),
        "light.desk": ("Desk lamp", "office"),
    }
    one = "vacuum.robbie" if action == "start_cleaning" else "climate.hall"
    assert _home(areas, house, entity, action, at="office") == ok(one)
    assert _home(areas, house, entity, action, room="office", at="office") == NOT_FOUND


def test_a_socket_found_by_its_kind_is_always_asked_about():  # C6
    areas = {"kitchen": "Kitchen"}
    house = {"switch.freezer": ("Freezer", "kitchen")}
    for entity in ("the plug", "the switches", "die Steckdose"):
        assert _home(areas, house, entity, at="kitchen") == which("switch.freezer"), entity
    assert _home(areas, house, "Freezer", at="kitchen") == ok("switch.freezer")


def test_a_rooms_own_word_makes_no_relay_a_light():  # C7
    areas = {"well": "Light Well"}
    house = {
        "switch.light_well_pump": ("Light well pump", "well"),
        "light.top": ("Top", "well"),
        "switch.well_lamp": ("Light Well lamp", "well"),
    }
    assert _home(areas, house, "the lights", at="well") == ok("light.top", "switch.well_lamp")


def test_the_whole_house_is_every_player_not_the_one_named_tv():  # C8
    areas = {"a": "A", "b": "B"}
    house = {"media_player.tv": ("TV", "a"), "media_player.x": ("Kitchen speaker", "b")}
    expect = ok("media_player.tv", "media_player.x")
    assert _home(areas, house, "the media everywhere", at="a") == expect
    plug = {"switch.radio": ("Radio", "a"), "media_player.b": ("Radio two", "b")}
    assert _home(areas, plug, "all the radio in the house", at="a")[1] != ("switch.radio",)


@pytest.mark.parametrize("kw", [{"at": "office"}, {"at": "office", "room": "kitchen"}])
def test_a_full_name_that_holds_a_rooms_name_does_not_ask(kw):  # C8
    areas = {"office": "Office", "kitchen": "Kitchen", "living": "Living Room"}
    house = {
        "switch.radio": ("Kitchen radio", "living"),
        "switch.other": ("Office radio", "office"),
    }
    assert _home(areas, house, "Kitchen radio", **kw) == ok("switch.radio")


@pytest.mark.parametrize(
    "entity,recent,expect",
    [
        ("alle davon", SOCKETS, ok("switch.coffee", "switch.iron", "switch.kettle")),
        ("it all", SOCKETS, ok("switch.coffee", "switch.iron", "switch.kettle")),
        ("those two", OFFERED, ok(*OFFICE)),
        ("yes, both", OFFERED, ok(*OFFICE)),
        ("ja bitte beide", OFFERED, ok(*OFFICE)),
        ("it please", TWO, ok(*OFFICE)),
        ("yes please", TWO, ok(*OFFICE)),  # C14
    ],
)
def test_more_words(entity, recent, expect):  # C10
    assert say(entity, "turn_on", recent=recent) == expect


@pytest.mark.parametrize(
    "entity", ["the volume", "die Lautstärke", "the volume of the TV", "die Helligkeit"]
)
def test_the_level_is_not_a_devices_name(entity):  # C10
    action = "brighter" if "Hell" in entity else "louder"
    status, ids = say(entity, action, at="living", states={"media_player.speaker": "playing"})
    assert status == "ok" and ids
    assert not targets._read(names.normalise(names.fold(entity))).name


def test_a_group_in_the_room_whose_members_are_all_elsewhere_is_asked_about():
    house = {"light.group": ("Group", "office"), "light.far": ("Far", "kitchen")}
    got = _home(AREAS, house, "the lights", at="office", groups={"light.group": ("light.far",)})
    assert got == which("light.group")


# -- changes after the second code review (C12 to C16) --------------------------------------


@pytest.mark.parametrize(
    "entity,at",
    [
        ("everything except the coffee machine and the fridge", "kitchen"),
        ("all lights except kitchen and hall", "living"),
        ("alle Lichter außer Küche und Bad", "living"),
        ("Alle Lichter AUSSER Küche", "living"),
        ("all the lights except the desk lamp and the ceiling light", "office"),
        ("the lights, but not the desk lamp", "office"),
        ("the lights without the desk lamp", "office"),
        ("all lights excluding the hall", "office"),
        ("alle Lichter ohne die Schreibtischlampe", "office"),
        ("die Lichter, nicht die Deckenlampe", "office"),
    ],
)
def test_a_word_that_takes_something_out_switches_nothing(entity, at):  # C12
    assert say(entity, at=at) == SAY_WHICH


def test_except_in_the_room_switches_nothing():  # C12
    assert say("lights", room="all except the kitchen") == SAY_WHICH


@pytest.mark.parametrize("entity", ["Not for guests lamp", "the not for guests lamp"])
def test_such_a_word_in_a_full_name_is_part_of_it(entity):  # C12
    house = {**HOUSE, "light.guests": ("Not for guests lamp", "office")}
    assert say(entity, house=house) == ok("light.guests")
    assert say(f"{entity} but not the desk lamp", house=house) == SAY_WHICH


CELLAR = {"cellar": "Keller", "kitchen": "Kitchen"}


@pytest.mark.parametrize(
    "entity,name,at",
    [
        ("die Steckdose", "Steckdose Gefriertruhe", "cellar"),
        ("die Steckdose im Keller", "Steckdose Gefriertruhe", "kitchen"),
        ("Kellersteckdose", "Steckdose Gefriertruhe", "kitchen"),
        ("the socket", "Fridge socket", "cellar"),
        ("the plug", "Fridge plug", "cellar"),
    ],
)
def test_the_only_socket_with_the_word_in_its_name_is_asked_about(entity, name, at):  # C13
    house = {"switch.freezer": (name, "cellar")}
    assert _home(CELLAR, house, entity, at=at) == which("switch.freezer")
    offered = Recent(("switch.freezer",), "offered")
    assert _home(CELLAR, house, entity, at=at, recent=offered) == ok("switch.freezer")


def test_a_socket_called_by_its_name_is_switched():  # C13
    house = {"switch.fridge": ("Fridge plug", "cellar")}
    assert _home(CELLAR, house, "the fridge plug", at="cellar") == ok("switch.fridge")


def test_a_radio_at_the_end_of_a_compound_counts():  # C3
    areas = {"kitchen": "Kitchen", "living": "Living Room"}
    house = {
        "media_player.tv": ("Living Room TV", "living"),
        "media_player.radio": ("Küchenradio", "kitchen"),
    }
    assert _home(areas, house, "das Radio", "louder", at="living") == which("media_player.radio")
    assert _home(areas, house, "das Radio", "louder", at="kitchen") == ok("media_player.radio")


def test_yes_is_the_kitchen_speaker_that_was_offered():  # C14
    areas = {"kitchen": "Kitchen", "living": "Living Room"}
    house = {
        "media_player.kitchen": ("Kitchen speaker", "kitchen"),
        "media_player.tv": ("Living Room TV", "living"),
        "media_player.living": ("Living speaker", "living"),
    }
    offered = Recent(("media_player.kitchen",), "offered")
    got = _home(areas, house, "yes", "louder", at="living", recent=offered)
    assert got == ok("media_player.kitchen")


def test_yes_is_the_one_bedroom_lamp_that_was_offered():  # C14
    offered = Recent(("light.bed_lamp",), "offered")
    assert say("yes", "dimmer", at="main", recent=offered) == ok("light.bed_lamp")


@pytest.mark.parametrize("action", ["turn_off", "dimmer"])
@pytest.mark.parametrize("entity", ["all of them", "both", "it", "yes", "these lights"])
def test_offered_in_this_turn_is_not_answered(entity, action):  # C15
    asked = Recent(("light.desk", "light.ceiling"), "asked")
    assert say(entity, action, recent=asked) == which(*OFFICE)


# -- changes after the second look at the repairs (C17) -------------------------------------


@pytest.mark.parametrize(
    "text,excepts",
    [
        ("dim all lights bis auf 80 Prozent", False),
        ("alle Lichter bis auf 80", False),
        ("alle Lichter bis auf  80% dimmen", False),
        ("alle Lichter bis auf Küche", True),
        ("all lights except 2", True),
    ],
)
def test_bis_auf_a_number_is_a_target(text, excepts):  # C22
    for pattern in (targets._TAKES_OUT, targets._EXCEPTS):
        assert targets._takes_out(text, {}, pattern) is excepts


@pytest.mark.parametrize(
    "entity",
    [
        "all the lights in the house apart from the kitchen and the hall",
        "alle Lichter bis auf Küche und Bad",
        "all the lights, keep the floor lamp on",
        "lights, leave the hall on",
        "alle Lichter, lass die Stehlampe an",
        "alle Lichter, aber die Stehlampe bleibt an",
        "all lights aside from the hall",
        "all lights other than the hall",
        "all lights with the exception of the hall",
        "all lights, leaving the hall",
        "alle Lichter abgesehen vom Flur",
        "alle Lichter mit Ausnahme vom Flur",
        "alle Lichter ausgenommen Flur",
    ],
)
def test_more_words_that_take_something_out(entity):  # C17
    assert say(entity, at="living") == SAY_WHICH


@pytest.mark.parametrize("name", ["Keep warm lamp", "Leave on lamp", "Bis auf Weiteres Lampe"])
def test_a_full_name_with_one_of_the_new_words_works(name):  # C17
    house = {**HOUSE, "light.odd": (name, "office")}
    assert say(f"the {name}", house=house) == ok("light.odd")


PLAYERS = ("media_player.speaker", "media_player.tv")
KITCHEN = ("light.kitchen_ceiling", "light.side1")


@pytest.mark.parametrize(
    "entity, action, at, expect",
    [
        ("Rollo runter", "close", "main", ok("cover.main")),
        ("Rollo hoch", "open", "main", ok("cover.main")),
        ("Rollo runter bitte", "close", "main", ok("cover.main")),
        ("lights off", "turn_off", "office", ok(*OFFICE)),
        ("Licht aus", "turn_off", "office", ok(*OFFICE)),
        ("Licht und Fernseher aus", "turn_off", "living", which(*PLAYERS)),
        ("Licht und TV aus", "turn_off", "living", ok("light.side4", "media_player.tv")),
        ("TV off", "turn_off", "living", ok("media_player.tv")),
        # the room at the end of a list still counts for every part
        (
            "Licht und Kettle in the kitchen aus",
            "turn_off",
            "office",
            ok(*KITCHEN, "switch.kettle"),
        ),
        ("the lamp on the desk", "turn_off", "office", ok("light.desk")),
    ],
)
def test_a_direction_word_at_the_end_is_dropped(entity, action, at, expect):  # C23
    assert say(entity, action, at=at) == expect


@pytest.mark.parametrize("name", ["Heizung an", "Always on"])
def test_a_full_name_that_ends_in_a_direction_word_works(name):  # C23
    house = {**HOUSE, "switch.named": (name, "office")}
    assert say(name, "turn_on", house=house) == ok("switch.named")
