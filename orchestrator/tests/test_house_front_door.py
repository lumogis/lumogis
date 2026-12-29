# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A busy house: cameras, clocks and plugs must not hide the doors, nor an evening the night."""

import json
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
from services.house import compaction
from services.house import names
from services.house import service
from services.house import state as state_mod
from tests._house_fakes import iso
from tests._house_fakes import state

from tests import _house_fakes as fakes

NOW = datetime(2026, 12, 23, 3, 30, tzinfo=timezone.utc)
NIGHT = datetime(2026, 12, 22, 20, 44, tzinfo=timezone.utc)
LOCK = "lock.front_door_lock"


def camera(slug: str, label: str) -> list[dict]:
    """What Home Assistant's Frigate integration makes of one camera."""
    out = [
        state(f"camera.{slug}", "recording", label),
        state(f"binary_sensor.{slug}_motion", "on", f"{label} Motion", dc="motion"),
    ]
    for seen in ("person", "car", "dog", "all"):
        out += [
            state(f"binary_sensor.{slug}_{seen}_occupancy", "off", f"{label} {seen}", "occupancy"),
            state(f"sensor.{slug}_{seen}_count", "0", f"{label} {seen} count"),
            state(f"image.{slug}_{seen}", "x", f"{label} {seen}"),
        ]
    return out + [
        state(f"switch.{slug}_{name}", "on", f"{label} {name}")
        for name in ("detect", "motion", "recordings", "snapshots")
    ]


def house(lock="locked", lock_name="Front Door Lock", windows=0) -> list[dict]:
    return [
        *camera("front_door", "Front Door"),
        state(LOCK, lock, lock_name),
        state("lock.cellar", "locked", "Cellar"),
        state("binary_sensor.patio", "on", "Patio", dc="door"),
        state("cover.garage", "closed", "Garage", dc="garage"),
        state("light.garage", "on", "Garage"),
        *(
            state(f"binary_sensor.window_{i:02}", "off", f"Window {i}", dc="window")
            for i in range(windows)
        ),
    ]


@pytest.fixture(autouse=True)
def first_names(monkeypatch):
    monkeypatch.setattr(service, "member_first_names", lambda: frozenset({"anna"}))
    monkeypatch.setattr(service.registry_mod, "load", lambda conn, deadline=None: None)


def ask(monkeypatch, things, speaker=False, **kw):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=house(**kw)))
    return service.read_state(things, now=NOW, speaker_view=speaker)


def words(result) -> dict[str, str]:
    return {ln.entity_id: ln.words for ln in result.lines}


both = pytest.mark.parametrize("speaker", [True, False], ids=["speaker", "chat"])


@both
@pytest.mark.parametrize("lock", ["locked", "unlocked", "jammed"])
@pytest.mark.parametrize("thing", ["front door", "the front door", "Front Door Lock"])
def test_the_lock_is_the_first_line_beside_a_camera_of_that_name(monkeypatch, speaker, lock, thing):
    r = ask(monkeypatch, [thing], speaker, lock=lock)
    assert (r.lines[0].entity_id, r.lines[0].words) == (LOCK, lock)
    assert r.personal_only is False


@both
def test_a_lock_called_only_front_door_is_the_front_door_lock_too(monkeypatch, speaker):
    states = [*camera("front_door", "Front Door"), state("lock.front_door", "locked", "Front Door")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    r = service.read_state(["front door lock"], now=NOW, speaker_view=speaker)
    assert words(r) == {"lock.front_door": "locked"}


@both
def test_locks_and_doors_mean_every_one_whatever_it_is_called(monkeypatch, speaker):
    locks = {LOCK: "locked", "lock.cellar": "locked"}
    patio = {"binary_sensor.patio": "open"}
    for said in (["locks"], ["all the locks"]):
        r = ask(monkeypatch, said, speaker)
        assert words(r) == locks
        assert {ln.entity_id: ln.words for ln in r.open_now} == patio
    doors = {**locks, **patio, "cover.garage": "closed"}
    for said in (["doors"], ["all doors"], ["doors and locks"], ["doors", "locks"]):
        r = ask(monkeypatch, said, speaker)
        assert words(r) == doors and r.not_found == []


@both
def test_did_i_lock_up_reads_the_locks_in_a_house_with_many_windows(monkeypatch, speaker):
    r = ask(monkeypatch, None, speaker, windows=40)
    ids = [ln.entity_id for ln in r.lines]
    assert ids[:3] == ["binary_sensor.patio", "lock.cellar", LOCK]  # the open door, then the locks
    assert len(ids) == names.MAX_SUMMARY_LINES
    assert any("more things weren't listed" in n for n in r.notes)


def test_a_short_summary_says_nothing_about_a_cut(monkeypatch):
    r = ask(monkeypatch, None, True)
    assert {LOCK, "lock.cellar", "cover.garage"} <= set(words(r)) and r.notes == []


def test_more_doors_than_lines_are_counted(monkeypatch):
    many = [state(f"binary_sensor.d{i:02}", "off", f"D{i}", dc="door") for i in range(30)]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=[*house(), *many]))
    r = service.read_state(["doors"], now=NOW)
    assert len(r.lines) == names.MAX_SUMMARY_LINES
    assert LOCK in words(r) and "9 more things weren't listed" in r.notes


