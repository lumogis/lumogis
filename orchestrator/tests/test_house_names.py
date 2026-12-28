# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Names → entities, ranks and state wording for the house tools (D2, D6, D19, D22)."""

import pytest
from services.house import names


def _st(eid, name=None, dc=None, **attrs):
    a = dict(attrs)
    if name is not None:
        a["friendly_name"] = name
    if dc is not None:
        a["device_class"] = dc
    return {"entity_id": eid, "state": "off", "attributes": a}


STATES = [
    _st("lock.front_door", "Front door"),
    _st("switch.garage_door_opener", "Garage door opener"),
    _st("light.porch", "Porch"),
    _st("light.hallway", "Hallway"),
    _st("sensor.indoor_temperature", "Indoor temperature"),
    _st("camera.doorbell", "Doorbell"),
    _st("light.door_light", "Door light"),
    _st("binary_sensor.back_door", "Back door", dc="door"),
    _st("sensor.temperature", "Temperature"),
    _st("binary_sensor.basement_leak", "Basement leak", dc="moisture"),
]


@pytest.fixture
def index():
    return names.build_index(STATES)


def test_friendly_name_and_entity_id_match(index):
    got = names.resolve(["garage", "Front-Door!", "lock.front_door"], index)
    assert [r.entity_id for r in got["garage"]] == ["switch.garage_door_opener"]
    assert got["Front-Door!"][0].entity_id == "lock.front_door"
    assert got["lock.front_door"][0].entity_id == "lock.front_door"


def test_at_most_five_matches_per_name_and_exact_first():
    states = [_st(f"light.garage_{i}", f"Garage {i}") for i in range(7)]
    states.append(_st("cover.garage", "Garage"))
    got = names.resolve(["garage"], names.build_index(states))["garage"]
    assert len(got) == 5
    assert got[0].entity_id == "cover.garage"  # exact name first


def test_unknown_name_has_no_match(index):
    assert names.resolve(["shed"], index) == {"shed": []}


def test_security_set_includes_switch_named_garage_and_excludes_porch_light(index):
    ids = [r.entity_id for r in names.security_set(index)]
    assert "switch.garage_door_opener" in ids and "lock.front_door" in ids
    assert "light.porch" not in ids


def test_word_rule_door_not_indoor_or_doorbell(index):
    ids = {r.entity_id for r in names.security_set(index)}
    assert not ids & {"sensor.indoor_temperature", "camera.doorbell", "light.door_light"}


def test_position_entity_sorts_before_opener_switch():
    states = [
        _st("switch.garage_door_opener", "Garage door opener"),
        _st("cover.garage_door", "Garage door"),
    ]
    ids = [r.entity_id for r in names.security_set(names.build_index(states))]
    assert ids == ["cover.garage_door", "switch.garage_door_opener"]
    ref = names.build_index(states)["switch.garage_door_opener"]
    assert names.is_opener_switch(ref)


def test_excluded_camera_hides_ha_entities():
    states = [
        _st("camera.driveway"),
        _st("binary_sensor.driveway_car_occupancy"),
        _st("light.driveway_lamp"),
        _st("binary_sensor.front_drive_motion"),
    ]
    idx = names.build_index(states, excluded=["Driveway"])
    assert list(idx) == ["binary_sensor.front_drive_motion"]


def test_hyphenated_camera_name_matches_home_assistants_slug():
    assert names.excluded_by_camera("camera.front_door", ["front-door"])
    assert names.excluded_by_camera("binary_sensor.front_door_person_occupancy", ["Front-Door"])
    assert not names.excluded_by_camera("light.front_doorbell", ["front-door"])
    assert not names.excluded_by_camera(
        "light.anything", ["-"]
    )  # a name with no letters hides nothing


def test_row_hidden_on_every_field():
    assert names.row_hidden({"entity_id": "camera.driveway"}, ["driveway"])
    assert names.row_hidden({"context_entity_id": "binary_sensor.driveway_person"}, ["driveway"])
    assert names.row_hidden(
        {"name": "Porch light", "message": "triggered by Driveway person occupancy"}, ["driveway"]
    )
    assert not names.row_hidden({"name": "Porch light", "message": "turned on"}, ["driveway"])
    assert not names.row_hidden({"name": "Drive way"}, [])


def test_index_keeps_few_fields_only():
    phone = _st("device_tracker.phone", "Phone", latitude=1.5, longitude=2.5, options=["work"])
    ref = names.build_index([phone])["device_tracker.phone"]
    assert set(vars(ref)) == {"entity_id", "name", "domain", "device_class", "rank", "options"}
    assert "1.5" not in repr(ref)
    assert not ref.options  # kept for window handles only


@pytest.mark.parametrize(
    "eid,dc,rank",
    [
        ("lock.front_door", None, 0),
        ("binary_sensor.leak", "moisture", 0),
        ("person.mum", None, 0),
        ("light.hallway", None, 1),
        ("sensor.temperature", None, 2),
    ],
)
def test_ranks(eid, dc, rank):
    ref = names.build_index([_st(eid, "x", dc=dc)])[eid]
    assert ref.rank == rank


@pytest.mark.parametrize(
    "domain,dc,state,words",
    [
        ("binary_sensor", "door", "on", "open"),
        ("binary_sensor", "garage_door", "off", "closed"),
        ("binary_sensor", "moisture", "on", "wet"),
        ("binary_sensor", "lock", "on", "unlocked"),
        ("alarm_control_panel", None, "armed_away", "armed (away)"),
        ("person", None, "Clinic", "away"),
        ("lock", None, "jammed", "jammed"),
        ("light", None, "on", "on"),
        ("script", None, "off", "not running"),
        ("sensor", None, "unavailable", "offline"),
        ("sensor", None, "unknown", "state unknown"),
    ],
)
def test_state_words_table(domain, dc, state, words):
    assert names.phrase(domain, dc, state) == words


@pytest.mark.parametrize(
    "domain,dc,state,words",
    [
        ("lock", None, "unlocked", "unlocked"),
        ("binary_sensor", "door", "on", "opened"),
        ("person", None, "home", "got home"),
        ("person", None, "Clinic", "left"),
        ("light", None, "off", "turned off"),
        ("sensor", None, "unavailable", "went offline"),
    ],
)
def test_change_words_table(domain, dc, state, words):
    assert names.phrase(domain, dc, state, change=True) == words
