# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What the house needs in the morning (LUM-950), from a fake Home Assistant."""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
from services.house import morning
from services.house import registry
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from tests._house_fakes import FakeHA
from tests._house_fakes import connect
from tests._house_fakes import state

from services import house

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 28, 7, 5, tzinfo=BERLIN)


def ago(**kw):
    return NOW - timedelta(**kw)


def at(eid, value, name=None, dc=None, *, hours=2, minutes=0, **attrs):
    return state(eid, value, name, dc=dc, changed=ago(hours=hours, minutes=minutes), **attrs)


def rooms_of(
    areas=None, entity_area=None, devices=None, device_names=None, platforms=None, **kw
) -> registry.Registry:
    return registry.Registry(
        "full",
        areas or {},
        entity_area or {},
        devices or {},
        {},
        device_names or {},
        platforms or {},
        **kw,
    )


def needs(monkeypatch, states, reg=None, calendars=None, now=NOW, excluded=(), **kw):
    ha = FakeHA(states=states, calendars=calendars, **kw)
    connect(monkeypatch, ha, rooms=rooms_of() if reg is None else reg, excluded=excluded)
    return house.morning_needs(now=now, zone=BERLIN)


def told(result):
    return [(n.kind, n.name, n.words) for n in result.needs]


def test_open_windows_doors_covers_and_locks(monkeypatch):
    got = needs(
        monkeypatch,
        [
            at("binary_sensor.kitchen_window", "on", "Kitchen window", "window"),
            at("cover.garage", "open", "Garage door", "garage"),
            at("lock.front", "unlocked", "Front door"),
            at("lock.back", "locked", "Back door lock"),
            at("binary_sensor.cellar_window", "off", "Cellar window", "window"),
        ],
        reg=rooms_of({"k": "Kitchen"}, {"binary_sensor.kitchen_window": "k"}),
    )
    assert told(got) == [
        ("open", "Front door", "unlocked"),
        ("open", "Garage door", "open"),
        ("open", "Kitchen window", "open"),
    ]
    window = got.needs[2]
    assert (window.room, window.since, window.new) == ("Kitchen", "05:05", True)
    assert got.incomplete is False


def test_a_window_handle_that_says_tilted_is_open(monkeypatch):
    got = needs(
        monkeypatch,
        [
            at("sensor.attic_window_handle", "tilted", "Attic Window Handle"),
            at("sensor.den_window_handle", "closed", "Den Window Handle"),
        ],
    )
    assert told(got) == [("open", "Attic Window Handle", "tilted open")]


def test_a_blind_and_an_opener_switch_are_not_open(monkeypatch):
    got = needs(
        monkeypatch,
        [
            at("cover.kitchen_window", "open", "Kitchen window"),  # no class: may be a blind
            at("cover.lounge", "open", "Lounge blind", "blind"),
            at("switch.garage_door", "on", "Garage door"),  # it opens, it does not report
            at("cover.gate", "open", "Gate"),  # no class, and no blind
        ],
    )
    assert told(got) == [("open", "Gate", "open")]


def test_a_door_open_for_five_minutes_is_no_news(monkeypatch):
    got = needs(
        monkeypatch,
        [
            at("binary_sensor.front", "on", "Front door", "door", hours=0, minutes=5),
            at("binary_sensor.back", "on", "Back door", "door", hours=0, minutes=10),
        ],
    )
    assert told(got) == [("open", "Back door", "open")]


@pytest.mark.parametrize("hours,new", [(23, True), (25, False)])
def test_new_is_the_last_24_hours(monkeypatch, hours, new):
    got = needs(monkeypatch, [at("binary_sensor.w", "on", "Window", "window", hours=hours)])
    assert [n.new for n in got.needs] == [new]


def test_leak_and_smoke_come_first(monkeypatch):
    got = needs(
        monkeypatch,
        [
            at("binary_sensor.a_window", "on", "Attic window", "window"),
            at("binary_sensor.laundry", "on", "Laundry leak sensor", "moisture", minutes=1),
            at("binary_sensor.hall", "on", "Hall smoke", "smoke", hours=0, minutes=1),
            at("binary_sensor.dry", "off", "Bath leak", "moisture"),
        ],
    )
    assert told(got) == [
        ("alert", "Hall smoke", "smoke detected"),
        ("alert", "Laundry leak sensor", "wet"),
        ("open", "Attic window", "open"),
    ]


def battery(eid, value, name, unit="%", **kw):
    return at(eid, value, name, "battery", unit_of_measurement=unit, **kw)