def test_a_lock_that_cannot_be_read_is_never_called_locked(monkeypatch):
    states = [state(LOCK, "locked", "Front Door Lock"), state("light.front_door", "on", "Lamp")]
    ha = fakes.FakeHA(states=states, fail={f"/api/states/{LOCK}": 500})
    fakes.connect(monkeypatch, ha=ha)
    r = service.read_state(["front door"], now=NOW, speaker_view=True)
    assert LOCK not in words(r) and r.not_read == ["front door"] and r.personal_only is False


def test_without_a_lock_the_camera_stays_personal_at_a_speaker(monkeypatch):
    seen = [s for s in camera("front_door", "Front Door") if not s["entity_id"].startswith("sw")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=seen))
    r = service.read_state(["front door"], now=NOW, speaker_view=True)
    assert r.lines == [] and r.personal_only is True


def test_a_light_of_exactly_that_name_keeps_its_place(monkeypatch):
    doors = [state(f"cover.garage_{i}", "closed", f"Garage {i}", dc="garage") for i in range(6)]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=[*house(), *doors]))
    r = service.read_state(["garage"], now=NOW)
    assert words(r)["light.garage"] == "on" and len(r.lines) == 8


@both
def test_the_timeline_asks_for_the_lock_too(monkeypatch, speaker):
    row = {"when": iso(NIGHT), "name": "Front Door Lock", "entity_id": LOCK, "state": "unlocked"}
    ha = fakes.FakeHA(states=house(), logbook=[row])
    fakes.connect(monkeypatch, ha=ha)
    r = service.read_timeline("overnight", "front door", now=NOW, speaker_view=speaker)
    assert r.personal_only is False
    asked = [str(q.url) for q in ha.requests if "/logbook/" in str(q.url)]
    assert asked and LOCK in asked[0].replace("%2E", ".")


def test_commands_still_match_at_most_five():
    index = names.build_index(house())
    assert len(names.resolve(["front door"], index)["front door"]) == names.MAX_PER_NAME


@both
def test_doors_never_miss_a_garage_that_has_no_type_or_is_only_a_switch(monkeypatch, speaker):
    states = [
        *camera("front_door", "Front Door"),
        state("cover.sektionaltor", "open", "Sektionaltor"),
        state("switch.garage_door_opener", "off", "Garage door opener"),
        state("binary_sensor.haustur", "off", "Haustür", dc="door"),
    ]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    r = service.read_state(["doors"], now=NOW, speaker_view=speaker)
    said = {ln.entity_id: (ln.words, ln.note) for ln in [*r.open_now, *r.lines]}
    assert said["cover.sektionaltor"] == ("open", None)
    assert said["binary_sensor.haustur"] == ("closed", None)
    assert "does not show whether the door is open" in said["switch.garage_door_opener"][1]


def test_the_summary_says_when_a_door_is_personal_at_a_speaker(monkeypatch):
    states = [*house(), state("binary_sensor.annas", "on", "Anna door", dc="door")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    r = service.read_state(None, now=NOW, speaker_view=True)
    assert "binary_sensor.annas" not in words(r) and r.notes == [
        service.NOTE_PERSONAL,
        service.NOTE_PERSONAL_DOOR,
    ]


@both
def test_the_front_door_is_not_only_the_porch_light(monkeypatch, speaker):
    states = [
        state("lock.front_door", "unlocked", "Front door"),
        state("light.porch", "on", "Light by the front door"),
    ]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    r = service.read_state(["the front door"], now=NOW, speaker_view=speaker)
    assert r.lines[0].entity_id == "lock.front_door" and r.lines[0].words == "unlocked"


def garage() -> list[dict]:
    """A garage full of things: the contact sensor is far behind plugs and lamps."""
    return [
        *camera("garage", "Garage"),
        state("binary_sensor.garage_roller", "off", "Garage Door Roller", dc="door"),
        state("switch.garage_door_opener", "off", "Garage Door Opener"),
        *(state(f"switch.garage_plug_{i}", "on", f"Garage plug {i}") for i in range(9)),
        *(state(f"light.garage_{i}", "off", f"Garage light {i}") for i in range(9)),
        *(state(f"sensor.garage_clock_{i}", "1", f"Garage Clock {i}") for i in range(9)),
    ]


@both
@pytest.mark.parametrize("thing", ["garage", "garage door", "the garage"])
def test_the_garage_contact_answers_before_everything_in_the_garage(monkeypatch, speaker, thing):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=garage()))
    r = service.read_state([thing], now=NOW, speaker_view=speaker)
    first = r.lines[0]
    assert (first.entity_id, first.words) == ("binary_sensor.garage_roller", "closed")
    assert "switch.garage_door_opener" in words(r) and len(r.lines) <= 2 + 9


def test_a_door_contact_without_a_type_is_a_door(monkeypatch):
    states = [*house(), state("binary_sensor.shed_door", "on", "Shed door contact")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    assert "binary_sensor.shed_door" in words(service.read_state(["doors"], now=NOW))
    spoken = service.read_state(None, now=NOW, speaker_view=True)  # not readable at a speaker
    assert "binary_sensor.shed_door" not in words(spoken)
    assert service.NOTE_PERSONAL in spoken.notes


def test_every_lock_has_a_line_beside_more_open_windows_than_lines(monkeypatch):
    many = [state(f"binary_sensor.w{i:02}", "on", f"W{i}", dc="window") for i in range(40)]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=[*house(), *many]))
    r = service.read_state(None, now=NOW)
    assert {LOCK, "lock.cellar"} <= set(words(r)) and len(r.lines) == names.MAX_SUMMARY_LINES


# --- a busy night ----------------------------------------------------------------------------

