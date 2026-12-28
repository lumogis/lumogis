# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What a speaker may hear: an allowlist over the house reads (LUM-907, P1–P4)."""

import json
from datetime import datetime
from datetime import timezone

import pytest
import services.house as house
from services.house import names
from services.house import service
from tests._house_fakes import event
from tests._house_fakes import iso
from tests._house_fakes import state

from tests import _house_fakes as fakes

NOW = datetime(2026, 12, 23, 3, 30, tzinfo=timezone.utc)
NIGHT = datetime(2026, 12, 22, 20, 44, tzinfo=timezone.utc)
FIRST = frozenset({"anna", "ben", "zoe"})

STATES = [
    state("person.anna", "home", "Anna"),
    state("device_tracker.anna_phone", "home", "Anna phone"),
    state("calendar.family", "off", "Family"),
    state("todo.shopping", "3", "Shopping"),
    state(
        "sensor.anna_phone_geocoded_location",
        "Main St",
        "Anna phone geocoded location",
        dc="timestamp",
    ),
    state("sensor.ben_room", "kitchen", "Ben room", dc="temperature"),
    state("binary_sensor.anna_phone_wifi", "on", "Anna phone wifi", dc="door"),
    state("binary_sensor.bedroom_motion", "on", "Bedroom motion", dc="motion"),
    state("binary_sensor.lounge_occupancy", "on", "Lounge occupancy", dc="occupancy"),
    state("sensor.stamp", "2026", "Stamp", dc="timestamp"),
    state("light.kitchen", "on", "Kitchen light"),
    state("binary_sensor.front_door", "off", "Front door", dc="door"),
    state(
        "sensor.lounge_temperature",
        "21.5",
        "Lounge temperature",
        dc="temperature",
        unit_of_measurement="°C",
    ),
    state("lock.front_door", "locked", "Front door lock"),
    state("media_player.tv", "playing", "TV", media_title="Secret show", media_artist="X"),
]


def ref(eid, name="", dc=None):
    return names.EntityRef(
        eid, name or eid.split(".", 1)[1].replace("_", " "), eid.split(".", 1)[0], dc, 2
    )


@pytest.fixture(autouse=True)
def first_names(monkeypatch):
    monkeypatch.setattr(service, "member_first_names", lambda: FIRST)


def test_p3_the_allowlist():
    hidden = [
        ref("calendar.family"),
        ref("todo.shopping"),
        ref("person.anna"),
        ref("device_tracker.x"),
        ref("zone.home"),
        ref("sensor.anna_phone_geocoded_location", dc="temperature"),
        ref("sensor.ben_room", dc="temperature"),
        ref("binary_sensor.anna_phone_wifi", dc="door"),
        ref("sensor.stamp", dc="timestamp"),
        ref("binary_sensor.bedroom_motion", dc="motion"),
        ref("binary_sensor.lounge_occupancy", dc="occupancy"),
        ref("sensor.no_class"),
        ref("automation.x"),
        ref("script.x"),
        ref("sensor.zoe_battery", name="Zoë battery", dc="battery"),
    ]
    shown = [
        ref("light.kitchen"),
        ref("binary_sensor.front_door", dc="door"),
        ref("sensor.lounge_temperature", dc="temperature"),
        ref("lock.front_door"),
        ref("media_player.tv"),
        ref("alarm_control_panel.house"),
        ref("weather.home"),
    ]
    assert [r.entity_id for r in hidden if service.speaker_readable(r, FIRST)] == []
    assert all(service.speaker_readable(r, FIRST) for r in shown)


def test_p1_a_named_person_has_no_line_and_a_note(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES))
    spoken = service.read_state(["anna"], now=NOW, speaker_view=True)
    assert spoken.lines == [] and service.NOTE_PERSONAL in spoken.notes and spoken.not_found == []
    web = service.read_state(["anna"], now=NOW)
    assert any(ln.entity_id == "person.anna" for ln in web.lines)
    assert service.NOTE_PERSONAL not in web.notes


def test_p1_readable_things_still_answer_and_a_media_title_is_never_read(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES))
    r = service.read_state(
        ["kitchen light", "tv", "lounge temperature"], now=NOW, speaker_view=True
    )
    assert sorted(ln.entity_id for ln in r.lines) == [
        "light.kitchen",
        "media_player.tv",
        "sensor.lounge_temperature",
    ]
    assert "Secret" not in house.render_state(r)


def test_p1_the_summary_is_filtered_too(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES))
    r = service.read_state(None, now=NOW, speaker_view=True)
    assert {ln.entity_id for ln in r.lines} <= {"lock.front_door", "binary_sensor.front_door"}
    assert r.lines


