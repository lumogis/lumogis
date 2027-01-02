# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The morning message (LUM-950): what is gathered, when it is sent and what it says."""

from __future__ import annotations

import logging
import uuid
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from models.calendar import CalendarOccurrence
from models.notifications import NotificationType
from models.reminders import ReminderOut
from models.reminders import RemindersResponse
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.house.morning import HouseNeeds
from services.house.morning import Need
from services.notifications import dispatcher
from tests.reminders_memory_store import RemindersMemoryStore

from services import day_facts
from services import house
from services import reminders
from services import today
from services import triage_surfacing

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 28, 7, 5, tzinfo=BERLIN)


def local(day, hour=0, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=BERLIN)


def occ(title, start, *, hours=1, all_day=False, location=""):
    return CalendarOccurrence(
        uid=title,
        occurrence="",
        title=title,
        location=location,
        description="",
        starts_at=start,
        ends_at=start + timedelta(hours=24 if all_day else hours),
        all_day=all_day,
        object_url="",
    )


def reminder(text, *, state="due", rings_at=None):
    return ReminderOut(
        id=uuid.uuid4(),
        text=text,
        date=date(2026, 12, 28),
        time="09:00",
        repeat="none",
        every=1,
        weekdays=[],
        timezone="Europe/Berlin",
        state=state,
        when="today",
        rings_at=rings_at,
        due_at=local(27, 9) if state == "due" else None,
        snoozed_until=None,
    )


def need(kind, name, words="open", *, new=False):
    return Need(kind, name, words, None, None, new)


def house_of(*needs):
    return HouseNeeds(tuple(needs), False)


class Day:
    """What the readers find; each test sets what it needs."""

    def __init__(self):
        self.events: list[CalendarOccurrence] = []
        self.due: list[ReminderOut] = []
        self.coming: list[ReminderOut] = []
        self.emails = 0
        self.sent: list = []


@pytest.fixture
def day(monkeypatch):
    found = Day()
    monkeypatch.setattr(day_facts, "occurrences", lambda _u, **_k: (list(found.events), False))
    monkeypatch.setattr(
        reminders,
        "list_for",
        lambda _u: RemindersResponse(
            due=found.due, coming_up=found.coming, paused=[], can_ring=True
        ),
    )
    monkeypatch.setattr(triage_surfacing, "count_needs_you_email", lambda _u: found.emails)
    monkeypatch.setattr(dispatcher, "emit", found.sent.append)
    return found


def send(day, house=None):
    sent = today.send("anna", NOW, BERLIN, house)
    assert sent == bool(day.sent)
    return day.sent[-1] if day.sent else None


# --- when it is sent ------------------------------------------------------------------------


def test_nothing_sends_nothing(day):
    assert send(day, house_of()) is None
    assert send(day, None) is None


def test_only_email_is_todays_message_and_link(day):
    day.emails = 3
    note = send(day, house_of())

    assert (note.title, note.body) == triage_surfacing.brief_copy(3)
    assert note.notification_type == NotificationType.SIGNAL_MORNING_BRIEF
    assert note.user_id == "anna"
    assert note.metadata == {
        "count": 3,
        "target_path": "/email",
        "needs_email_consent": True,
        "notification_tag": "morning-2026-12-28",
    }


def test_email_and_one_old_house_fact_is_the_whole_message(day):
    day.emails = 1
    note = send(day, house_of(need("open", "Cellar window")))

    assert (note.title, note.body) == ("Today", "Open: Cellar window. 1 email needs you.")
    assert note.metadata == {
        "count": 1,
        "target_path": "/today",
        "needs_email_consent": True,
        "notification_tag": "morning-2026-12-28",
    }


def test_old_house_facts_alone_stay_silent_and_are_named_with_another_reason(day):
    old = house_of(need("battery", "Hall sensor", "8%"))
    assert send(day, old) is None

    day.due = [reminder("Pay the rent")]
    assert send(day, old).body == "Reminder: Pay the rent. Low battery: Hall sensor."


def test_a_new_house_fact_is_a_reason(day):
    note = send(day, house_of(need("open", "Cellar window", new=True)))
    assert note.body == "Open: Cellar window."


def test_reminders_due_and_ringing_today(day):
    day.due = [reminder("Due")]
    day.coming = [
        reminder("Tonight", state="coming_up", rings_at=local(28, 23, 59)),
        reminder("Tomorrow", state="coming_up", rings_at=local(29, 0, 0)),
    ]
    assert send(day).body == "Reminders: Due, Tonight."