START = datetime(2026, 12, 22, 12, 30, tzinfo=timezone.utc)  # 18:00 in Kolkata


def night_rows() -> list[dict]:
    """12 hours, more than 10,000 rows: clocks, a motion sensor, a busy door, three rare events."""
    rows = []

    def row(minutes: float, eid: str, name: str, new: str) -> None:
        at = START + timedelta(minutes=minutes)
        rows.append({"when": iso(at), "entity_id": eid, "name": name, "state": new})

    for m in range(720):
        for i in range(3):
            for part in range(4):
                name = f"Garage Clock {i} time"
                row(m + part / 4, f"sensor.garage_clock_{i}_time", name, f"{m}:{part}")
        for part in range(3):
            row(m + part / 3, "binary_sensor.garage_motion", "Garage Motion", "on")
    for i in range(60):
        eid = "binary_sensor.patio_door"
        row(12 * i, eid, "Patio door", "on" if i % 2 == 0 else "off")
    for i in range(300):
        row(2.3 * i, f"light.hall_{i % 40}", f"Hall light {i % 40}", "on")
    row(485, "lock.front_door", "Front door lock", "unlocked")  # 02:05
    row(495, "lock.front_door", "Front door lock", "locked")  # 02:15
    row(700, "binary_sensor.back_door", "Back door", "on")  # 05:40
    return sorted(rows, key=lambda r: r["when"])


def night_states() -> list[dict]:
    return [
        *(state(f"sensor.garage_clock_{i}_time", "x", f"Garage Clock {i} time") for i in range(3)),
        state("binary_sensor.garage_motion", "off", "Garage Motion", dc="motion"),
        state("binary_sensor.patio_door", "off", "Patio door", dc="door"),
        state("binary_sensor.back_door", "on", "Back door", dc="door"),
        state("lock.front_door", "locked", "Front door lock"),
        *(state(f"light.hall_{i}", "off", f"Hall light {i}") for i in range(40)),
    ]


@both
def test_a_busy_night_is_told_to_its_end(monkeypatch, speaker):
    rows = night_rows()
    assert len(rows) > 10_000
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=night_states(), logbook=rows))
    r = service.read_timeline("overnight", now=NOW, speaker_view=speaker)
    text = compaction.render(r)
    assert compaction.house_tokens(text) <= compaction.CAP_TOKENS
    lines = json.loads(text)["lines"]
    assert "02:05 Front door lock: unlocked" in lines and "02:15 Front door lock: locked" in lines
    assert "05:40 Back door: opened" in lines
    assert not any("Clock" in line for line in lines)
    # Every row has its line, is part of one, or is counted; at a speaker the clocks and the
    # motion sensor are personal and not even counted.
    told = sum(it.count for it in r.items) + sum(r.left_out.values())
    assert told == (len(rows) if not speaker else 60 + 300 + 3)


def test_a_busy_door_is_one_line_when_there_is_no_room_for_all(monkeypatch):
    doors = [state(f"binary_sensor.d{i}", "off", f"Door {i}", dc="door") for i in range(4)]
    rows = [
        {
            "when": iso(START + timedelta(minutes=10 * n + i)),
            "entity_id": f"binary_sensor.d{i}",
            "name": f"Door {i}",
            "state": "on" if n % 2 == 0 else "off",
        }
        for n in range(70)
        for i in range(4)
    ]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=doors, logbook=rows))
    r = service.read_timeline("overnight", now=NOW)
    assert [it.text for it in r.items] == [
        f"18:0{i} Door {i}: changed 70 times, until 05:3{i}, last: closed" for i in range(4)
    ]
    assert r.left_out == {}


def test_one_busy_thing_asked_for_keeps_its_times_over_the_whole_night(monkeypatch):
    rows = [
        {
            "when": iso(START + timedelta(minutes=2 * n)),
            "entity_id": "binary_sensor.patio_door",
            "name": "Patio door",
            "state": "on" if n % 2 == 0 else "off",
        }
        for n in range(350)
    ]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=night_states(), logbook=rows))
    r = service.read_timeline("overnight", "patio door", now=NOW)
    hours = {it.at_local.hour for it in r.items}
    assert {18, 21, 0, 3, 5} <= hours and r.left_out[0] == 350 - len(r.items) > 0


def test_a_hidden_camera_is_not_counted_among_what_was_left_out(monkeypatch):
    row = {"entity_id": "sensor.bedroom_x", "name": "x", "state": "1"}
    rows = [{**row, "when": iso(START + timedelta(seconds=13 * n))} for n in range(3000)]
    ha = fakes.FakeHA(states=night_states(), logbook=rows)
    fakes.connect(monkeypatch, ha=ha, excluded=("bedroom",))
    r = service.read_timeline("overnight", now=NOW)
    assert r.items == [] and r.left_out == {}


@both
@pytest.mark.parametrize("about", [None, "front door lock"])
@pytest.mark.parametrize("n,step", [(200, 180), (1500, 20), (1500, 27), (4001, 10)])
def test_the_last_state_of_a_busy_lock_is_the_true_one(monkeypatch, speaker, about, n, step):
    rows = [
        {
            "when": iso(START + timedelta(seconds=step * i)),
            "entity_id": "lock.front_door",
            "name": "Front door lock",
            "state": "unlocked" if (n - i) % 2 else "locked",
        }
        for i in range(n)
    ]
    ha = fakes.FakeHA(states=night_states(), logbook=rows)
    fakes.connect(monkeypatch, ha=ha)
    r = service.read_timeline("overnight", about, now=NOW, speaker_view=speaker)
    assert r.items[-1].text.endswith("unlocked")
    assert sum(it.count for it in r.items) + sum(r.left_out.values()) == n


