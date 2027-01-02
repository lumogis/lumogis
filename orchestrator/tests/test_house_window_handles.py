# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-908: a tilted window is never told as closed, also when only a plain sensor knows it."""

from __future__ import annotations

import json
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
from services.house import names
from services.house import render_timeline
from services.house import service
from services.house.ha_client import StateRead
from services.house.registry import Registry
from services.house.state import render
from services.house.state import state_line
from tests._house_fakes import state

from tests import _house_fakes as fakes

CLOSED = "All windows that Home Assistant knows are closed"
HOUSE = [
    state("binary_sensor.study_window", "off", "Study Window", dc="window"),
    state("lock.porch", "locked", "Porch Lock"),
]
ENUM = {"dc": "enum", "options": ["open", "tilt", "closed"]}


def handle(said, eid="sensor.attic_window_handle", name="Attic Window Handle", **kw):
    return state(eid, said, name, **kw)


@pytest.fixture(autouse=True)
def _nobody(monkeypatch):
    monkeypatch.setattr(service, "member_first_names", lambda: frozenset())


def _asked(monkeypatch, *things, asked=(), **kw):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=[*HOUSE, *things]))
    return json.loads(render(service.read_state(list(asked), **kw)))


@pytest.mark.parametrize(
    "thing",
    [
        handle("tilted"),
        handle("tilt", "sensor.windowhandle_attic", "WindowHandle Attic"),  # EnOcean
        handle("tilt", "sensor.attic_grip", "Attic three way handle direction", **ENUM),  # Overkiz
        handle("tilted", "sensor.rhs_0815", "RHS 0815"),  # Homematic, never renamed
        handle("gekippt", "sensor.dachfenster", "Dachfenster"),
        handle("Tilted"),
        handle("tilted", "sensor.balkontuer", "Balkontür Griff"),
        state("binary_sensor.attic_tilt", "on", "Attic Tilt"),  # Z-Wave, beside a contact
        handle("open"),
        handle("open", "sensor.rhs_0815", "HM-Sec-RHS OEQ0815"),
        handle("open", "sensor.balkontuer", "Balkontür"),
        handle("offen", "sensor.kueche", "Drehgriff Küche"),
        handle("tilted", dc="enum", options=["shut", "open", "tilted"]),
        handle("opened", dc="enum", options=["closed", "tilted", "opened"]),
        handle("opened", "sensor.kueche", "Drehgriff Küche"),
        handle("Offenstellung", dc="enum", options=["zu", "gekippt", "Offenstellung"]),
        handle("kipp", "sensor.bad", "Fenstergriff Bad"),
        handle("auf", "sensor.bad", "Fenster Bad", dc="enum", options=["zu", "kipp", "auf"]),
        handle("gekippt", "sensor.bad", "Bad", dc="enum", options=["offen", "gekippt", "zu"]),
        handle("tilted", "sensor.fenstergriff_rollo", "Fenstergriff Rolloseite"),
        handle("unavailable", "sensor.rhs_0815", "HM-Sec-RHS OEQ0815"),
        handle("unknown"),
        handle("unavailable", "sensor.attic_grip", "Attic three way handle direction", **ENUM),
    ],
)
@pytest.mark.parametrize("asked", [(), ("windows",), ("everything",)])
@pytest.mark.parametrize("speaker", [False, True])
def test_a_tilted_or_unknown_window_is_told(monkeypatch, thing, asked, speaker):
    body = _asked(monkeypatch, thing, asked=asked, speaker_view=speaker)
    name = thing["attributes"]["friendly_name"]
    (line,) = {x for x in body.get("open_now", []) + body["things"] if x.startswith(f"{name} (")}
    words = line.split(": ", 1)[1]
    said = thing["state"].lower()
    if said in ("tilt", "tilted", "gekippt", "kipp"):
        assert words.startswith("tilted open")
    else:
        assert words.lower().startswith(("open", "offen", "auf", "offline", "state unknown"))
    assert CLOSED not in body.get("note", "")


def test_closed_handles_are_windows_too(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=[handle("closed"), HOUSE[1]]))
    body = json.loads(render(service.read_state(["windows"])))
    assert CLOSED in body["note"]
    assert any(line.startswith("Attic Window Handle (window): closed") for line in body["things"])