def test_p4_motion_occupancy_and_every_camera_event_are_gone(monkeypatch):
    rows = [
        {
            "when": iso(NIGHT),
            "name": "Bedroom motion",
            "entity_id": "binary_sensor.bedroom_motion",
            "state": "on",
        },
        {
            "when": iso(NIGHT),
            "name": "Lounge occupancy",
            "entity_id": "binary_sensor.lounge_occupancy",
            "state": "on",
        },
        {"when": iso(NIGHT), "name": "Anna", "entity_id": "person.anna", "state": "home"},
        {"when": iso(NIGHT), "name": "Porch", "entity_id": "light.porch", "state": "on"},
        {"when": iso(NIGHT), "name": "Started", "domain": "homeassistant", "message": "started"},
    ]
    ha = fakes.FakeHA(states=STATES + [state("light.porch", "on", "Porch")], logbook=rows)
    fr = fakes.FakeFrigate(events=[event("front_door", "person", NIGHT, zones=["porch"])])
    fakes.connect(monkeypatch, ha=ha, frigate=fr)
    spoken = json.loads(
        house.render_timeline(service.read_timeline("overnight", now=NOW, speaker_view=True))
    )
    assert spoken["lines"] == ["02:14 Porch: turned on"]
    assert spoken["cameras"] == "not_asked" and service.NOTE_PERSONAL in spoken["note"]
    assert fr.requests == []  # not one camera read
    web = json.loads(house.render_timeline(service.read_timeline("overnight", now=NOW)))
    text = " ".join(web["lines"])
    assert "Bedroom motion" in text and "Anna" in text and "camera" in text


def test_p2_asking_about_a_person_or_a_camera_label_reads_nothing(monkeypatch):
    ha = fakes.FakeHA(states=STATES)
    fr = fakes.FakeFrigate(events=[event("front_door", "person", NIGHT)])
    fakes.connect(monkeypatch, ha=ha, frigate=fr)
    for about in ("anna", "person"):
        body = json.loads(
            house.render_timeline(
                service.read_timeline("overnight", about, now=NOW, speaker_view=True)
            )
        )
        assert body["lines"] == [] and service.NOTE_PERSONAL in body["note"], about
    assert fr.requests == []
    assert not [r for r in ha.requests if "logbook" in r.url.path or "history" in r.url.path]


def test_an_unknown_thing_is_still_just_not_found(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES))
    body = json.loads(
        house.render_timeline(
            service.read_timeline("overnight", "toaster oven", now=NOW, speaker_view=True)
        )
    )
    assert body["not_found"] == ["toaster oven"]
    assert service.NOTE_PERSONAL not in body.get("note", "")  # missing, not personal


def test_member_first_names_are_folded_and_fail_closed(monkeypatch):
    from services import users

    class U:
        def __init__(self, name, email, disabled=False):
            self.display_name, self.email, self.disabled = name, email, disabled

    monkeypatch.undo()
    monkeypatch.setattr(
        users,
        "list_users",
        lambda: [
            U("Zoë Park", "z@x.io"),
            U(None, "anna.smith@x.io"),
            U("Al", "a@x.io"),
            U("Gone Person", "g@x.io", True),
        ],
    )
    assert service.member_first_names() == frozenset({"zoe", "anna"})

    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(users, "list_users", boom)
    with pytest.raises(service.HouseReadError):
        service.member_first_names()


# -- LUM-1120: "everything asked about was personal" -------------------------------------------


def test_note_personal_does_not_offer_a_phone():
    assert "phone" not in service.NOTE_PERSONAL


def test_p5_only_personal_things_asked_marks_personal_only(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES))
    r = service.read_state(["anna"], now=NOW, speaker_view=True)
    assert r.lines == [] and service.NOTE_PERSONAL in r.notes
    assert r.personal_only is True


def test_p6_a_mixed_ask_is_not_personal_only(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES))
    r = service.read_state(["kitchen light", "anna"], now=NOW, speaker_view=True)
    assert [ln.entity_id for ln in r.lines] == ["light.kitchen"]
    assert r.personal_only is False


def test_p6b_a_personal_name_beside_a_missing_one_is_not_personal_only(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES))
    r = service.read_state(["anna", "zorbulator"], now=NOW, speaker_view=True)
    assert r.personal_only is False and r.not_found == ["zorbulator"]


def test_p6c_the_summary_never_marks_personal_only(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES))
    assert service.read_state(None, now=NOW, speaker_view=True).personal_only is False