@both
def test_a_garage_relay_that_has_no_line_is_counted(monkeypatch, speaker):
    """Only the relay may be meant: the lamps before it are no doors, and are told apart."""
    states = [
        *(state(f"light.garage_{i}", "off", f"Garage light {i}") for i in range(7)),
        state("switch.garage_relay", "on", "Garage Relay"),
    ]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    told = {"1 more things weren't listed", service._other_note(2)}
    r = service.read_state(["garage"], now=NOW, speaker_view=speaker)
    assert len(r.lines) == 5 and "switch.garage_relay" not in words(r)
    assert set(r.notes) == told
    assert told <= set(
        service.read_timeline("overnight", "garage", now=NOW, speaker_view=speaker).notes
    )


# --- all closed? -----------------------------------------------------------------------------


@both
@pytest.mark.parametrize("lost", ["on", "unavailable", "unknown"])
@pytest.mark.parametrize(
    "asked",
    [
        None,
        ["door"],
        ["doors"],
        ["windows"],
        ["front doors"],
        ["garage doors"],
        ["front door"],
        ["front door", "alarm", "back entrance"],
        ["front door", "back door", "garage door", "side door"],
        ["locks"],
    ],
)
def test_whatever_is_asked_an_open_door_is_told_first(monkeypatch, speaker, lost, asked):
    blinds = [state(f"cover.a{i:02}", "open", f"Blind {i}", dc="blind") for i in range(30)]
    states = [s for s in house(windows=30) if s["entity_id"] != "binary_sensor.patio"]
    states += [*blinds, *camera("side_gate", "Side Gate")]
    fakes.connect(
        monkeypatch,
        ha=fakes.FakeHA(states=[*states, state("binary_sensor.zz", lost, "Terrace", dc="door")]),
    )
    r = service.read_state(asked, now=NOW, speaker_view=speaker)
    first = (r.open_now or r.lines)[0]
    assert first.entity_id == "binary_sensor.zz" and first.words not in ("closed", "locked")
    assert "Terrace" in json.loads(state_mod.render(r))["open_now" if asked else "things"][0]


def test_one_door_asked_for_is_answered_alone(monkeypatch):
    r = ask(monkeypatch, ["front door lock"])
    assert "binary_sensor.patio" not in words(r)


def test_plurals_mean_all_of_them(monkeypatch):
    states = [
        *house(windows=3),
        state("binary_sensor.attic_window", "off", "Attic window"),  # no type
        state("lock.front_left", "locked", "Front door left"),
        state("cover.garage_two", "closed", "Garage two", dc="garage"),
    ]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    ids = {q: set(words(service.read_state([q], now=NOW))) for q in ("windows", "front doors")}
    windows = {f"binary_sensor.window_{i:02}" for i in range(3)} | {"binary_sensor.attic_window"}
    assert windows <= ids["windows"]
    assert {LOCK, "lock.front_left"} <= ids["front doors"]
    garages = words(service.read_state(["garage doors"], now=NOW))
    assert {"cover.garage", "cover.garage_two"} <= set(garages)
    assert "binary_sensor.attic_window" in words(service.read_state(None, now=NOW))


@both
def test_the_switches_of_a_camera_open_nothing(monkeypatch, speaker):
    states = [*house(), *camera("side_gate", "Side Gate")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    for asked in (None, ["doors"]):
        r = service.read_state(asked, now=NOW, speaker_view=speaker)
        assert not any("side_gate" in ln.entity_id for ln in r.lines)


@both
@pytest.mark.parametrize("asked", [None, ["front door"], ["doors"]])
def test_a_lock_beside_an_excluded_camera_stays_visible(monkeypatch, speaker, asked):
    at = [START + timedelta(minutes=m) for m in (1, 2)]
    log = [
        {"when": iso(at[0]), "name": "Front Door Lock", "entity_id": LOCK, "state": "locked"},
        {  # opened after the camera saw someone: still told, or the last state would be wrong
            "when": iso(at[1]),
            "name": "Front Door Lock",
            "entity_id": LOCK,
            "state": "unlocked",
            "context_entity_id": "binary_sensor.front_door_person_occupancy",
        },
        {"when": iso(at[1]), "name": "Front Door", "entity_id": "camera.front_door", "state": "x"},
    ]
    ha = fakes.FakeHA(states=house(lock="unlocked"), logbook=log)
    fakes.connect(monkeypatch, ha=ha, excluded=("front_door",))
    r = service.read_state(asked, now=NOW, speaker_view=speaker)
    assert words(r)[LOCK] == "unlocked" and r.notes == []
    assert not any("front_door" in eid for eid in words(r) if eid != LOCK)  # the camera is hidden
    about = "front door" if asked == ["front door"] else None
    t = service.read_timeline("overnight", about, now=NOW, speaker_view=speaker)
    assert [it.text for it in t.items] == [
        "18:01 Front Door Lock: locked",
        "18:02 Front Door Lock: unlocked",
    ]


@both
@pytest.mark.parametrize("asked", [None, ["front door"], ["doors"]])
def test_a_lock_excluded_by_its_own_name_stays_hidden_and_is_told(monkeypatch, speaker, asked):
    states = [
        state("lock.front_door", "unlocked", "Front door"),
        state("binary_sensor.patio", "off", "Patio", dc="door"),
    ]
    row = {"when": iso(START), "entity_id": "lock.front_door", "name": "x", "state": "unlocked"}
    ha = fakes.FakeHA(states=states, logbook=[row])
    fakes.connect(monkeypatch, ha=ha, excluded=("front_door",))  # no such camera
    r = service.read_state(asked, now=NOW, speaker_view=speaker)
    assert "lock.front_door" not in words(r)
    assert any("name in Settings" in n for n in r.notes)
    about = "front door" if asked == ["front door"] else None
    t = service.read_timeline("overnight", about, now=NOW, speaker_view=speaker)
    assert t.items == [] and any("name in Settings" in n for n in t.notes)


def test_a_lock_called_exactly_like_the_camera_is_not_the_camera(monkeypatch):
    states = [*camera("front_door", "Front Door"), state("lock.front_door", "locked", "Front Door")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states), excluded=("front_door",))
    assert words(service.read_state(None, now=NOW)) == {"lock.front_door": "locked"}