def test_batteries(monkeypatch):
    states = [
        battery("sensor.ten", "10", "Ten"),
        battery("sensor.eleven", "11", "Eleven"),
        battery("sensor.gone", "unavailable", "Gone"),
        battery("sensor.volts", "3", "Volts", unit="V"),
        battery("sensor.phone", "2", "Phone"),
        at("binary_sensor.remote", "on", "Remote", "battery"),
        battery("sensor.hall_battery", "8", "Hall battery"),
        at("binary_sensor.hall_low", "on", "Hall low", "battery"),
    ]
    reg = rooms_of(
        devices={"sensor.hall_battery": "d1", "binary_sensor.hall_low": "d1"},
        device_names={"d1": "Hall sensor"},
        platforms={"sensor.phone": "mobile_app"},
    )
    got = needs(monkeypatch, states, reg=reg)
    assert told(got) == [
        ("battery", "Hall sensor", "8%"),
        ("battery", "Remote", "low"),
        ("battery", "Ten", "10%"),
    ]
    # A percentage changed two hours ago is not new; a "low" sensor is.
    assert [n.new for n in got.needs] == [True, True, False]


def test_a_diagnostic_battery_still_counts(monkeypatch):
    reg = rooms_of(diagnostic=frozenset({"sensor.ten"}))
    got = needs(monkeypatch, [battery("sensor.ten", "4", "Sash")], reg=reg)
    assert told(got) == [("battery", "Sash", "4%")]


def test_offline_means_what_the_household_relies_on(monkeypatch):
    def gone(eid, name, dc=None, **kw):
        return at(eid, "unavailable", name, dc, **kw)

    got = needs(
        monkeypatch,
        [
            gone("binary_sensor.back", "Back door sensor", "door"),
            gone("lock.front", "Front lock"),
            gone("alarm_control_panel.home", "Alarm"),
            gone("camera.yard", "Yard"),
            gone("media_player.tv", "TV"),
            gone("light.bulb", "Bulb"),
            gone("switch.garage", "Garage door"),
            gone("binary_sensor.old", "Old window", "window", restored=True),
            gone("binary_sensor.blip", "Blip window", "window", hours=0, minutes=5),
            gone("binary_sensor.week", "Week smoke", "smoke", hours=200),
        ],
    )
    assert [n.name for n in got.needs] == [
        "Alarm",
        "Back door sensor",
        "Front lock",
        "Week smoke",
        "Yard",
    ]
    assert {n.kind for n in got.needs} == {"offline"}
    assert [n.new for n in got.needs] == [True, True, True, False, True]


def test_offline_is_one_line_per_device(monkeypatch):
    reg = rooms_of(
        devices={"binary_sensor.a": "d", "lock.b": "d"}, device_names={"d": "Front door"}
    )
    got = needs(
        monkeypatch,
        [
            at("binary_sensor.a", "unavailable", "Front contact", "door"),
            at("lock.b", "unavailable", "Front bolt"),
        ],
        reg=reg,
    )
    assert told(got) == [("offline", "Front door", "offline")]


def test_a_sensor_and_its_cover_are_one_line(monkeypatch):
    got = needs(
        monkeypatch,
        [
            at("binary_sensor.garage", "on", "Garage door", "garage_door", hours=30),
            at("cover.garage", "open", "Garage door", "garage"),
        ],
    )
    assert told(got) == [("open", "Garage door", "open")]
    assert got.needs[0].new is True


def waste(*events):
    return [{"summary": s, "start": {"date": d}, "end": {"date": d}} for s, d in events]


BINS = rooms_of(
    platforms={
        "calendar.waste": "waste_collection_schedule",
        "calendar.family": "caldav",
    }
)
CALENDARS = [at("calendar.waste", "off", "Waste"), at("calendar.family", "off", "Family")]


def test_two_bins_on_one_day_and_tomorrows(monkeypatch):
    rows = waste(
        ("Recycling", "2026-12-28"),
        ("Garden", "2026-12-28"),
        ("Recycling", "2026-12-28"),
        ("Recycling", "2026-12-29"),
        ("", "2026-12-29"),
        ("Too late", "2026-12-30"),
        ("Yesterday", "2026-12-27"),
    )
    rows += [{"summary": "Odd"}, "nonsense"]
    got = needs(
        monkeypatch,
        [*CALENDARS, at("binary_sensor.w", "on", "Window", "window")],
        reg=BINS,
        calendars={
            "calendar.waste": rows,
            "calendar.family": waste(("Dentist", "2026-12-28")),
        },
    )
    assert told(got) == [
        ("bins", "Garden", "today"),
        ("bins", "Recycling", "today"),
        ("open", "Window", "open"),
        ("bins", "Collection", "tomorrow"),
        ("bins", "Recycling", "tomorrow"),
    ]
    assert all(n.new and n.since is None for n in got.needs if n.kind == "bins")