@pytest.mark.parametrize("about", ["cameras", "the camera", "person", "frigate"])
def test_p7_camera_questions_are_personal_only_whatever_the_cameras_are_called(monkeypatch, about):
    fr = fakes.FakeFrigate(events=[event("front_door", "person", NIGHT)])
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES), frigate=fr)
    r = service.read_timeline("overnight", about, now=NOW, speaker_view=True)
    assert r.items == [] and r.personal_only is True
    assert fr.requests == []


@pytest.mark.parametrize("about", ["cameras", "the camera", "frigate"])
def test_p7_a_failed_index_still_yields_personal_only_for_camera_words(monkeypatch, about):
    from services.house.ha_client import HAClient

    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES))

    def down(self, *a, **kw):
        from services.house.errors import HouseReadError

        raise HouseReadError("unreachable")

    monkeypatch.setattr(HAClient, "states_index", down)
    r = service.read_timeline("overnight", about, now=NOW, speaker_view=True)
    assert r.personal_only is True


def test_p7c_a_readable_device_named_camera_is_not_personal(monkeypatch):
    states = STATES + [state("switch.camera_plug", "on", "Camera plug")]
    rows = [
        {
            "when": iso(NIGHT),
            "name": "Camera plug",
            "entity_id": "switch.camera_plug",
            "state": "on",
        }
    ]
    ha = fakes.FakeHA(states=states, logbook=rows)
    fakes.connect(monkeypatch, ha=ha, frigate=fakes.FakeFrigate())
    r = service.read_timeline("overnight", "camera plug", now=NOW, speaker_view=True)
    assert r.personal_only is False
    assert any("logbook" in req.url.path for req in ha.requests)


def test_p7b_a_readable_device_named_with_a_frigate_label_is_not_personal(monkeypatch):
    states = STATES + [state("switch.car_charger", "on", "Car charger")]
    rows = [
        {
            "when": iso(NIGHT),
            "name": "Car charger",
            "entity_id": "switch.car_charger",
            "state": "on",
        }
    ]
    ha = fakes.FakeHA(states=states, logbook=rows)
    fakes.connect(monkeypatch, ha=ha, frigate=fakes.FakeFrigate())
    r = service.read_timeline("overnight", "car charger", now=NOW, speaker_view=True)
    assert r.personal_only is False
    assert any("logbook" in req.url.path for req in ha.requests)


def test_p7d_a_timeline_without_a_subject_is_a_filtered_timeline_not_personal(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES))
    r = service.read_timeline("overnight", now=NOW, speaker_view=True)
    assert r.personal_only is False


def test_p8_web_chat_never_sets_personal_only(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES), frigate=fakes.FakeFrigate())
    assert service.read_state(["anna"], now=NOW).personal_only is False
    assert service.read_timeline("overnight", "cameras", now=NOW).personal_only is False


def test_p10_personal_only_never_reaches_the_model(monkeypatch):
    from services.house import compaction
    from services.house import state as state_mod

    body = json.loads(state_mod.render(state_mod.StateResult(personal_only=True)))
    assert "personal_only" not in body
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=STATES))
    r = service.read_timeline("overnight", "cameras", now=NOW, speaker_view=True)
    assert r.personal_only is True
    assert "personal_only" not in json.loads(compaction.render(r))


# -- a room's own name says nothing about a person (from LUM-1115) -----------------------------

ROOM_STATES = [
    state("sensor.living_room_temperature", "21.4", "Living room temperature", dc="temperature"),
    state("binary_sensor.living_room_window", "on", "Living room window", dc="window"),
    state("sensor.ben_room", "kitchen", "Ben room", dc="temperature"),
]


def _rooms(monkeypatch, *room_names):
    areas = {f"a{i}": n for i, n in enumerate(room_names)}
    reg = service.registry_mod.Registry("full", areas, {}, {}) if room_names else None
    monkeypatch.setattr(service.registry_mod, "load", lambda conn, deadline=None: reg)
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=ROOM_STATES))


def test_a_sensor_named_after_a_room_is_read_at_a_speaker(monkeypatch):
    _rooms(monkeypatch, "Living room")
    r = service.read_state(["living room"], now=NOW, speaker_view=True)
    assert {ln.entity_id for ln in r.lines} == {
        "sensor.living_room_temperature",
        "binary_sensor.living_room_window",
    }
    assert r.personal_only is False


def test_a_room_word_outside_a_room_name_stays_personal(monkeypatch):
    _rooms(monkeypatch, "Living room")
    r = service.read_state(["ben room"], now=NOW, speaker_view=True)
    assert r.lines == [] and r.personal_only is True


def test_without_the_room_list_every_room_word_stays_personal(monkeypatch):
    _rooms(monkeypatch)
    r = service.read_state(["living room temperature"], now=NOW, speaker_view=True)
    assert r.lines == [] and r.personal_only is True