def test_an_excluded_camera_that_hides_no_door_says_nothing(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=house()), excluded=("pool",))
    assert service.read_state(None, now=NOW).notes == []


@pytest.mark.parametrize("patio", ["on", "off"])
def test_the_note_about_a_personal_door_does_not_tell_its_state(monkeypatch, patio):
    states = [*house(), state("binary_sensor.annas", patio, "Anna door", dc="door")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    r = service.read_state(["front door", "back door"], now=NOW, speaker_view=True)
    assert r.notes == [service.NOTE_PERSONAL, service.NOTE_PERSONAL_DOOR]


# --- the last state ----------------------------------------------------------------------------


def test_a_later_message_takes_no_change_s_place(monkeypatch):
    rows = [
        {
            "when": iso(START + timedelta(seconds=90 * n)),
            "entity_id": "lock.front_door",
            "name": "Front door lock",
            "state": "unlocked" if n % 2 else "locked",
        }
        for n in range(400)
    ]
    said = {"entity_id": "lock.front_door", "name": "Front door lock", "message": "battery is low"}
    rows += [{**said, "when": iso(START + timedelta(minutes=605))}]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=night_states(), logbook=rows))
    r = service.read_timeline("overnight", "front door lock", now=NOW)
    assert [it.text for it in r.items if it.change][-1].endswith("unlocked")


def test_when_the_clocks_go_back_the_later_change_is_the_last(monkeypatch):
    now = datetime(2026, 10, 25, 9, 0, tzinfo=timezone.utc)
    rows = [
        {"when": when, "entity_id": "lock.front_door", "name": "Front door lock", "state": new}
        for when, new in (
            ("2026-10-25T00:50:00+00:00", "locked"),  # 02:50, summer time
            ("2026-10-25T01:10:00+00:00", "unlocked"),  # 02:10, an hour later
        )
    ]
    ha = fakes.FakeHA(states=night_states(), logbook=rows, tz="Europe/Berlin")
    fakes.connect(monkeypatch, ha=ha)
    r = service.read_timeline("overnight", now=now)
    assert [it.text for it in r.items] == [
        "02:50 Front door lock: locked",
        "02:10 Front door lock: unlocked",
    ]


def test_a_dropped_burst_counts_each_detection():
    items = [
        compaction.TimelineItem(START + timedelta(minutes=i), "camera", f"c{i}", "x" * 90, 1, 3)
        for i in range(100)
    ]
    win = compaction.Window(START, START + timedelta(hours=12), "t", "UTC")
    r = compaction.compact(items, window=win, cameras="connected")
    assert sum(r.left_out.values()) == 3 * (100 - len(r.items)) > 0


@both
@pytest.mark.parametrize("others", [0, 4])
def test_a_lock_that_went_offline_never_ends_as_locked(monkeypatch, speaker, others):
    """Also when much else went offline with it, and when the night is too long for all lines."""
    t = [state(f"binary_sensor.d{i:02}", "off", f"Door {i}", dc="door") for i in range(60)]
    states = [*night_states(), *t]

    def row(minutes: int, eid: str, name: str, new: str) -> dict:
        at = iso(START + timedelta(minutes=minutes))
        return {"when": at, "entity_id": eid, "name": name, "state": new}

    rows = [row(1, "lock.front_door", "Front door lock", "unlocked")]
    rows += [row(60, "lock.front_door", "Front door lock", "locked")]
    rows += [row(240, "lock.front_door", "Front door lock", "unavailable")]
    rows += [row(240, f"light.hall_{i}", f"Hall light {i}", "unavailable") for i in range(others)]
    for doors in (0, 60):
        busy = [
            row(5 * i + 2 * n + 2, f"binary_sensor.d{i:02}", f"Door {i}", "off" if n else "on")
            for i in range(doors)
            for n in range(2)
        ]
        log = sorted(rows + busy, key=lambda r: r["when"])
        fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states, logbook=log))
        r = service.read_timeline("overnight", now=NOW, speaker_view=speaker)
        mine = [it.text for it in r.items if "Front door lock" in it.text]
        assert mine[-1].endswith("went offline"), doors