def test_the_day_of_a_bin_is_the_members(monkeypatch):
    # 23:30 UTC on the 28th is the 29th in Berlin.
    now = datetime(2026, 12, 28, 23, 30, tzinfo=timezone.utc)
    rows = [
        {"summary": "Paper", "start": {"dateTime": "2026-12-28T23:30:00+00:00"}},
    ]
    ha = FakeHA(states=CALENDARS, calendars={"calendar.waste": rows})
    connect(monkeypatch, ha, rooms=BINS)
    got = house.morning_needs(now=now, zone=BERLIN)
    assert told(got) == [("bins", "Paper", "today")]
    (asked,) = [r for r in ha.requests if r.url.path.startswith("/api/calendars/")]
    assert asked.url.params["start"] == "2026-12-28T23:00:00+00:00"
    assert asked.url.params["end"] == "2026-12-30T23:00:00+00:00"


@pytest.mark.parametrize("answer", [500, httpx.ConnectError("no")])
def test_a_bin_calendar_that_fails_is_said(monkeypatch, answer):
    got = needs(
        monkeypatch,
        [*CALENDARS, at("binary_sensor.w", "on", "Window", "window")],
        reg=BINS,
        fail={"/api/calendars/": answer},
    )
    assert told(got) == [("open", "Window", "open")]
    assert got.incomplete is True


def test_a_calendar_answer_that_is_no_list_is_a_bad_response(monkeypatch):
    got = needs(
        monkeypatch,
        CALENDARS,
        reg=BINS,
        calendars={"calendar.waste": {"message": "no"}},
    )
    assert (got.needs, got.incomplete) == ((), True)


def test_too_many_bin_calendars_is_said(monkeypatch):
    ids = [f"calendar.w{i:02}" for i in range(11)]
    got = needs(
        monkeypatch,
        [at(i, "off") for i in ids],
        reg=rooms_of(platforms={i: "twentemilieu" for i in ids}),
        calendars={i: waste(("Glass", "2026-12-28")) for i in ids},
    )
    assert told(got) == [("bins", "Glass", "today")]
    assert got.incomplete is True


def test_hidden_entities_and_excluded_cameras_are_left_out(monkeypatch):
    got = needs(
        monkeypatch,
        [
            at("binary_sensor.secret", "on", "Secret window", "window"),
            at("camera.nursery", "unavailable", "Nursery"),
        ],
        reg=rooms_of(skip=frozenset({"binary_sensor.secret"})),
        excluded=("nursery",),
    )
    assert got.needs == ()


def test_without_the_room_list_no_bins_and_no_batteries(monkeypatch):
    ha = FakeHA(
        states=[
            *CALENDARS,
            battery("sensor.phone", "2", "Phone"),
            at("binary_sensor.w", "on", "Window", "window"),
        ]
    )
    connect(monkeypatch, ha, rooms=None)
    got = house.morning_needs(now=NOW, zone=BERLIN)
    assert told(got) == [("open", "Window", "open")]
    assert got.needs[0].room is None
    assert got.incomplete is True


@pytest.mark.parametrize("answer", [500, httpx.ConnectError("no"), 401])
def test_home_assistant_failing_is_an_error(monkeypatch, answer):
    with pytest.raises(HouseReadError):
        needs(monkeypatch, [], fail={"/api/states": answer})


def test_not_connected(monkeypatch):
    def none():
        raise HouseNotConnected("not_configured")

    connect(monkeypatch)
    monkeypatch.setattr(morning.connection, "load_home_assistant", none)
    with pytest.raises(HouseNotConnected):
        house.morning_needs(now=NOW, zone=BERLIN)


def test_a_messy_german_house(monkeypatch):
    states = [at(f"light.lampe_{i}", "unavailable", f"Lampe {i}") for i in range(15)]
    states += [at(f"media_player.box_{i}", "unavailable", f"Box {i}") for i in range(5)]
    states += [at(f"binary_sensor.bewegung_{i}", "on", f"Bewegung {i}", "motion") for i in range(8)]
    states += [at(f"sensor.temperatur_{i}", "21", f"Temperatur {i}") for i in range(10)]
    states += [at(f"cover.rollo_{i}", "open", f"Rollo {i}", "shutter") for i in range(6)]
    states += [battery(f"sensor.akku_{i}", str(40 + i), f"Akku {i}") for i in range(8)]
    states += [
        at("binary_sensor.kuchenfenster", "on", "Küchenfenster"),
        at("binary_sensor.haustur", "off", "Haustür", "door"),
        at("binary_sensor.keller", "unavailable", "Kellerfenster", "window"),
        at("lock.haustur", "jammed", "Haustür Schloss"),
        at("binary_sensor.wasser", "on", "Wassermelder Keller", "moisture"),
        battery("sensor.rauch_akku", "3", "Rauchmelder Akku"),
        at("person.oma", "home", "Oma"),
        at("sensor.broken", "nan", "Kaputt", "battery", unit_of_measurement="%"),
    ]
    assert len(states) == 60
    got = needs(monkeypatch, states)
    assert told(got) == [
        ("alert", "Wassermelder Keller", "wet"),
        ("open", "Haustür Schloss", "jammed"),
        ("open", "Küchenfenster", "open"),
        ("battery", "Rauchmelder Akku", "3%"),
        ("offline", "Kellerfenster", "offline"),
    ]