@pytest.mark.parametrize(
    "thing",
    [
        state("sensor.attic_window_battery", "unavailable", "Attic Window Battery", dc="battery"),
        state("sensor.windows_pc_cpu", "unavailable", "Windows PC CPU"),
        state("sensor.washer_vibration_action", "tilt", "Washer Vibration Action"),
        state("sensor.raffstore", "tilted", "Raffstore Status"),
        state("sensor.kuechenrollo", "tilted", "Küchenrollo"),
        state("sensor.oven_door", "open", "Oven Door"),
        state("sensor.pc_handle_count", "unavailable", "PC Handle Count"),
        state("sensor.angriffe", "unknown", "Angriffe"),
        state("sensor.x1", "unknown", "Fensterkontakt Batterie"),
        state("sensor.x1", "unavailable", "Zeitfenster"),
        state("sensor.x1", "unknown", "Next Watering Window"),
        state("sensor.x1", "open", "Fenster Rolläden"),
        state("sensor.x1", "open", "Fenster Markise"),
        state("sensor.pc_active_window", "unavailable", "PC Active Window"),
        state("sensor.pc_active_window", "Open", "PC Active Window"),
        state("sensor.oven", "open", "Oven Door", dc="enum", options=["open", "closed"]),
        state("sensor.zugriff", "unknown", "Letzter Zugriff"),
        state("sensor.window_blind", "open", "Window Blind"),
        state("sensor.mower", "tilted", "Mower", dc="enum", options=["ok", "tilted"]),
        state("sensor.desk_angle", "12", "Desk Tilt", unit_of_measurement="°"),
        state("binary_sensor.lamp_tilt", "on", "Lamp Tilt", dc="problem"),
    ],
)
def test_other_sensors_are_no_windows(monkeypatch, thing):
    ref = names.build_index([thing])[thing["entity_id"]]
    assert not names.tells_of_a_door(ref)
    assert CLOSED in _asked(monkeypatch, thing, asked=("windows",))["note"]


def test_a_shaken_machine_is_no_open_window(monkeypatch):
    mower = state("binary_sensor.mower_tilt", "on", "Mower Tilt")
    assert "Mower" not in json.dumps(_asked(monkeypatch, mower, asked=("windows",)))


def test_a_silent_sensor_called_after_a_window_stops_all_closed(monkeypatch):
    silent = state("sensor.kitchen_window", "unknown", "Kitchen Window")
    assert CLOSED not in _asked(monkeypatch, silent, asked=("windows",)).get("note", "")


def test_a_door_handle_is_no_window_and_both_rank_first():
    index = names.build_index(
        [
            handle("tilted", "sensor.balkontuer", "Balkontür Griff"),
            handle("closed", "sensor.outdoor_shed_handle", "Outdoor Shed Handle"),
        ]
    )
    assert [(r.device_class, r.rank) for r in index.values()] == [("opening", 0), ("window", 0)]


def test_at_a_speaker_a_members_window_stays_personal(monkeypatch):
    monkeypatch.setattr(service, "member_first_names", lambda: frozenset({"mira"}))
    window = handle("tilted", "sensor.mira_window_handle", "Mira Window Handle")
    body = _asked(monkeypatch, window, asked=("windows",), speaker_view=True)
    assert "Mira" not in json.dumps(body)
    assert "don't say that everything is closed" in body["note"] and CLOSED not in body["note"]


def test_a_handle_beside_an_excluded_camera_is_told(monkeypatch):
    window = handle("tilted", "sensor.yard_window_handle", "Yard Window Handle")
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=[*HOUSE, window]), excluded=("yard",))
    (line,) = json.loads(render(service.read_state(["windows"])))["open_now"]
    assert line.startswith("Yard Window Handle (window): tilted open")
    # Excluded by its own name it stays hidden, and that is said.
    own = ("yard window handle",)
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=[*HOUSE, window]), excluded=own)
    note = json.loads(render(service.read_state(["windows"])))["note"]
    assert "hidden" in note and CLOSED not in note