@both
def test_what_the_camera_makes_stays_hidden_and_doors_beside_it_do_not(monkeypatch, speaker):
    states = [
        *camera("garage", "Garage"),
        *camera("side_door", "Side Door"),
        state("lock.front", "locked", "Front"),
        state("binary_sensor.garage_side_door", "on", "Garage side door"),  # no type
        state("switch.garage_door_opener", "on", "Garage door opener"),
        state("binary_sensor.side_door_person", "on", "Side door person"),  # seen, no type
        state("binary_sensor.side_door_contact", "off", "Side door contact"),
        state("cover.garage_blind", "open", "Garage blind", dc="blind"),
        state("light.garage_lamp", "on", "Garage lamp"),
    ]
    ha = fakes.FakeHA(states=states)
    fakes.connect(monkeypatch, ha=ha, excluded=("garage", "side_door"))
    index = service.HAClient(service.connection.load_home_assistant()).states_index(
        ("garage", "side_door")
    )
    assert set(index) == {
        "lock.front",
        "binary_sensor.garage_side_door",
        "switch.garage_door_opener",
        "binary_sensor.side_door_contact",
    }
    said = words(service.read_state(["doors"], now=NOW, speaker_view=speaker))
    assert "switch.garage_door_opener" in said and set(said) <= set(index)


def test_a_door_on_its_way_is_told_and_an_open_blind_is_not(monkeypatch):
    states = [
        *house(),
        state("cover.gate", "closing", "Gate", dc="gate"),
        state("lock.shed", "locking", "Shed"),
        state("cover.kitchen", "open", "Kitchen", dc="blind"),
    ]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    r = service.read_state(["front door", "back door"], now=NOW)
    said = [ln.entity_id for ln in r.open_now]
    assert {"cover.gate", "lock.shed"} <= set(said) and "cover.kitchen" not in said


def test_very_many_locks_leave_room_for_the_open_door(monkeypatch):
    many = [state(f"lock.l{i:02}", "locked", f"L{i}") for i in range(40)]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=[*house(), *many]))
    r = service.read_state(None, now=NOW)
    assert r.lines[0].entity_id == "binary_sensor.patio"
    assert len(r.lines) == names.MAX_SUMMARY_LINES


def test_open_windows_means_the_windows(monkeypatch):
    assert "binary_sensor.window_01" in words(ask(monkeypatch, ["open windows"], windows=3))


@pytest.mark.parametrize("back", [False, True])
@pytest.mark.parametrize("eid", ["lock.front_door", "binary_sensor.shed_door", "cover.garage"])
def test_the_last_of_several_outages_decides(monkeypatch, eid, back):
    index_states = [
        *night_states(),
        state("binary_sensor.shed_door", "off", "Shed door"),  # no type
        state("cover.garage", "closed", "Garage", dc="garage"),
    ]
    closed = {"lock": "locked", "binary_sensor": "off", "cover": "closed"}[eid.split(".")[0]]
    steps = [(0, closed), (100, "unavailable"), (130, closed), (200, "unavailable")]
    steps += [(230, closed)] if back else []
    rows = [(eid, "The thing", s, new) for s, new in steps]
    rows += [(f"light.hall_{i}", f"Hall light {i}", 100, "unavailable") for i in range(2)]
    log = [
        {"when": iso(START + timedelta(seconds=s)), "entity_id": e, "name": n, "state": new}
        for e, n, s, new in sorted(rows, key=lambda r: r[2])
    ]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=index_states, logbook=log))
    r = service.read_timeline("overnight", now=NOW)
    mine = [it.text for it in r.items if "The thing" in it.text]
    assert mine[-1].endswith("went offline") is not back


@both
@pytest.mark.parametrize(
    "cam,eid,name,shown",
    [
        ("Front Door", "binary_sensor.front_door_sensor", "Front Door Sensor", True),
        ("Garage", "binary_sensor.garage_reed", "Garage Door Reed", True),
        ("Balkon", "binary_sensor.balkon_fenster", "Balkon Fenster", True),
        ("Terrassentur", "binary_sensor.terrassentur", "Terrassentür", False),
        ("Garage", "binary_sensor.garage", "Garage", False),
        ("Gate", "switch.gate_relay", "Gate Relay", False),
    ],
)
def test_no_contact_beside_an_excluded_camera_is_lost_in_silence(
    monkeypatch, speaker, cam, eid, name, shown
):
    slug = names._slug(cam)
    states = [*camera(slug, cam), state("lock.cellar", "locked", "Cellar"), state(eid, "on", name)]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states), excluded=(slug,))
    r = service.read_state(None, now=NOW, speaker_view=speaker)
    assert (eid in words(r)) is (shown and not speaker)  # untyped: personal at a speaker
    assert r.notes if speaker or not shown else r.notes == []


def test_commands_leave_out_what_is_named_like_an_excluded_camera():
    states = [*camera("front", "Front"), state("cover.front_window", "open", "Front", dc="window")]
    index = names.build_index([*states, state("light.hall", "on", "Hall")], ("front",))
    assert "cover.front_window" in index
    assert set(names.for_commands(index, ("front",))) == {"light.hall"}


@pytest.mark.parametrize(
    "asked",
    [["front doors"], ["front door", "back door", "garage door"], ["front door", "porch door"]],
)
def test_a_room_of_that_name_does_not_hide_the_open_patio(monkeypatch, asked):
    states = [
        state("lock.front", "locked", "Front door lock"),
        state("cover.garage", "closed", "Garage", dc="garage"),
        state("binary_sensor.patio", "on", "Patio", dc="door"),
    ]
    reg = service.registry_mod.Registry(
        "full",
        {"p": "Front Porch", "g": "Garage", "l": "Living Room"},
        {"lock.front": "p", "cover.garage": "g", "binary_sensor.patio": "l"},
    )
    monkeypatch.setattr(service.registry_mod, "load", lambda conn, deadline=None: reg)
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    r = service.read_state(asked, now=NOW)
    assert [ln.entity_id for ln in r.open_now] == ["binary_sensor.patio"]