def test_a_reminder_snoozed_until_tomorrow_that_rings_today_is_listed(monkeypatch):
    import config

    store = RemindersMemoryStore()
    monkeypatch.setitem(config._instances, "metadata_store", store)
    store.rows["r"] = {
        "id": str(uuid.uuid4()),
        "user_id": "anna",
        "text": "Water the plants",
        "start_date": date(2026, 12, 1),
        "at_time": time(20, 0),
        "timezone": "Europe/Berlin",
        "repeat": "day",
        "every": 1,
        "weekdays": "",
        "paused": False,
        "next_at": local(28, 20),
        "due_at": local(27, 20),
        "snoozed_until": local(29, 9),
        "created_at": local(1),
    }
    got = today.reminders_today("anna", NOW, BERLIN)
    assert [r.text for r in got] == ["Water the plants"]


def test_appointments_whole_days_first_then_by_time(day):
    day.events = [
        occ("Dentist", local(28, 10, 40), location="High St"),
        occ("Night shift", local(27, 22), hours=10),  # began yesterday
        occ("Sam's birthday", local(28), all_day=True),
    ]
    got, incomplete = today.appointments("anna", NOW, BERLIN)

    assert [(a.time, a.title, a.all_day) for a in got] == [
        ("", "Sam's birthday", True),
        ("", "Night shift", False),
        ("10:40", "Dentist", False),
    ]
    assert got[2].location == "High St"
    assert incomplete is False
    assert send(day).body == "10:40 Dentist, Sam's birthday and 1 more."


def test_appointments_are_asked_for_the_members_whole_day(monkeypatch):
    asked = {}

    def read(user_id, **kw):
        asked.update(kw, user_id=user_id)

    monkeypatch.setattr(day_facts, "occurrences", read)
    assert today.appointments("anna", NOW, BERLIN) is None
    assert asked == {"user_id": "anna", "start": local(28), "end": local(29), "zone": BERLIN}


def test_an_appointment_that_is_over_is_not_in_the_message(day):
    day.events = [occ("Early run", local(28, 5)), occ("Dentist", local(28, 10, 40))]
    assert send(day).body == "10:40 Dentist."
    assert [a.title for a in today.appointments("anna", NOW, BERLIN)[0]] == ["Early run", "Dentist"]

    day.sent.clear()
    day.events = [occ("Early run", local(28, 5))]
    assert send(day) is None


def test_an_appointment_from_before_today_is_named_but_no_reason(day):
    day.events = [occ("Holiday", local(26), hours=24 * 5, all_day=False)]
    assert send(day) is None

    day.emails = 2
    note = send(day)
    assert note.body == "Holiday. 2 emails need you."
    assert note.metadata["needs_email_consent"] is True


@pytest.mark.parametrize("other", ["appointment", "reminder", "house"])
def test_another_reason_needs_no_email_consent(day, other):
    day.emails = 1
    house = None
    if other == "appointment":
        day.events = [occ("Dentist", local(28, 10, 40))]
    elif other == "reminder":
        day.due = [reminder("Pay")]
    else:
        house = house_of(need("open", "Window", new=True))
    assert send(day, house).metadata["needs_email_consent"] is False


def test_at_most_four_bins_are_named():
    got = body(needs=[need("bins", n, "today", new=True) for n in "abcdef"])
    assert got == "Bins today: a, b, c, d and 2 more."


# --- what it says ---------------------------------------------------------------------------


def body(appointments=(), due=(), emails=0, needs=()):
    return today.compose(list(appointments), list(due), emails, house_of(*needs)).body


def appointment(title, time="10:40"):
    return today.Appointment(time=time, title=title, location="", all_day=not time)


def test_every_part_in_its_order():
    got = body(
        appointments=[appointment("Dentist")],
        due=[reminder("Pay the rent")],
        emails=3,
        needs=[
            need("alert", "Laundry leak", "wet", new=True),
            need("bins", "Recycling", "today"),
            need("bins", "Garden", "today"),
            need("open", "Garage door"),
            need("open", "Front door", "unlocked"),
            need("bins", "Paper", "tomorrow"),
            need("battery", "Hall", "8%"),
            need("offline", "Back door", "offline"),
        ],
    )
    assert got == (
        "Laundry leak: wet. 10:40 Dentist. Bins today: Recycling, Garden. Bins tomorrow: Paper. "
        "Reminder: Pay the rent. Open: Garage door, Front door (unlocked). 3 emails need you. "
        "Low battery: Hall. Offline: Back door."
    )