@pytest.mark.parametrize("asked", [["window"], []])
@pytest.mark.parametrize("speaker", [False, True])
def test_a_handle_is_a_window_of_its_room(monkeypatch, asked, speaker):
    windows = [handle("tilted"), handle("closed", "sensor.den_window_handle", "Den Window Handle")]
    reg = Registry(
        "full",
        {"a": "Attic", "d": "Den"},
        {"sensor.attic_window_handle": "a", "sensor.den_window_handle": "d"},
    )
    for room, said in (("attic", "tilted open"), ("den", "closed")):
        fakes.connect(monkeypatch, ha=fakes.FakeHA(states=windows), rooms=reg)
        body = json.loads(render(service.read_state(asked, room=room, speaker_view=speaker)))
        assert any(line.split(": ")[1].startswith(said) for line in body["things"])


@pytest.mark.parametrize(
    "name",
    [
        "Waschküche Fenster",
        "Washroom Window",
        "Kühlraum Fenster",
        "Ofenzimmer Fenster",
        "Last Window",
        "Lamellenfenster",
        "Shade House Window",
        "Window by the Dryer",
        "Beethoven Room Window",
        "Carolo Window",
        "Fenster Rolladenseite",
        "Kitchen Window Shade Side",
        "Waschküche Balkontür",
    ],
)
@pytest.mark.parametrize("said", ["open", "tilted"])
def test_a_room_named_like_a_machine_or_blind_keeps_its_window(monkeypatch, name, said):
    body = _asked(monkeypatch, handle(said, "sensor.x1", name), asked=("windows",))
    assert any(line.startswith(f"{name} (") for line in body["open_now"])
    assert CLOSED not in body["note"]


def test_a_door_with_its_words_in_a_list_is_told(monkeypatch):
    door = handle("offen", "sensor.x1", "Balkontür", dc="enum", options=["offen", "zu"])
    assert _asked(monkeypatch, door)["things"][0].startswith("Balkontür (opening): offen")


def test_a_speaker_never_reads_what_a_sensor_said_before_it_said_open(monkeypatch):
    """A program's title can be "Open"; the titles before it are private."""
    now = datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)
    eid, name = "sensor.den_window", "Den Window"
    said = [(3, "Letter to the doctor"), (2, "closed"), (1, "Open")]
    rows = [{"when": fakes.iso(now), "entity_id": eid, "name": name, "message": "doctor"}] + [
        {"when": fakes.iso(now - timedelta(hours=h)), "entity_id": eid, "name": name, "state": what}
        for h, what in said
    ]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=[state(eid, "open", name)], logbook=rows))
    spoken = service.read_timeline("today", now=now, speaker_view=True)
    told = render_timeline(spoken)
    assert "doctor" not in told and "Den Window" in told


def test_a_locked_handle_is_closed(monkeypatch):
    thing = handle("locked", dc="enum", options=["open", "closed", "locked"])
    assert CLOSED in _asked(monkeypatch, thing, asked=("windows",))["note"]


def test_the_state_of_a_handle_is_never_free_text():
    """Named a handle by one read, asked again by the next."""
    (ref,) = names.build_index([state("sensor.den_window", "Open", "Den Window")]).values()
    read = StateRead(ref.entity_id, "Letter to the doctor", None, None)
    now = datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)
    assert state_line(ref, read, timezone.utc, now).words == "state unknown"


@pytest.mark.parametrize("said", ["tilt_open", "Fenster offen", "rotated", "Offen "])
def test_a_handle_nobody_understands_stops_all_closed(monkeypatch, said):
    thing = handle(said, "sensor.bad_fenstergriff", "Bad Fenstergriff")
    assert CLOSED not in _asked(monkeypatch, thing, asked=("windows",)).get("note", "")


@pytest.mark.parametrize("name, said", [("Kitchen Window Signal", "good"), ("Den Window", "12")])
def test_what_a_contact_says_beside_its_state_does_not(monkeypatch, name, said):
    thing = state("sensor.x1", said, name)
    assert CLOSED in _asked(monkeypatch, thing, asked=("windows",))["note"]