def test_a_single_window_question_keeps_the_open_door_apart(monkeypatch):
    """Among the windows, an open door reads like an open window."""
    r = ask(monkeypatch, ["windows"], windows=3)
    assert set(words(r)) == {f"binary_sensor.window_{i:02}" for i in range(3)}
    assert json.loads(state_mod.render(r))["open_now"][0].startswith("Patio (door): open")


@both
def test_several_names_say_what_may_not_be_told_of_other_doors(monkeypatch, speaker):
    states = [*house(), state("binary_sensor.annas", "off", "Anna's window", dc="window")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    r = service.read_state(["front door", "alarm"], now=NOW, speaker_view=speaker)
    assert (service.NOTE_PERSONAL_DOOR in r.notes) is speaker
    assert "Anna" not in state_mod.render(r) or not speaker


def test_a_restart_is_not_when_the_door_was_locked(monkeypatch):
    """After a restart of Home Assistant everything has changed "just then"."""
    up = NOW - timedelta(hours=3)
    states = [
        state(f"sensor.s{i:02}", "1", f"Sensor {i}", changed=up + timedelta(seconds=i))
        for i in range(30)
    ]
    states += [
        state(LOCK, "locked", "Front Door Lock", changed=up + timedelta(minutes=2)),
        state("binary_sensor.patio", "on", "Patio", dc="door", changed=NOW - timedelta(minutes=9)),
    ]
    for things in (["front door"], ["locks", "doors"], None):
        fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
        body = json.loads(state_mod.render(service.read_state(things, now=NOW)))
        assert "Front Door Lock (lock): locked" in body["things"]
        assert any(
            t.startswith("Patio (door): open since")
            for t in body["things"] + body.get("open_now", [])
        )


def auto(name, when, message):
    return {
        "when": iso(when),
        "name": name,
        "message": message,
        "domain": "automation",
        "entity_id": f"automation.{name.lower().replace(' ', '_')}",
    }


def test_an_automation_on_a_timer_is_nothing_that_happened(monkeypatch):
    rows = [
        auto("Check hall", NIGHT + timedelta(minutes=i), "triggered by time pattern")
        for i in range(300)
    ]
    rows.append(auto("Night lights", NIGHT, "triggered by state of binary_sensor.hall"))
    states = [*house(), state("automation.check_hall", "on", "Check hall")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states, logbook=rows))
    said = compaction.render(service.read_timeline("overnight", now=NOW))
    assert "Check hall" not in said and "Night lights" in said
    said = compaction.render(service.read_timeline("overnight", about="check hall", now=NOW))
    assert "Check hall triggered by time pattern" in said


@pytest.mark.parametrize("away", [3, 90], ids=["short", "long"])
def test_coming_back_online_is_not_switching(monkeypatch, away):
    things = [(f"switch.front_door_{n}", f"Front Door {n}", "on") for n in ("a", "b", "c", "d")]
    things.append((LOCK, "Front Door Lock", "locked"))
    rows = []
    for i, (eid, name, back) in enumerate(things):
        for when, value in ((0, "unavailable"), (away, back)):
            at = NIGHT + timedelta(minutes=when, seconds=i)
            rows.append({"when": iso(at), "name": name, "entity_id": eid, "state": value})
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=house(), logbook=rows))
    said = compaction.render(service.read_timeline("overnight", now=NOW))
    assert "turned on" not in said and "Front Door Lock: locked" not in said
    assert "Front Door Lock: back online (locked)" in said
    assert ("4 things came back online" in said) is (away == 90)


@pytest.mark.parametrize("asked", [["front door", "alarm"], ["front door", "back door"], ["doors"]])
def test_a_hidden_door_is_told_once_when_the_house_is_meant(monkeypatch, asked):
    states = [*house(), state("lock.side_gate", "unlocked", "Side Gate Lock")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states), excluded=("side_gate",))
    r = service.read_state(asked, now=NOW)
    assert sum("hidden because" in n for n in r.notes) == 1
    assert "Side Gate Lock" not in state_mod.render(r)


@pytest.mark.parametrize("minutes", [2, 90], ids=["short", "long"])
def test_a_leak_after_an_outage_is_told(monkeypatch, minutes):
    things = [
        ("binary_sensor.sink", "Sink", "moisture", "on"),
        ("binary_sensor.stairs", "Stairs", "smoke", "on"),
        ("person.sam", "Sam", None, "home"),
    ]
    rows = [
        {"when": iso(NIGHT + timedelta(minutes=when)), "name": name, "entity_id": e, "state": value}
        for e, name, _, back in things
        for when, value in ((0, "unavailable"), (minutes, back))
    ]
    states = [state(e, back, name, dc=dc) for e, name, dc, back in things]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states, logbook=rows))
    said = compaction.render(service.read_timeline("overnight", now=NOW))
    for told in ("Sink: back online (wet)", "(smoke detected)", "Sam: back online (home)"):
        assert told in said


@pytest.mark.parametrize(
    "asked", [["security"], ["house"], ["front entrance", "back entrance"], ["cellar"]]
)
def test_an_open_door_is_told_whatever_the_model_calls_the_house(monkeypatch, asked):
    lamps = [state(f"light.{w}", "off", f"{w.title()} light") for w in ("security", "entrance")]
    for states in (house(), [*house(), *lamps]):
        fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
        r = service.read_state(asked, now=NOW)
        # "House" names nothing: that is the summary, open things first.
        assert (r.open_now or r.lines)[0].entity_id == "binary_sensor.patio"


