# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Core's rules on an automation (ADR 454): off limits at the card and at the press, the words,
the device that starts it, the one-time number and what the press answers."""

from __future__ import annotations

import time
from uuid import uuid4

import httpx
import pytest
from models.house_automations import Automation
from models.house_automations import AutomationLines
from services.house import automations
from services.house import connection
from services.house.errors import HouseReadError
from tests._automation_house import house
from tests._automation_house import rooms

KITCHEN = rooms(Kitchen=("light.kitchen",))


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    connection.clear_cache()
    automations._tickets.clear()
    audits: list = []
    monkeypatch.setattr(automations, "write_audit", audits.append)
    yield audits
    connection.clear_cache()


@pytest.fixture
def audits(_clean):
    return _clean


def call(domain, service, *ids, **data):
    return {"domain": domain, "service": service, "entity_ids": list(ids), "data": data}


def automation(*actions, start=None, weekdays=()):
    start = dict(start or {"kind": "time", "at": "23:00"})
    if start["kind"] == "device":
        start.setdefault("for_minutes", 0)
    elif start["kind"] != "time":
        start.setdefault("offset_minutes", 0)
    return Automation(
        start=start,
        weekdays=list(weekdays),
        actions=list(actions) or [call("light", "turn_off", "light.kitchen")],
    )


def shown(a: Automation, reg=None) -> AutomationLines:
    """The words the card had, as Core makes them now."""
    return automations.lines(a, automations._load_house(time.monotonic() + 20, fresh=True))


def press(a: Automation, lines: AutomationLines | None = None, request_id=None) -> str:
    lines = lines or AutomationLines(when="x", does=["y"])
    return automations.save("u1", request_id or uuid4(), a, lines)


def refused(a: Automation, lines: AutomationLines | None = None) -> str:
    with pytest.raises(automations.SaveError) as got:
        press(a, lines)
    return got.value.code


def wishes(*spec):
    return [automations.Wish(action, value, device, "") for action, device, value in spec]


def make(*spec, start=None, weekdays=(), said="x"):
    return automations.prepare(
        start or _time(),
        list(weekdays),
        wishes(*spec),
        said,
        deadline=time.monotonic() + 12,
    )[:2]


def _time(at="23:00"):
    from models.house_automations import TimeStart

    return TimeStart(kind="time", at=at)


def cannot(*spec, **kw) -> str:
    with pytest.raises(automations.Cannot) as got:
        make(*spec, **kw)
    return got.value.code


# -- off limits, never an action ------------------------------------------------------------

#: What must never be an action: at the press these are the calls a request could name.
OFF_LIMITS_CALLS = {
    "lock": call("lock", "unlock", "lock.front_door"),
    "lock-lock": call("lock", "lock", "lock.front_door"),
    "lock-as-light": call("light", "turn_off", "lock.front_door"),
    "alarm": call("alarm_control_panel", "alarm_disarm", "alarm_control_panel.house"),
    "garage-switch": call("switch", "turn_on", "switch.garage_door_opener"),
    "garage-switch-off": call("switch", "turn_off", "switch.garage_door_opener"),
    "garage-cover": call("cover", "open_cover", "cover.garage_door"),
    "garage-cover-close": call("cover", "close_cover", "cover.garage_door"),
    "door-cover": call("cover", "open_cover", "cover.hall_door"),
    "admin-on": call("switch", "turn_on", "switch.freezer"),
    "admin-off": call("switch", "turn_off", "switch.freezer"),
    "script": call("script", "turn_on", "script.open_all"),
    "scene": call("scene", "turn_on", "scene.night"),
    "automation": call("automation", "turn_off", "automation.other"),
    "homeassistant": call("homeassistant", "turn_on", "light.kitchen"),
    "toggle": call("light", "toggle", "light.kitchen"),
    "data-entity": call("light", "turn_on", "light.kitchen", entity_id=1),
    "data-code": call("light", "turn_on", "light.kitchen", code=1),
    "group-with-garage": call("switch", "turn_on", "switch.bad_group"),
    "group": call("switch", "turn_on", "switch.group"),
    "beside-allowed": call("switch", "turn_on", "switch.fan_plug", "switch.freezer"),
}


@pytest.mark.parametrize("name", OFF_LIMITS_CALLS)
def test_press_never_saves_it(monkeypatch, audits, name):
    fake = house(monkeypatch)
    action = OFF_LIMITS_CALLS[name]
    a = automation(action)
    # Whatever words the request brings, the right ones included where Core can make them.
    try:
        lines = shown(a)
    except (KeyError, HouseReadError):
        lines = None
    assert refused(a, lines) in ("off_limits", "refused", "changed")
    assert fake.tickets == [] and audits == [] and automations._tickets == {}


@pytest.mark.parametrize(
    "name",
    [
        n
        for n in OFF_LIMITS_CALLS
        if n.startswith(("lock", "alarm", "garage", "door", "admin", "beside", "group-"))
    ],
)
def test_press_says_off_limits(monkeypatch, name):
    house(monkeypatch)
    a = automation(OFF_LIMITS_CALLS[name])
    assert refused(a, shown(a)) == "off_limits"


def test_press_refuses_the_whole_for_one_off_limits_action(monkeypatch):
    fake = house(monkeypatch)
    a = automation(call("light", "turn_off", "light.kitchen"), OFF_LIMITS_CALLS["admin-off"])
    assert refused(a, shown(a)) == "off_limits" and fake.tickets == []


@pytest.mark.parametrize(
    "spec",
    [
        ("turn_off", "front door", None),
        ("turn_on", "front door lock", None),
        ("open", "front door", None),
        ("turn_on", "house alarm", None),
        ("turn_on", "garage door opener", None),
        ("turn_off", "garage door opener", None),
        ("open", "big door", None),
        ("close", "big door", None),
        ("open", "hall shutter", None),
        ("turn_on", "freezer", None),
        ("turn_off", "freezer", None),
        ("turn_on", "open all", None),
        ("turn_on", "night scene", None),
        ("turn_off", "other automation", None),
        ("turn_on", "mixed plugs", None),
        ("turn_on", "switch.garage_door_opener", None),
        ("turn_off", "switch.freezer", None),
        ("open", "cover.garage_door", None),
    ],
)
def test_no_card_for_it(monkeypatch, spec):
    fake = house(monkeypatch)
    cannot(spec)
    assert fake.posts == []
    # Half a wish is worse than none: the allowed light beside it makes no card either.
    cannot(("turn_off", "kitchen light", None), spec)


@pytest.mark.parametrize("device", ["garage door opener", "freezer", "mixed plugs", "big door"])
def test_card_says_off_limits(monkeypatch, device):
    house(monkeypatch)
    action = "open" if device == "big door" else "turn_on"
    assert cannot((action, device, None)) == "off_limits"


def test_no_card_for_more_than_twenty_devices(monkeypatch):
    from tests._house_fakes import state

    many = [state(f"light.spot_{n}", "off", f"Spot {n}") for n in range(21)]
    house(monkeypatch, states=many)
    cannot(("turn_off", "spot", None))


# -- the press --------------------------------------------------------------------------------


def test_saved_with_ticket_only_once_and_audited(monkeypatch, audits):
    fake = house(monkeypatch, rooms=KITCHEN, component=automations.redeem)
    a = automation()
    request_id = uuid4()
    assert press(a, shown(a), request_id) == "saved"
    [sent] = [r for r in fake.posts]
    assert sent.url.params.get("return_response") == ""
    assert set(__import__("json").loads(sent.content)) == {"ticket"}
    [payload] = fake.saved
    assert payload == {
        "v": 1,
        "id": f"lumogis_{request_id.hex}",
        "alias": "Turn off Kitchen light, every day at 23:00",
        "description": "Made in Lumogis.",
        "start": {"kind": "time", "at": "23:00"},
        "weekdays": [],
        "actions": [call("light", "turn_off", "light.kitchen")],
    }
    assert automations.redeem(fake.tickets[0]) is None  # once only
    [audit] = audits
    assert audit.action_name == "__house_automation__.saved" and audit.user_id == "u1"
    assert "light.kitchen" in audit.input_summary and "Kitchen light" not in audit.input_summary


def test_already_saved(monkeypatch, audits):
    house(monkeypatch, result="already")
    a = automation()
    assert press(a, shown(a)) == "already"


def test_ticket_is_gone_when_the_call_ends(monkeypatch):
    fake = house(monkeypatch)  # a component that never fetches
    a = automation()
    press(a, shown(a))
    assert automations._tickets == {} and len(fake.tickets[0]) == 43


def test_ticket_expires_and_unknown_is_none(monkeypatch):
    ticket = automations._issue({"a": 1})
    now = time.monotonic()
    monkeypatch.setattr(automations.time, "monotonic", lambda: now + 31)
    assert automations.redeem(ticket) is None
    assert automations.redeem("x" * 43) is None


def test_each_ticket_has_its_own_automation():
    one, two = automations._issue({"n": 1}), automations._issue({"n": 2})
    assert automations.redeem(two) == {"n": 2} and automations.redeem(one) == {"n": 1}


@pytest.mark.parametrize(
    ("result", "status", "code"),
    [
        ("no_ticket", 409, "not_fetched"),
        ("refused", 409, "refused"),
        ("not_editable", 409, "not_editable"),
        ("not_loaded", 409, "not_editable"),
        ("failed", 504, "save_unknown"),
        ("nonsense", 504, "save_unknown"),
        (500, 504, "save_unknown"),
        (400, 409, "refused"),
        (httpx.ReadTimeout("x"), 504, "save_unknown"),
    ],
)
def test_what_the_component_answers(monkeypatch, audits, result, status, code):
    house(monkeypatch, result=result)
    a = automation()
    with pytest.raises(automations.SaveError) as got:
        press(a, shown(a))
    assert (got.value.status, got.value.code) == (status, code)
    unknown = ['{"result": "unknown"}'] if code == "save_unknown" else []
    assert [a.result_summary for a in audits] == unknown and automations._tickets == {}


def test_component_missing(monkeypatch):
    fake = house(monkeypatch, has_component=False)
    a = automation()
    assert refused(a, shown(a)) == "component_missing" and fake.posts == []


def test_lines_differ(monkeypatch):
    fake = house(monkeypatch)
    a = automation()
    lines = shown(a)
    for other in (
        lines.model_copy(update={"when": "Every day at 22:00"}),
        lines.model_copy(update={"does": ["Turn off Hall light"]}),
    ):
        assert refused(a, other) == "changed"
    assert fake.posts == []


def test_renamed_since(monkeypatch):
    fake = house(monkeypatch)
    a = automation()
    lines = shown(a)
    fake.states[0]["attributes"]["friendly_name"] = "Cellar light"
    assert refused(a, lines) == "changed"


def test_device_gone(monkeypatch):
    fake = house(monkeypatch)
    a = automation()
    lines = shown(a)
    del fake.states[0]
    assert refused(a, lines) == "changed"


def test_off_limits_since_the_card(monkeypatch):
    fake = house(monkeypatch)
    a = automation()
    lines = shown(a)
    monkeypatch.setattr(
        automations.ha_write, "admin_off_limits_ids", lambda: frozenset({"light.kitchen"})
    )
    assert refused(a, lines) == "off_limits" and fake.posts == []


def test_hidden_by_an_excluded_camera(monkeypatch):
    fake = house(monkeypatch, excluded=("drive",))
    hidden = automation(
        start={"kind": "device", "entity_id": "binary_sensor.drive_motion", "to": "on"}
    )
    assert refused(hidden) == "changed" and fake.posts == []


@pytest.mark.parametrize(
    "start",
    [
        {"kind": "device", "entity_id": "sensor.temp", "to": "on"},
        {"kind": "device", "entity_id": "binary_sensor.back_door", "to": "locked"},
        {"kind": "device", "entity_id": "lock.front_door", "to": "open"},
        {"kind": "device", "entity_id": "light.kitchen", "to": "off"},  # also switched
    ],
)
def test_press_refuses_a_start(monkeypatch, start):
    fake = house(monkeypatch)
    a = automation(start=start)
    try:
        lines = shown(a)
    except KeyError:
        lines = None
    assert refused(a, lines) == "refused" and fake.posts == []


def test_a_lock_may_start_it(monkeypatch):
    house(monkeypatch)
    a = automation(start={"kind": "device", "entity_id": "lock.front_door", "to": "unlocked"})
    assert press(a, shown(a)) == "saved"


def test_press_needs_the_house(monkeypatch):
    house(monkeypatch, fail={"/api/states": 500})
    with pytest.raises(HouseReadError):
        press(automation())


# -- the words --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "days", "when"),
    [
        ({"kind": "time", "at": "23:00"}, [], "Every day at 23:00"),
        (
            {"kind": "time", "at": "06:30"},
            ["mon", "tue", "wed", "thu", "fri"],
            "Monday to Friday at 06:30",
        ),
        ({"kind": "time", "at": "09:00"}, ["sat", "sun"], "Every weekend at 09:00"),
        ({"kind": "time", "at": "09:00"}, ["mon", "fri"], "Every Monday and Friday at 09:00"),
        (
            {"kind": "time", "at": "09:00"},
            ["mon", "wed", "sun"],
            "Every Monday, Wednesday and Sunday at 09:00",
        ),
        ({"kind": "sunset"}, [], "Every day at sunset"),
        ({"kind": "sunrise", "offset_minutes": -30}, [], "Every day, 30 minutes before sunrise"),
        (
            {"kind": "sunset", "offset_minutes": 1},
            ["sat", "sun"],
            "Every weekend, 1 minute after sunset",
        ),
        (
            {"kind": "device", "entity_id": "binary_sensor.back_door", "to": "on"},
            [],
            "When Back door is opened",
        ),
        (
            {
                "kind": "device",
                "entity_id": "binary_sensor.back_door",
                "to": "off",
                "for_minutes": 20,
            },
            [],
            "When Back door has been closed for 20 minutes",
        ),
        (
            {"kind": "device", "entity_id": "binary_sensor.hall_motion", "to": "on"},
            ["mon"],
            "When Hall motion sees motion, on Mondays",
        ),
        (
            {
                "kind": "device",
                "entity_id": "binary_sensor.hall_motion",
                "to": "off",
                "for_minutes": 5,
            },
            [],
            "When Hall motion has seen no motion for 5 minutes",
        ),
        (
            {"kind": "device", "entity_id": "cover.blind", "to": "closed"},
            ["sat", "sun"],
            "When Office blind is closed, at weekends",
        ),
        (
            {"kind": "device", "entity_id": "lock.front_door", "to": "locked"},
            [],
            "When Front door is locked",
        ),
        (
            {"kind": "device", "entity_id": "light.hall", "to": "on"},
            [],
            "When Hall light is switched on",
        ),
    ],
)
def test_when_line(monkeypatch, start, days, when):
    house(monkeypatch)
    assert shown(automation(start=start, weekdays=days)).when == when


@pytest.mark.parametrize(
    ("action", "line"),
    [
        (call("light", "turn_on", "light.kitchen"), "Turn on Kitchen light (Kitchen)"),
        (
            call("light", "turn_on", "light.kitchen", brightness_pct=30),
            "Set Kitchen light (Kitchen) to 30 percent brightness",
        ),
        (
            call("fan", "set_percentage", "fan.bedroom", percentage=50),
            "Set the speed of Bedroom fan to 50 percent",
        ),
        (
            call("climate", "set_temperature", "climate.living", temperature=21.5),
            "Set Living heating to 21.5 degrees",
        ),
        (
            call("media_player", "volume_set", "media_player.tv", volume_level=0.4),
            "Set the volume of Television to 40 percent",
        ),
        (call("cover", "close_cover", "cover.blind"), "Close Office blind"),
        (call("vacuum", "return_to_base", "vacuum.robo"), "Send Robot home"),
        (
            call("light", "turn_off", "light.kitchen", "light.hall"),
            "Turn off Kitchen light (Kitchen) and Hall light",
        ),
    ],
)
def test_does_line(monkeypatch, action, line):
    house(monkeypatch, rooms=KITCHEN)
    assert shown(automation(action)).does == [line]


def test_two_devices_that_look_the_same_get_their_ids(monkeypatch):
    from tests._house_fakes import state

    house(monkeypatch, states=[state("light.a", "off", "Lamp"), state("light.b", "off", "Lamp")])
    assert shown(automation(call("light", "turn_off", "light.a"))).does == [
        "Turn off Lamp (light.a)"
    ]


def test_a_name_never_carries_a_template(monkeypatch):
    from tests._house_fakes import state

    fake = house(
        monkeypatch,
        states=[state("light.a", "off", "{{ states('x') }}\n{% x %}")],
        component=automations.redeem,
    )
    a = automation(call("light", "turn_off", "light.a"))
    press(a, shown(a))
    assert "{" not in fake.saved[0]["alias"] and "\n" not in fake.saved[0]["alias"]


# -- the card ---------------------------------------------------------------------------------


def test_card(monkeypatch):
    fake = house(monkeypatch, rooms=KITCHEN)
    a, lines = make(("turn_off", "kitchen light", None))
    assert lines == AutomationLines(
        when="Every day at 23:00", does=["Turn off Kitchen light (Kitchen)"]
    )
    assert a.actions[0].entity_ids == ["light.kitchen"] and fake.posts == []


def test_an_offline_or_unknown_device_makes_no_card(monkeypatch):
    fake = house(monkeypatch)
    assert cannot(("turn_off", "submarine", None)) == "unknown_device"
    fake.states[0]["state"] = "unavailable"
    assert cannot(("turn_off", "kitchen light", None)) == "offline"


def test_which_one_names_them(monkeypatch):
    house(monkeypatch)
    with pytest.raises(automations.Cannot) as got:
        make(("turn_on", "light", None))
    assert got.value.code == "which" and len(got.value.choices) > 1


def test_a_group_becomes_its_devices(monkeypatch):
    from tests._automation_house import STATES

    house(monkeypatch, states=[s for s in STATES if s["entity_id"] != "switch.bad_group"])
    a, _ = make(("turn_on", "switch.group", None))
    assert a.actions[0].entity_ids == ["switch.fan_plug"]


def test_no_card_without_the_component(monkeypatch):
    house(monkeypatch, has_component=False)
    assert cannot(("turn_off", "kitchen light", None)) == "component_missing"


def test_all_seven_days_is_every_day(monkeypatch):
    house(monkeypatch)
    days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    assert make(("turn_off", "kitchen light", None), weekdays=days)[0].weekdays == []


def _starts(change, device, *, room="", said=None, minutes=0, monkeypatch=None, **kw):
    house(monkeypatch, **kw)
    wish = automations.DeviceWish(change, device, room, minutes)
    h = automations._load_house(time.monotonic() + 12, fresh=False)
    ref, to = automations.trigger_ref(wish, said or f"when the {device} {change}", h)
    return ref.entity_id, to


@pytest.mark.parametrize(
    ("change", "device", "said", "got"),
    [
        ("opens", "back door", None, ("binary_sensor.back_door", "on")),
        ("closes", "back door", None, ("binary_sensor.back_door", "off")),
        ("opens", "office blind", None, ("cover.blind", "open")),
        ("closes", "office blind", None, ("cover.blind", "closed")),
        ("motion", "hall motion", "motion in the hall", ("binary_sensor.hall_motion", "on")),
        ("turns_on", "hall light", None, ("light.hall", "on")),
        ("turns_off", "bedroom fan", None, ("fan.bedroom", "off")),
        ("locks", "front door", "when the front door is locked", ("lock.front_door", "locked")),
        ("unlocks", "front door", "when the front door unlocks", ("lock.front_door", "unlocked")),
        ("unlocks", "back door", "wenn die Hintertür aufgeht", ("binary_sensor.back_door", "on")),
        ("locks", "back door", "when the back door shuts", ("binary_sensor.back_door", "off")),
        ("opens", "the hall", "movement in the hall", ("binary_sensor.hall_motion", "on")),
    ],
)
def test_start_device(monkeypatch, change, device, said, got):
    reg = rooms(Hall=("binary_sensor.hall_motion", "light.hall"))
    room = "hall" if device == "the hall" else ""
    device = "" if room else device
    assert (
        _starts(change, device, room=room, said=said or "x", monkeypatch=monkeypatch, rooms=reg)
        == got
    )


@pytest.mark.parametrize(
    ("change", "device"),
    [
        ("opens", "submarine"),
        ("opens", "kitchen light"),
        ("none", "back door"),
        ("locks", "toaster"),
    ],
)
def test_start_device_not_found(monkeypatch, change, device):
    with pytest.raises(automations.Cannot) as got:
        _starts(change, device, said=f"lock {device}", monkeypatch=monkeypatch)
    assert got.value.code == "start_unknown"


def test_start_device_hidden_by_a_camera_is_unseen(monkeypatch):
    with pytest.raises(automations.Cannot):
        _starts("motion", "driveway motion", monkeypatch=monkeypatch, excluded=("drive",))


def test_start_device_several_asks(monkeypatch):
    with pytest.raises(automations.Cannot) as got:
        _starts("turns_on", "light", monkeypatch=monkeypatch)
    assert got.value.code == "start_which"
    assert sorted(got.value.choices) == ["Hall light", "Kitchen light"]


def test_start_also_switched_is_refused(monkeypatch):
    house(monkeypatch)
    wish = automations.DeviceWish("turns_on", "kitchen light", "", 0)
    with pytest.raises(automations.Cannot) as got:
        automations.prepare(
            wish,
            [],
            wishes(("turn_on", "kitchen light", None)),
            "x",
            deadline=time.monotonic() + 12,
        )
    assert got.value.code == "start_is_action"


# -- the rooms, read afresh ------------------------------------------------------------------


def test_the_press_reads_the_rooms_again(monkeypatch):
    """A relay moved to the garage after the card was made is off limits at the press."""
    from services.house import registry

    fake = house(monkeypatch, rooms=rooms(Garage=("light.kitchen",)))
    now, kept = registry.load(None), rooms(Kitchen=("light.kitchen",))
    lists = {"now": kept}
    monkeypatch.setattr(registry, "forget", lambda conn: lists.update(now=now))
    monkeypatch.setattr(registry, "load", lambda conn, deadline=None: lists["now"])
    a = automation(call("light", "turn_off", "light.kitchen"))
    lines = automations.lines(a, automations._load_house(time.monotonic() + 20, fresh=False))
    assert "Kitchen" in lines.does[0]
    assert refused(a, lines) in ("off_limits", "changed") and fake.tickets == []
    assert lists["now"] is now


def test_nothing_lasting_without_the_room_lists(monkeypatch):
    fake = house(monkeypatch)
    a = automation()
    lines = shown(a)
    house(monkeypatch, rooms=None)
    with pytest.raises(HouseReadError):
        press(a, lines)
    assert fake.tickets == []


@pytest.mark.parametrize(
    ("entity", "to", "service"),
    [("light.kitchen", "on", "turn_off"), ("cover.blind", "open", "close_cover")],
)
def test_a_start_device_may_be_switched_back(monkeypatch, entity, to, service):
    """ "When it has been on for 30 minutes, turn it off": it ends what was waited for."""
    house(monkeypatch)
    domain = entity.split(".")[0]
    start = {"kind": "device", "entity_id": entity, "to": to, "for_minutes": 30}
    a = automation(call(domain, service, entity), start=start)
    assert press(a, shown(a)) == "saved"


@pytest.mark.parametrize(
    ("entity", "to", "service"),
    [
        ("light.kitchen", "off", "turn_off"),
        ("light.kitchen", "off", "turn_on"),
        ("light.kitchen", "on", "turn_on"),
        ("cover.blind", "closed", "close_cover"),
        ("cover.blind", "open", "open_cover"),
    ],
)
def test_a_start_device_may_not_be_switched_otherwise(monkeypatch, entity, to, service):
    house(monkeypatch)
    start = {"kind": "device", "entity_id": entity, "to": to, "for_minutes": 30}
    a = automation(call(entity.split(".")[0], service, entity), start=start)
    assert refused(a, shown(a)) == "refused"