def test_long_lists_are_counted():
    got = body(
        appointments=[appointment("Dentist"), appointment("Play", "15:00"), appointment("A", "16")],
        due=[reminder("A"), reminder("B"), reminder("C")],
    )
    assert got == "10:40 Dentist, 15:00 Play and 1 more. Reminders: A, B and 1 more."
    assert body(needs=[need("alert", n, "wet", new=True) for n in "abc"]) == (
        "a: wet, b: wet and 1 more."
    )
    assert body(needs=[need("open", n, new=True) for n in "abc"]) == "Open: a, b, c."
    assert body(needs=[need("open", n, new=True) for n in "abcde"]) == (
        "5 doors, windows or locks are open."
    )


def test_a_whole_day_appointment_has_no_time():
    assert body(appointments=[appointment("Sam's birthday", "")]) == "Sam's birthday."


def test_a_long_message_leaves_whole_parts_out():
    long = "x" * 60
    got = body(
        appointments=[appointment(long), appointment(long)],
        due=[reminder(long)],
        emails=2,
        needs=[need("alert", "Leak", "wet", new=True), need("open", long), need("open", long)],
    )
    cut = "x" * 39 + "…"
    # The open things no longer fit; the shorter email sentence after them still does.
    assert got == (
        f"Leak: wet. 10:40 {cut}, 10:40 {cut}. Reminder: {cut}. 2 emails need you. More in Lumogis."
    )
    assert len(got) <= today.MAX_BODY


def test_a_text_of_exactly_the_limit_is_whole():
    parts = ["a" * 114, "b" * 115]
    assert today._fitted(parts) == " ".join(parts)
    assert today._fitted(["a" * 115, "b" * 115]) == "a" * 115 + " More in Lumogis."


def test_control_and_direction_characters_never_reach_the_lock_screen():
    title = "Pay\nnow\x00 \u202eevil\u2066 \ud800\u200b family \U0001f468\u200d\U0001f467"
    got = body(appointments=[appointment(title)])
    assert got == "10:40 Pay now evil family \U0001f468\u200d\U0001f467."
    assert body(due=[reminder("\u202e \x07")]) == "Reminder: (no name)."


# --- when a part fails ----------------------------------------------------------------------


def test_a_part_that_fails_is_left_out_and_nothing_private_is_logged(day, monkeypatch, caplog):
    def boom(*_a, **_k):
        raise RuntimeError("Dentist zebra")

    day.due = [reminder("Pay the rent")]
    monkeypatch.setattr(day_facts, "occurrences", boom)
    with caplog.at_level(logging.DEBUG):
        note = send(day, house_of(need("open", "Zebra window", new=True)))
    assert note.body == "Reminder: Pay the rent. Open: Zebra window."

    monkeypatch.setattr(reminders, "list_for", boom)
    day.emails = 1
    with caplog.at_level(logging.DEBUG):
        note = send(day, None)
    assert note.body == "1 email needs you today"

    assert "anna" in caplog.text and "RuntimeError" in caplog.text
    for private in ("Zebra", "zebra", "Dentist", "rent"):
        assert private not in caplog.text


# --- the house ------------------------------------------------------------------------------


def reading(monkeypatch, *answers):
    left = list(answers)

    def read(**_kw):
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(house, "morning_needs", read)
    return left


def test_a_busy_house_is_tried_for_about_20_seconds(monkeypatch):
    facts = house_of(need("open", "W"))
    # A try takes two seconds of waiting for a slot; two page reads hold them up to 15.
    ticks = iter(range(0, 1000, 2))
    monkeypatch.setattr(today.clock, "monotonic", lambda: next(ticks))
    reading(monkeypatch, *[HouseBusy()] * 7, facts)
    assert today.house_needs(NOW, BERLIN) == facts

    left = reading(monkeypatch, *[HouseBusy()] * 10, facts)
    assert today.house_needs(NOW, BERLIN) is None
    assert left == [facts]


@pytest.mark.parametrize(
    "error", [HouseNotConnected("off"), HouseReadError("auth"), RuntimeError()]
)
def test_a_house_that_cannot_be_read_is_left_out(monkeypatch, error):
    reading(monkeypatch, error)
    assert today.house_needs(NOW, BERLIN) is None


# --- the page's email -----------------------------------------------------------------------


def test_the_email_count_is_never_less_than_the_list(monkeypatch):
    monkeypatch.setattr(day_facts, "waiting_email", lambda _u, **_k: ["a", "b"])
    monkeypatch.setattr(triage_surfacing, "count_needs_you_email", lambda _u: 0)
    assert today.email("anna", BERLIN) == (2, ["a", "b"])