def test_an_unknown_name_at_a_speaker_says_that_a_personal_door_exists(monkeypatch):
    door = state("binary_sensor.annas", "on", "Anna's door", dc="door")
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=[door]))
    r = service.read_state(["security"], now=NOW, speaker_view=True)
    assert r.open_now == [] and service.NOTE_PERSONAL_DOOR in r.notes


def test_a_light_brings_no_doors(monkeypatch):
    states = [*house(), state("light.desk", "on", "Desk")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    assert service.read_state(["desk"], now=NOW).open_now == []


def test_a_failed_look_at_the_house_still_answers_for_the_one_door(monkeypatch):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=house()))
    service.read_state(["front door"], now=NOW)

    def broken(self, *args, **kwargs):
        raise service.HouseReadError("unreachable")

    monkeypatch.setattr(service.HAClient, "states_snapshot", broken)
    r = service.read_state(["front door"], now=NOW)
    assert words(r)[LOCK] == "locked" and service.NOTE_OPEN_UNREAD in r.notes


def test_an_offline_lock_is_not_cut_for_open_windows(monkeypatch):
    states = [*house(), state("binary_sensor.back", "unavailable", "Back", dc="lock")]
    states += [state(f"binary_sensor.w{i}", "on", f"Win {i}", dc="window") for i in range(20)]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    r = service.read_state(["front door", "alarm"], now=NOW)
    assert (
        r.open_now[0].entity_id == "binary_sensor.back" and len(r.open_now) == service.MAX_OPEN_NOW
    )


def test_a_german_contact_without_a_type_stays_in_the_log(monkeypatch):
    """Beside an excluded camera "Balkon"; "Temperatur" is no "Tür"."""
    states = [
        *camera("balkon", "Balkon"),
        state("binary_sensor.balkon_fenster", "off", "Balkon Fenster"),
        state("binary_sensor.balkon_temperatur", "off", "Balkon Temperatur"),
    ]
    rows = [
        {"when": iso(NIGHT), "name": n, "entity_id": e, "state": "on"}
        for e, n in (
            ("binary_sensor.balkon_fenster", "Balkon Fenster"),
            ("binary_sensor.balkon_temperatur", "Balkon Temperatur"),
        )
    ]
    ha = fakes.FakeHA(states=states, logbook=rows)
    fakes.connect(monkeypatch, ha=ha, excluded=("balkon",))
    r = service.read_timeline("overnight", now=NOW)
    said = compaction.render(r)
    assert "Balkon Fenster" in said and "Temperatur" not in said and "hidden" not in said


def test_a_bedroom_question_keeps_the_other_rooms_apart(monkeypatch):
    states = [
        state("binary_sensor.sash", "off", "Bedroom window", dc="window"),
        state("binary_sensor.door", "off", "Bedroom door", dc="door"),
        state("binary_sensor.patio", "on", "Patio", dc="door"),
    ]
    reg = service.registry_mod.Registry(
        "full",
        {"b": "Main Bedroom", "l": "Living Room"},
        {"binary_sensor.sash": "b", "binary_sensor.door": "b", "binary_sensor.patio": "l"},
    )
    monkeypatch.setattr(service.registry_mod, "load", lambda conn, deadline=None: reg)
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    r = service.read_state(["bedroom window", "bedroom door"], now=NOW)
    assert "binary_sensor.patio" not in words(r)
    assert [ln.entity_id for ln in r.open_now] == ["binary_sensor.patio"]
    r = service.read_state(["windows", "doors"], room="bedroom", now=NOW)
    assert not r.open_now and "binary_sensor.patio" not in words(r)


@pytest.mark.parametrize(
    "eid",
    [
        "binary_sensor.front_door_visitor",
        "switch.front_door_privacy_mode",
        "binary_sensor.front_door_status",
    ],
)
def test_what_a_camera_makes_brings_no_note_about_hidden_doors(monkeypatch, eid):
    states = [*camera("front_door", "Front Door"), state(eid, "off", "Front Door extra")]
    states.append(state("lock.cellar", "locked", "Cellar"))
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states), excluded=("front_door",))
    r = service.read_state(None, now=NOW)
    assert not any("hidden" in n for n in r.notes)


def test_everything_beside_a_door_still_tells_of_the_personal_one(monkeypatch):
    door = state("binary_sensor.annas", "on", "Anna's door", dc="door")
    for asked in (["front door", "everything"], ["front door", "house"]):
        fakes.connect(
            monkeypatch, ha=fakes.FakeHA(states=[state(LOCK, "locked", "Front Door"), door])
        )
        r = service.read_state(asked, now=NOW, speaker_view=True)
        assert LOCK in words(r) and service.NOTE_PERSONAL_DOOR in r.notes


@pytest.mark.parametrize("eid", ["binary_sensor.dog_door", "switch.car_gate"])
def test_a_door_excluded_by_its_own_name_is_noted_although_it_sounds_like_a_camera(
    monkeypatch, eid
):
    states = [state(eid, "on", names._object_id(eid)), state(LOCK, "locked", "Front Door")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states), excluded=(eid.split(".")[1],))
    assert any("hidden" in n for n in service.read_state(None, now=NOW).notes)


def test_an_untyped_german_gate_is_a_gate(monkeypatch):
    states = [state("binary_sensor.garagentor", "on", "Garagentor"), state(LOCK, "locked", "Front")]
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=states))
    assert "binary_sensor.garagentor" in words(service.read_state(None, now=NOW))
