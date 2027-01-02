# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A wish in chat to a card (ADR 454): the word gate, and what code decides over the model's
fields. The model is replaced by the fields it might fill in."""

from __future__ import annotations

import pytest
from models.chat_actions import PROPOSAL
from models.structured_tasks import ChatAutomationReply
from services.house import connection
from services.reminder_text import clock_words
from tests._automation_house import house
from tests._automation_house import rooms

from services import chat_automations as chat

# -- the gate ---------------------------------------------------------------------------------

WISHES = [
    "Turn off the kitchen light at 11 every night.",
    "kitchen light off at 11 every night",
    "Switch the porch light on at sunset.",
    "Every weekday at 6:30 open the bedroom blinds and turn the hallway light on",
    "When the laundry window has been open for 20 minutes, turn on the kitchen light",
    "Turn the light off at 11",
    "Can you turn the hall light on at sunset?",
    "turn the hallway light on when motion is seen in the hall",
    "Wenn die Flurtür aufgeht, soll das Flurlicht angehen.",
    "Schalte die Außenbeleuchtung eine halbe Stunde vor Sonnenaufgang aus",
    "jeden Abend um 10 Licht aus",
    "Kannst du jeden Morgen um 7 die Rollläden hochfahren?",
    "start the robot vacuum monday wednesday and friday at 10am",
    "unlock the front door every day at 5pm",
]

ORDINARY = [
    "turn off the kitchen light",
    "Turn on the lights in the living room",
    "open the blinds",
    "is the porch light on?",
    "What time does the porch light go on at night?",
    "When is the next bin day?",
    "when does the sun set today",
    "Why is the heating on every night?",
    "How do I turn off updates at night?",
    "Did I leave the light on when I left?",
    "remind me every day at 8 to take my pills",
    "Remind me to close the windows when it rains",
    "don't forget to switch off the oven at 5pm",
    "add milk to the shopping list",
    "put bin bags on my list for every Monday",
    "note: turn the mattress every Sunday",
    "write down that the boiler was serviced on Monday at 3pm",
    "delete the automation that turns the porch light on at sunset",
    "please remove the sunset automation",
    "Change the automation for the porch light to 7pm",
    "disable the automation that opens the blinds every morning",
    "what's the weather like on Monday",
    "I went for a run at 7",
    "The meeting on Friday was moved to 3pm",
    "Tell me a joke",
    "Summarise the letter from the council",
    "Who is at home?",
    "Where is the robot vacuum?",
    "How warm is it in the bedroom?",
    "Thanks, that's all for today",
    "Good morning",
    "Explain how sunset times are worked out",
    "Draft an email to Sam about Tuesday",
    "What did the plumber say every time?",
    "Wie spät ist es?",
    "Wann geht die Sonne unter?",
    "Erinnere mich um 8 an die Tabletten",
    "Setz Milch auf die Einkaufsliste",
    "Was steht am Montag an?",
    "Schalte das Licht aus",
    "I love a good sunrise",
    "We open the shop every day",  # a word for switching and a rhythm: the model is asked
]


@pytest.mark.parametrize("message", WISHES)
def test_gate_lets_wishes_through(message):
    assert chat.may_be_wish(message)


@pytest.mark.parametrize("message", ORDINARY[:-1])
def test_gate_keeps_ordinary_messages(message):
    assert not chat.may_be_wish(message)


def test_gate_is_only_words():
    assert len(ORDINARY) >= 40 and chat.may_be_wish(ORDINARY[-1])
    assert not chat.may_be_wish("turn off the light at 11 " + "x" * 300)


# -- the fields -------------------------------------------------------------------------------


def act(do, device, value=-1, words="", room=""):
    return {
        "words": words or f"{do} {device}",
        "do": do,
        "device": device,
        "room": room,
        "value": value,
    }


def reply(*actions, **fields):
    base = {
        "wants": "automation",
        "starts": "time",
        "at": "23:00",
        "offset_minutes": 0,
        "start_words": "",
        "start_device": "",
        "start_room": "",
        "start_change": "none",
        "for_minutes": 0,
        "weekdays": [],
        "actions": list(actions) or [act("turn_off", "kitchen light")],
        "also_wants": "nothing",
    }
    return ChatAutomationReply.model_validate(base | fields)


@pytest.fixture
def asked(monkeypatch):
    """What would be prepared: ``(start, weekdays, wishes)``."""
    seen = []

    def prepare(start, weekdays, wishes, message, deadline, start_words=None):
        seen.append((start, weekdays, wishes))
        raise chat.automations.Cannot("x")

    monkeypatch.setattr(chat.automations, "prepare", prepare)
    return seen


def said(message, **fields):
    actions = fields.pop("actions", ())
    answer = chat.prepare_card(reply(*actions, **fields), message)
    return None if answer is None else answer.text


@pytest.mark.parametrize(
    ("message", "model_at", "at"),
    [
        ("kitchen light off at 11 every night", "23:00", "23:00"),
        ("Turn off the kitchen light at 11pm", "11:00", "23:00"),  # a sure reading wins
        ("Turn off the kitchen light at 7 in the morning", "19:00", "07:00"),
        ("jeden Abend um 10 Küchenlicht aus", "10:00", "22:00"),
        ("um 23 Uhr Küchenlicht aus", "11:00", "23:00"),
        ("Every weekday at 6:30 turn off the kitchen light", "06:30", "06:30"),
        ("at 7 turn off the kitchen light", "19:00", "19:00"),
        ("turn off the kitchen light at midnight", "12:00", "00:00"),
        ("turn off the kitchen light at half past six every morning", "18:30", "06:30"),
    ],
)
def test_time(asked, message, model_at, at):
    said(message, at=model_at)
    assert asked[0][0].at == at


@pytest.mark.parametrize(
    ("message", "model_at"),
    [
        ("turn off the kitchen light at 7", "09:00"),  # not the same nor twelve hours off
        ("turn off the kitchen light at 7", ""),
        ("turn off the kitchen light every night", "23:00"),  # no time read: not the model's
    ],
)
def test_no_time_asks(asked, message, model_at):
    assert said(message, at=model_at) == chat.AT_WHAT_TIME and asked == []


@pytest.mark.parametrize(
    ("message", "days"),
    [
        ("light off at 11pm every night", []),
        ("light off at 11pm every weekday", ["mon", "tue", "wed", "thu", "fri"]),
        ("light off at 11pm at weekends", ["sat", "sun"]),
        ("light off at 11pm on Fridays", ["fri"]),
        ("light off at 11pm monday to thursday", ["mon", "tue", "wed", "thu"]),
        ("light off at 11pm from monday until wednesday", ["mon", "tue", "wed"]),
        ("light off at 11pm friday to monday", ["mon", "fri", "sat", "sun"]),
        ("Montag bis Freitag um 23 Uhr Licht aus", ["mon", "tue", "wed", "thu", "fri"]),
        ("turn the light off monday wednesday and friday at 10am", ["mon", "wed", "fri"]),
    ],
)
def test_weekdays(asked, message, days):
    said(message, actions=[act("turn_off", "light")], at="23:00")
    assert asked[0][1] == days


@pytest.mark.parametrize(
    "message",
    [
        "turn off the kitchen light at 11pm every other Monday",
        "turn off the kitchen light at 11pm tomorrow",
        "turn off the kitchen light in 20 minutes every day",
        "turn off the kitchen light at 11pm on the 1st of every month",
    ],
)
def test_more_than_weekdays(asked, message):
    assert said(message) in (chat.ONLY_WEEKDAYS, chat.FOR_HOW_LONG) and asked == []


@pytest.mark.parametrize(
    ("message", "also", "sentence"),
    [
        ("light on at 6pm and off at 11pm", "nothing", chat.ANOTHER_TIME),
        ("light on at sunset and off at 11pm", "another_time", chat.ANOTHER_TIME),
        ("light on at 6pm until 11", "nothing", chat.ANOTHER_TIME),
        ("Licht um 18 Uhr an und später wieder aus", "nothing", chat.ANOTHER_TIME),
        ("turn on the light at 6pm for 2 hours", "nothing", chat.FOR_HOW_LONG),
        ("Licht um 18 Uhr für 10 Minuten an", "nothing", chat.FOR_HOW_LONG),
        ("turn off the light at 11pm unless someone is home", "nothing", chat.A_CONDITION),
        ("Licht um 23 Uhr aus, aber nur wenn es regnet", "a_condition", chat.A_CONDITION),
        ("turn off all lights at 11pm except the hall light", "nothing", chat.AN_EXCEPTION),
        ("alle Lichter um 23 Uhr aus außer im Flur", "nothing", chat.AN_EXCEPTION),
        ("turn on the light red at 11pm", "something_else", chat.SOMETHING_ELSE),
        ("turn off the light at 11pm and tell me", "nothing", chat.SOMETHING_ELSE),
        (
            "turn off the light at 11pm and run the bedtime scene",
            "something_else",
            chat.SOMETHING_ELSE,
        ),
    ],
)
def test_half_a_wish_is_no_card(asked, message, also, sentence):
    assert said(message, also_wants=also) == sentence and asked == []


@pytest.mark.parametrize(
    ("message", "also"),
    [
        ("turn off the light at 11pm every night", "another_time"),
        ("turn off the light at 11pm every night", "for_how_long"),
        ("turn off the light at 11pm every night", "a_condition"),
        ("turn off the light at 11pm every night", "an_exception"),
        ("turn off the light at 11pm every night", "something_else"),
        ("turn off the light when it's 11pm", "nothing"),
        ("turn off the light at sunset when it gets dark", "nothing"),
    ],
)
def test_the_models_hint_alone_stops_nothing(asked, message, also):
    said(message, also_wants=also, at="23:00", starts="sunset" if "sunset" in message else "time")
    assert len(asked) == 1


def test_other_start_and_other_wants(asked):
    assert said("turn off the heating when everybody left", starts="other") == chat.CANNOT_START
    assert said("turn off the light", wants="something_else") is None
    assert asked == []


@pytest.mark.parametrize(
    ("message", "starts", "offset", "got"),
    [
        ("porch on at sunset", "sunset", 0, ("sunset", 0)),
        ("porch on when it gets dark", "sunset", 0, ("sunset", 0)),
        ("porch on at sunset", "sunrise", 0, ("sunset", 0)),  # the message's word wins
        ("porch on 45 minutes after sunset", "sunset", 45, ("sunset", 45)),
        ("porch off 30 minutes before sunrise", "sunrise", 30, ("sunrise", -30)),
        ("porch off eine halbe Stunde vor Sonnenaufgang", "sunrise", -30, ("sunrise", -30)),
        ("porch on at sunset", "sunset", 20, ("sunset", 0)),  # no minutes were said
    ],
)
def test_sun(asked, message, starts, offset, got):
    said(message, starts=starts, offset_minutes=offset, actions=[act("turn_on", "porch")])
    start = asked[0][0]
    assert (start.kind, start.offset_minutes) == got


def test_sun_without_a_sun_word_is_an_ordinary_turn(asked):
    assert said("porch on every evening", starts="sunset") is None and asked == []


@pytest.mark.parametrize("minutes", [0, 200])
def test_sun_offset_that_cannot_be(asked, minutes):
    got = said("porch on 200 minutes after sunset", starts="sunset", offset_minutes=minutes)
    assert got == chat.BAD_OFFSET


def _device(message, **fields):
    base = {
        "starts": "device",
        "start_words": "when the back door opens",
        "start_device": "back door",
        "start_change": "opens",
        "actions": [act("turn_on", "hall light")],
    }
    return said(message, **(base | fields))


def test_device_start(asked):
    _device("when the back door opens turn on the hall light")
    wish = asked[0][0]
    assert (wish.change, wish.device, wish.for_minutes) == ("opens", "back door", 0)


def test_device_start_with_minutes(asked):
    message = "when the back door has been open for 5 minutes turn on the hall light"
    _device(message, for_minutes=5, start_words="when the back door has been open for 5 minutes")
    assert asked[0][0].for_minutes == 5


@pytest.mark.parametrize(
    ("message", "sentence"),
    [
        ("when the back door opens at 11pm turn on the hall light", chat.A_CONDITION),
        ("when the back door opens after sunset turn on the hall light", chat.A_CONDITION),
        ("when the back door opens turn on the hall light for 2 minutes", chat.FOR_HOW_LONG),
    ],
)
def test_device_start_with_more(asked, message, sentence):
    assert _device(message) == sentence and asked == []


@pytest.mark.parametrize(
    ("message", "fields"),
    [
        ("unlock the front door at 5pm every day", {"actions": [act("turn_on", "front door")]}),
        ("Haustür um 17 Uhr abschließen", {"actions": [act("close", "Haustür")]}),
        ("disarm at 7am every day", {"actions": [act("turn_off", "house")]}),
        ("at 7am turn off the alarm", {"actions": [act("turn_off", "alarm")]}),
        ("lock at 11pm", {"actions": [act("lock", "front door")]}),
    ],
)
def test_locks_and_alarms_are_said_off_limits(asked, message, fields):
    assert said(message, at="17:00", **fields) == chat.OFF_LIMITS and asked == []


@pytest.mark.parametrize(
    "message",
    [
        "when I unlock the front door turn on the hall light",
        "turn on the hall light when I unlock the front door",
        "When the front door is locked, turn on the hall light",
    ],
)
def test_a_lock_may_start_it(asked, message):
    start_words = message.split(",")[0].split(" turn on")[0]
    if not message.lower().startswith("when"):
        start_words = message[message.index("when") :]
    _device(message, start_words=start_words, start_device="front door", start_change="unlocks")
    assert len(asked) == 1


def test_start_words_the_model_changed_still_leave_the_action(asked):
    message = "When the front door is unlocked, turn on the hall light"
    _device(message, start_words="front door unlocked", start_change="unlocks")
    assert len(asked) == 1


@pytest.mark.parametrize(
    "message",
    [
        "turn off the kitchen and hall lights at 11pm",
        "turn off the light at 11pm on Monday and Friday",
        "turn off the light at 11pm every Saturday and on Sunday",
    ],
)
def test_and_that_joins_no_second_thing(asked, message):
    said(message)
    assert len(asked) == 1


@pytest.mark.parametrize(
    ("message", "action", "wish"),
    [
        ("dim the lamp to 30 percent at 9pm", act("turn_on", "lamp", 30), ("set_brightness", 30.0)),
        (
            "set the heating to 22 degrees at 9pm",
            act("turn_on", "heating", 22),
            ("set_temperature", 22.0),
        ),
        ("turn the fan to 50% at 9pm", act("turn_on", "fan", 50), ("set_fan_speed", 50.0)),
        ("turn the radio to 20% at 9pm", act("turn_on", "radio", 20), ("set_volume", 20.0)),
        ("turn on the lamp at 9pm", act("turn_on", "lamp", 100), ("turn_on", None)),  # not said
    ],
)
def test_values(asked, message, action, wish):
    said(message, actions=[action], at="21:00")
    assert (asked[0][2][0].action, asked[0][2][0].value) == wish


@pytest.mark.parametrize(
    ("message", "action"),
    [
        ("please do something with the lamp at 9pm", act("other", "lamp")),
        ("dim the lamp at 9pm", act("set_brightness", "lamp")),
    ],
)
def test_not_possible(asked, message, action):
    assert said(message, actions=[action], at="21:00") == chat.NOT_POSSIBLE and asked == []


def test_no_actions_is_not_possible(asked):
    got = chat.prepare_card(reply(actions=[]), "at 11pm on")
    assert got.text == chat.NOT_POSSIBLE


def test_clock_words_on_whole_wishes():
    words = clock_words("kitchen light off at 11 every night")
    assert [(t.hour, sure) for t, sure in words.times] == [(23, True)] and not words.weekdays
    words = clock_words("Jeden Sonntag um viertel nach neun die Heizung auf 22 Grad stellen")
    assert [(t.hour, t.minute) for t, _ in words.times] == [(9, 15)] and words.weekdays == ("sun",)
    assert clock_words("open for 20 minutes").times == ()
    assert clock_words("every other monday").beyond_week


# -- the whole way, with a house ----------------------------------------------------------------


def test_a_card(monkeypatch):
    connection.clear_cache()
    house(monkeypatch, rooms=rooms(Kitchen=("light.kitchen",)))
    got = chat.prepare_card(reply(), "Turn off the kitchen light at 11 every night.")
    assert got.text == chat.CARD_TEXT and got.card.state == "open"
    assert got.card.lines.when == "Every day at 23:00"
    assert got.card.lines.does == ["Turn off Kitchen light (Kitchen)"]
    # What is saved on the message reads back as the same card.
    assert PROPOSAL.validate_python(got.card.model_dump()) == got.card
    connection.clear_cache()


@pytest.mark.parametrize(
    ("house_kw", "device", "sentence"),
    [
        ({"has_component": False}, "kitchen light", chat.NEWER_COMPONENT),
        ({"fail": {"/api/states": 500}}, "kitchen light", chat.UNREACHABLE),
        ({}, "freezer", chat.OFF_LIMITS),
        ({}, "submarine", "I couldn't find that device. Nothing was saved."),
    ],
)
def test_no_card(monkeypatch, house_kw, device, sentence):
    connection.clear_cache()
    house(monkeypatch, **house_kw)
    got = chat.prepare_card(
        reply(act("turn_off", device)), f"Turn off the {device} at 11 every night."
    )
    assert got.card is None and got.text == sentence
    connection.clear_cache()


def test_which_one(monkeypatch):
    connection.clear_cache()
    house(monkeypatch)
    got = chat.prepare_card(
        reply(act("turn_off", "light")), "Turn off the light at 11 every night."
    )
    assert got.card is None and got.text.startswith("Which one do you mean: ")
    connection.clear_cache()


def test_the_sentences_say_nothing_happened_and_have_no_dash():
    texts = [v for k, v in vars(chat).items() if k.isupper() and isinstance(v, str)]
    assert not [t for t in texts if "—" in t and t is not chat.SYS]


def test_dark_is_sunset_when_the_model_does_not_know(monkeypatch):
    connection.clear_cache()
    house(monkeypatch)
    got = chat.prepare_card(
        reply(act("turn_on", "kitchen light"), starts="other", at=""),
        "Turn on the kitchen light when it gets dark",
    )
    assert got.card.automation.start.kind == "sunset"
    connection.clear_cache()


def test_turning_on_a_vacuum_is_starting_it():
    message = "turn on the robot vacuum at 10am every day"
    [wish] = chat._wishes(reply(act("turn_on", "robot vacuum")), message)
    assert wish.action == "start_cleaning"