def test_carbon_monoxide_is_named(monkeypatch):
    got = needs(
        monkeypatch,
        [
            at("binary_sensor.co", "on", "Hall CO", "carbon_monoxide"),
            at("binary_sensor.co2", "unavailable", "Cellar CO", "carbon_monoxide"),
        ],
    )
    assert told(got) == [
        ("alert", "Hall CO", "carbon monoxide detected"),
        ("offline", "Cellar CO", "offline"),
    ]


def test_alarms_go_by_class_and_never_by_name(monkeypatch):
    got = needs(
        monkeypatch,
        [
            at("binary_sensor.gas_boiler", "on", "Gas boiler active"),
            at("binary_sensor.leak_test", "unavailable", "Leak test"),
            at("switch.smoke_machine", "on", "Smoke machine"),
            at("binary_sensor.diag", "on", "Valve smoke", "smoke"),
        ],
        reg=rooms_of(diagnostic=frozenset({"binary_sensor.diag"})),
    )
    assert got.needs == ()


def test_a_rain_sensor_is_no_leak(monkeypatch):
    got = needs(
        monkeypatch,
        [
            at("binary_sensor.rain", "on", "Rain sensor", "moisture"),
            at("binary_sensor.r", "unavailable", "Regenmelder", "moisture"),
            at("binary_sensor.drain", "on", "Drain", "moisture"),
        ],
    )
    assert told(got) == [("alert", "Drain", "wet")]


def test_a_cover_without_a_class_is_an_opening_only_by_these_words(monkeypatch):
    opening = ["Garage", "Gate", "Hof Tor", "Garagentor", "Hinteres Hoftor"]
    other = ["Kitchen door", "Office window", "Monitor", "Balkon", "Haustür"]
    states = [at(f"cover.c{i}", "open", n) for i, n in enumerate(opening + other)]
    states.append(at("cover.g", "unavailable", "Side gate"))
    states.append(at("cover.d", "unavailable", "Patio door"))
    got = needs(monkeypatch, states)
    assert sorted(n.name for n in got.needs if n.kind == "open") == sorted(opening)
    assert [n.name for n in got.needs if n.kind == "offline"] == ["Side gate"]


def test_something_just_too_fresh_yesterday_is_new_today(monkeypatch):
    got = needs(
        monkeypatch,
        [at("binary_sensor.g", "on", "Garage", "garage_door", hours=24, minutes=7)],
    )
    assert [n.new for n in got.needs] == [True]


def test_a_group_is_not_counted_beside_its_windows(monkeypatch):
    reg = rooms_of(platforms={"binary_sensor.all": "group"})
    group = at("binary_sensor.all", "on", "All windows", "window")
    one = at("binary_sensor.w", "on", "Window", "window")
    assert told(needs(monkeypatch, [group, one], reg=reg)) == [("open", "Window", "open")]
    assert told(needs(monkeypatch, [group], reg=reg)) == [("open", "All windows", "open")]


@pytest.mark.parametrize("device,name", [("Nursery sensor", "Back door"), ("Hall", "Hall")])
def test_a_device_name_never_names_an_excluded_camera(monkeypatch, device, name):
    got = needs(
        monkeypatch,
        [at("binary_sensor.back", "unavailable", "Back door", "door")],
        reg=rooms_of(devices={"binary_sensor.back": "d"}, device_names={"d": device}),
        excluded=("nursery",),
    )
    assert [n.name for n in got.needs] == [name]


@pytest.mark.parametrize("stamp", ["9999-12-31T23:59:00+00:00", "0001-01-01T00:00:00+01:00"])
def test_an_impossible_date_does_not_drop_the_house(monkeypatch, stamp):
    leak = at("binary_sensor.w", "on", "Leak", "moisture")
    leak["last_changed"] = stamp
    rows = [{"summary": "Odd", "start": {"dateTime": stamp}}]
    rows += waste(("Paper", "2026-12-28"))
    got = needs(monkeypatch, [*CALENDARS, leak], reg=BINS, calendars={"calendar.waste": rows})
    assert told(got) == [("alert", "Leak", "wet"), ("bins", "Paper", "today")]