def test_a_makers_own_word_stays_in_the_history():
    listed = handle("closed", dc="enum", options=["closed", "tilted", "Half_open"])
    index = names.build_index([listed])
    rows = [{"entity_id": listed["entity_id"], "state": s} for s in ("half_open", "a title")]
    log, hist = service._speaker_filter_rows(rows, [rows[::-1]], index, frozenset(), ())
    assert [r["state"] for r in log] == ["half_open"]
    assert hist == [[rows[0]]]


UNTYPED = [
    state("binary_sensor.dryer_running", "on", "Dryer Running"),
    state("binary_sensor.printer_online", "unavailable", "Printer Online"),
    state("binary_sensor.fridge_open", "on", "Fridge Open"),
    state("binary_sensor.klingel_kontakt", "unavailable", "Klingel Kontakt"),
    state("cover.den_rollladen", "open", "Den Rollladen", dc="shutter"),
]


@pytest.mark.parametrize("name", ["Shed Door", "Schuppentür", "Patio Slider", "Hoftor", "Mailbox"])
def test_untyped_sensors_of_other_things_leave_windows_closed(monkeypatch, name):
    """Every home has some; one of them is always on or offline."""
    door = state("binary_sensor.shed_door", "on", name, dc="door")
    assert CLOSED in _asked(monkeypatch, *UNTYPED, door, asked=("windows",))["note"]


@pytest.mark.parametrize(
    "name", ["Velux", "Attic Opening", "Dachluke Kontakt", "Loft Hatch", "Kellerluke"]
)
@pytest.mark.parametrize("said", ["on", "unavailable"])
def test_an_untyped_sensor_named_after_an_opening_stops_all_closed(monkeypatch, name, said):
    thing = state("binary_sensor.x1", said, name)
    assert CLOSED not in _asked(monkeypatch, thing, asked=("windows",)).get("note", "")


@pytest.mark.parametrize("name", ["Bad", "Loft Hatch", "Bedroom Contact", "Waschraum Kontakt"])
def test_a_contact_typed_door_that_no_name_calls_one_stops_all_closed(monkeypatch, name):
    for said, dc in (("on", "door"), ("unavailable", "door")):
        thing = state("binary_sensor.x1", said, name, dc=dc)
        assert CLOSED not in _asked(monkeypatch, thing, asked=("windows",)).get("note", "")


def test_a_door_is_no_window_also_while_a_window_is_open(monkeypatch):
    door = state("binary_sensor.shed_door", "on", "Shed Door", dc="door")
    note = _asked(monkeypatch, handle("tilted"), door, asked=("windows",))["note"]
    assert "An open door is not a window" in note and CLOSED not in note
    others = [
        state("lock.shed", "unlocked", "Shed Lock"),
        state("cover.den_blind", "open", "Den Blind", dc="blind"),
        state("cover.den_rollladen", "open", "Den Rollladen"),
        state("cover.shed_door_shutter", "open", "Shed Door Shutter", dc="shutter"),
        state("switch.garage_door_light", "on", "Garage Door Light"),
        state("binary_sensor.fridge", "on", "Fridge Door", dc="door"),
        state("alarm_control_panel.home", "triggered", "Home Alarm"),
    ]
    note = _asked(monkeypatch, handle("tilted"), *others, asked=("windows",)).get("note", "")
    assert "is not a window" not in note


@pytest.mark.parametrize(
    "door",
    [
        state("binary_sensor.hoftor", "on", "Hoftor", dc="door"),
        state("cover.garage", "open", "Garage Roller Shutter", dc="garage"),
    ],
)
def test_a_gate_and_a_garage_shutter_are_doors(monkeypatch, door):
    note = _asked(monkeypatch, handle("tilted"), door, asked=("windows",))["note"]
    assert "An open door is not a window" in note


def test_a_handle_takes_no_place_of_a_numeric_sensor():
    """Its changes stand in the log; only numbers need the history."""
    sensors = [state(f"sensor.t{i}", "21", f"T{i}", dc="temperature") for i in range(5)]
    index = names.build_index([handle("closed"), *sensors])
    ids, left_out = service._history_ids(list(index), index)
    assert ids == [s["entity_id"] for s in sensors] and left_out == 0
