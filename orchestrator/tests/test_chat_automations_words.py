# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Every word of a wish is understood, or there is no card (ADR 454): the wish, the model's
fields and the card or sentence, on a house with English and German names."""

from __future__ import annotations

import time
from dataclasses import replace

import pytest
from services.house import connection
from services.house import registry
from tests._automation_house import STATES
from tests._automation_house import house
from tests._house_fakes import state
from tests.test_chat_automations import act
from tests.test_chat_automations import reply

from services import automation_words
from services import chat_automations as chat

HOUSE = STATES + [
    state("light.bedroom", "off", "Bedroom light"),
    state("light.bedside", "on", "Bedside lamp"),
    state("light.flur", "off", "Flurlicht"),
    state("light.kueche", "off", "Küchenlicht"),
    state("light.stehlampe", "off", "Stehlampe"),
    state("cover.schlaf", "open", "Schlafzimmer Rollo", dc="shutter"),
    state("cover.bed_blind", "open", "Bedroom blind", dc="blind"),
    state("switch.coffee", "off", "Coffee machine"),
    state("binary_sensor.laundry_window", "off", "Laundry window", dc="window"),
]

_AREAS = {
    "Kitchen": ("Küche", "light.kitchen", "switch.coffee", "light.kueche"),
    "Hall": ("Flur", "light.hall", "binary_sensor.hall_motion", "light.flur"),
    "Porch": ("Veranda", "light.porch"),
    "Bedroom": ("Schlafzimmer", "light.bedroom", "light.bedside", "fan.bedroom", "cover.bed_blind"),
    "Living room": ("Wohnzimmer", "climate.living", "media_player.tv", "light.stehlampe"),
    "Office": ("Büro", "cover.blind", "switch.fan_plug"),
    "Laundry": ("Waschküche", "binary_sensor.laundry_window"),
}
ROOMS = registry.Registry(
    "full",
    {f"a{n}": name for n, name in enumerate(_AREAS)},
    {eid: f"a{n}" for n, row in enumerate(_AREAS.values()) for eid in row[1:]},
    area_aliases={f"a{n}": (row[0],) for n, row in enumerate(_AREAS.values())},
)

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]


@pytest.fixture(autouse=True)
def home(monkeypatch):
    connection.clear_cache()
    fake = house(monkeypatch, rooms=ROOMS, states=HOUSE)
    yield fake
    connection.clear_cache()


def on(device, **kw):
    return act("turn_on", device, **kw)


def off(device, **kw):
    return act("turn_off", device, **kw)


def at(time, *actions, **fields):
    return (list(actions), {"at": time, **fields})


def sun(kind, *actions, offset=0, **fields):
    return (list(actions), {"starts": kind, "at": "", "offset_minutes": offset, **fields})


def when(words, device, change, *actions, **fields):
    return (
        list(actions),
        {
            "starts": "device",
            "at": "",
            "start_words": words,
            "start_device": device,
            "start_change": change,
            **fields,
        },
    )


def answer(message, wish):
    actions, fields = wish
    got = chat.prepare_card(reply(*actions, **fields), message)
    assert got is not None
    return got


def card(got):
    assert got.card is not None, got.text
    return f"{got.card.lines.when} | {'; '.join(got.card.lines.does)}"


KITCHEN = off("kitchen light")
HALL = on("hall light")
FLUR = on("Flurlicht")
FLUR_OFF = off("Flurlicht")
DAILY7 = "Every day at 07:00 | "
ON_HALL = "Turn on Hall light (Hall)"
ON_FLUR = "Turn on Flurlicht (Hall)"
OFF_KITCHEN = "Turn off Kitchen light (Kitchen)"

# -- ordinary wishes that must give the right card ----------------------------------------------

GOOD = [
    # The part of the day stands away from the time, or the model calls the start "other".
    (
        "Schalte jeden Abend das Flurlicht um 10 Uhr aus",
        at("10:00", FLUR_OFF),
        "Every day at 22:00 | Turn off Flurlicht (Hall)",
    ),
    (
        "Nachts das Flurlicht um 11 Uhr ausschalten",
        at("11:00", FLUR_OFF),
        "Every day at 23:00 | Turn off Flurlicht (Hall)",
    ),
    (
        "at 11 every night switch off the kitchen light",
        at("", KITCHEN, starts="other"),
        "Every day at 23:00 | " + OFF_KITCHEN,
    ),
    (
        "Turn the kitchen and hall lights off at 11pm",
        at("23:00", KITCHEN, off("hall light")),
        f"Every day at 23:00 | {OFF_KITCHEN}; Turn off Hall light (Hall)",
    ),
    (
        "Schalte das Flurlicht Montag und Freitag um 23 Uhr aus",
        at("23:00", FLUR_OFF, weekdays=["mon", "fri"]),
        "Every Monday and Friday at 23:00 | Turn off Flurlicht (Hall)",
    ),
    (
        "set the living room heating to 21.5 degrees at 6am every day",
        at("06:00", act("set_temperature", "living room heating", value=21)),
        None,
    ),
    (
        "Stelle jeden Tag um 6 Uhr das living heating auf 21,5 Grad",
        at("06:00", act("set_temperature", "living heating", value=21)),
        "Every day at 06:00 | Set Living heating (Living room) to 21.5 degrees",
    ),
    (
        "turn off the kitchen light at 11 every night",
        at("23:00", KITCHEN),
        "Every day at 23:00 | " + OFF_KITCHEN,
    ),
    (
        "Kitchen light off at 11pm, please",
        at("23:00", KITCHEN),
        "Every day at 23:00 | " + OFF_KITCHEN,
    ),
    (
        "every night at 11pm switch off the kitchen light",
        at("23:00", KITCHEN),
        "Every day at 23:00 | " + OFF_KITCHEN,
    ),
    (
        "Can you please turn on the hall light every day at 7am?",
        at("07:00", HALL),
        DAILY7 + ON_HALL,
    ),
    (
        "Could you switch on the porch lamp every evening at 7?",
        at("19:00", on("porch lamp")),
        "Every day at 19:00 | Turn on Porch lamp (Porch)",
    ),
    ("I want the hall light to turn on at 7 in the morning", at("07:00", HALL), DAILY7 + ON_HALL),
    ("I'd like the hall light on at 7am every day", at("07:00", HALL), None),
    (
        "make sure the kitchen light is off at midnight",
        at("00:00", KITCHEN),
        "Every day at 00:00 | " + OFF_KITCHEN,
    ),
    ("automatically turn the hall light on at 7am", at("07:00", HALL), DAILY7 + ON_HALL),
    ("hey, turn the hall light on at 7am daily", at("07:00", HALL), DAILY7 + ON_HALL),
    (
        "turn on the light in the kitchen at 6am on weekdays",
        at("06:00", on("kitchen light"), weekdays=WEEKDAYS),
        "Monday to Friday at 06:00 | Turn on Kitchen light (Kitchen)",
    ),
    (
        "every monday and friday at 9pm turn off the bedroom light",
        at("21:00", off("bedroom light")),
        "Every Monday and Friday at 21:00 | Turn off Bedroom light (Bedroom)",
    ),
    (
        "on Saturdays at 9am open the office blind",
        at("09:00", act("open", "office blind")),
        "Every Saturday at 09:00 | Open Office blind (Office)",
    ),
    (
        "close the bedroom blind every evening at 8",
        at("20:00", act("close", "bedroom blind")),
        "Every day at 20:00 | Close Bedroom blind (Bedroom)",
    ),
    (
        "turn on the hall light and turn off the porch lamp at 7am",
        at("07:00", HALL, off("porch lamp")),
        DAILY7 + ON_HALL + "; Turn off Porch lamp (Porch)",
    ),
    (
        "at 7am turn the hall light on and the porch lamp off",
        at("07:00", HALL, off("porch lamp")),
        DAILY7 + ON_HALL + "; Turn off Porch lamp (Porch)",
    ),
    (
        "at 11pm turn off the kitchen light and the hall light",
        at("23:00", KITCHEN, off("hall light")),
        "Every day at 23:00 | " + OFF_KITCHEN + "; Turn off Hall light (Hall)",
    ),
    (
        "at 11pm turn off the kitchen light, turn off the hall light and close the office blind",
        at("23:00", KITCHEN, off("hall light"), act("close", "office blind")),
        "Every day at 23:00 | "
        + OFF_KITCHEN
        + "; Turn off Hall light (Hall); Close Office blind (Office)",
    ),
    (
        "every morning at 7 open the bedroom blind, then start the robot",
        at("07:00", act("open", "bedroom blind"), act("start_cleaning", "robot")),
        DAILY7 + "Open Bedroom blind (Bedroom); Start Robot",
    ),
    (
        "dim the hall light to 30 percent at 9pm",
        at("21:00", act("set_brightness", "hall light", 30)),
        "Every day at 21:00 | Set Hall light (Hall) to 30 percent brightness",
    ),
    (
        "turn the living room heating down to 18 degrees at 10pm",
        at("22:00", act("set_temperature", "heating", 18, room="living room")),
        "Every day at 22:00 | Set Living heating (Living room) to 18 degrees",
    ),
    (
        "start the robot vacuum at 10am on Mondays",
        at("10:00", act("start_cleaning", "robot vacuum")),
        "Every Monday at 10:00 | Start Robot",
    ),
    (
        "switch the porch lamp on at sunset",
        sun("sunset", on("porch lamp")),
        "Every day at sunset | Turn on Porch lamp (Porch)",
    ),
    (
        "porch lamp off at sunrise",
        sun("sunrise", off("porch lamp")),
        "Every day at sunrise | Turn off Porch lamp (Porch)",
    ),
    (
        "turn on the porch lamp 30 minutes before sunset on weekends",
        sun("sunset", on("porch lamp"), offset=-30),
        "Every weekend, 30 minutes before sunset | Turn on Porch lamp (Porch)",
    ),
    (
        "when the sun goes down, turn on the porch lamp",
        sun("sunset", on("porch lamp")),
        "Every day at sunset | Turn on Porch lamp (Porch)",
    ),
    (
        "turn on the hall light when motion is seen in the hall",
        when("when motion is seen in the hall", "hall", "motion", HALL),
        "When Hall motion (Hall) sees motion | " + ON_HALL,
    ),
    (
        "When the back door opens, turn on the hall light.",
        when("When the back door opens", "back door", "opens", HALL),
        "When Back door is opened | " + ON_HALL,
    ),
    (
        "whenever the back door is closed, turn off the hall light",
        when("whenever the back door is closed", "back door", "closes", off("hall light")),
        "When Back door is closed | Turn off Hall light (Hall)",
    ),
    (
        "when the laundry window has been open for 20 minutes turn on the hall light",
        when(
            "when the laundry window has been open for 20 minutes",
            "laundry window",
            "opens",
            HALL,
            for_minutes=20,
        ),
        "When Laundry window (Laundry) has been open for 20 minutes | " + ON_HALL,
    ),
    (
        "when the coffee machine is turned on, turn on the kitchen light",
        when(
            "when the coffee machine is turned on",
            "coffee machine",
            "turns_on",
            on("kitchen light"),
        ),
        "When Coffee machine (Kitchen) is switched on | Turn on Kitchen light (Kitchen)",
    ),
    (
        "when I unlock the front door turn on the hall light",
        when("when I unlock the front door", "front door", "unlocks", HALL),
        "When Front door is unlocked | " + ON_HALL,
    ),
    (
        "turn on all the lights in the bedroom at 7am",
        at("07:00", on("all the lights", room="bedroom")),
        DAILY7 + "Turn on Bedroom light (Bedroom) and Bedside lamp (Bedroom)",
    ),
    # German
    ("Flurlicht jeden Tag um 7 Uhr an", at("07:00", FLUR), DAILY7 + ON_FLUR),
    ("flurlicht um 7 uhr an", at("07:00", FLUR), DAILY7 + ON_FLUR),
    ("Um 7 Uhr soll das Flurlicht angehen.", at("07:00", FLUR), DAILY7 + ON_FLUR),
    ("Mach jeden Morgen um 7 das Flurlicht an", at("07:00", FLUR), DAILY7 + ON_FLUR),
    (
        "Schalte jeden Abend um 7 das Flurlicht ein",
        at("19:00", FLUR),
        "Every day at 19:00 | " + ON_FLUR,
    ),
    (
        "Kannst du bitte jeden Tag um 23 Uhr das Küchenlicht ausschalten?",
        at("23:00", off("Küchenlicht")),
        "Every day at 23:00 | Turn off Küchenlicht (Kitchen)",
    ),
    (
        "Ich möchte, dass das Flurlicht um 6:30 Uhr angeht",
        at("06:30", FLUR),
        "Every day at 06:30 | " + ON_FLUR,
    ),
    ("Bitte mach um 22 Uhr das Licht im Flur aus", at("22:00", off("Licht", room="Flur")), None),
    (
        "Um 8 Uhr das Licht in der Küche anmachen",
        at("08:00", on("Küchenlicht")),
        "Every day at 08:00 | Turn on Küchenlicht (Kitchen)",
    ),
    (
        "werktags um 6:45 Uhr Flurlicht an",
        at("06:45", FLUR, weekdays=WEEKDAYS),
        "Monday to Friday at 06:45 | " + ON_FLUR,
    ),
    (
        "Am Wochenende um 9 Uhr die Stehlampe anschalten",
        at("09:00", on("Stehlampe"), weekdays=["sat", "sun"]),
        "Every weekend at 09:00 | Turn on Stehlampe (Living room)",
    ),
    (
        "Montags und donnerstags um 18 Uhr Stehlampe an",
        at("18:00", on("Stehlampe")),
        "Every Monday and Thursday at 18:00 | Turn on Stehlampe (Living room)",
    ),
    (
        "Jeden Freitag um 23 Uhr Küchenlicht und Flurlicht aus",
        at("23:00", off("Küchenlicht"), FLUR_OFF),
        "Every Friday at 23:00 | Turn off Küchenlicht (Kitchen); Turn off Flurlicht (Hall)",
    ),
    (
        "Um 7 Uhr Flurlicht an und Stehlampe aus",
        at("07:00", FLUR, off("Stehlampe")),
        DAILY7 + ON_FLUR + "; Turn off Stehlampe (Living room)",
    ),
    (
        "Jeden Tag um 7 Uhr Rollo im Schlafzimmer hoch und Flurlicht an",
        at("07:00", act("open", "Schlafzimmer Rollo"), FLUR),
        DAILY7 + "Open Schlafzimmer Rollo; " + ON_FLUR,
    ),
    (
        "abends um 8 das Schlafzimmer Rollo runterfahren",
        at("20:00", act("close", "Schlafzimmer Rollo")),
        "Every day at 20:00 | Close Schlafzimmer Rollo",
    ),
    (
        "Schlafzimmer Rollo um 20 Uhr zu",
        at("20:00", act("close", "Schlafzimmer Rollo")),
        "Every day at 20:00 | Close Schlafzimmer Rollo",
    ),
    (
        "Flurlicht an, wenn die Sonne untergeht",
        sun("sunset", FLUR),
        "Every day at sunset | " + ON_FLUR,
    ),
    (
        "Mach eine halbe Stunde vor Sonnenaufgang das Flurlicht aus",
        sun("sunrise", FLUR_OFF, offset=-30),
        "Every day, 30 minutes before sunrise | Turn off Flurlicht (Hall)",
    ),
    (
        "Bei Sonnenuntergang soll die Stehlampe angehen",
        sun("sunset", on("Stehlampe")),
        "Every day at sunset | Turn on Stehlampe (Living room)",
    ),
    (
        "Wenn die Back door aufgeht, Flurlicht an",
        when("Wenn die Back door aufgeht", "Back door", "opens", FLUR),
        "When Back door is opened | " + ON_FLUR,
    ),
    (
        "Wenn im Flur Bewegung ist, soll das Flurlicht angehen",
        when("Wenn im Flur Bewegung ist", "Flur", "motion", FLUR),
        "When Hall motion (Hall) sees motion | " + ON_FLUR,
    ),
    (
        "Sobald das Küchenlicht angeht, mach die Stehlampe an",
        when("Sobald das Küchenlicht angeht", "Küchenlicht", "turns_on", on("Stehlampe")),
        "When Küchenlicht (Kitchen) is switched on | Turn on Stehlampe (Living room)",
    ),
    (
        "Wohnzimmer Heizung um 6 Uhr auf 21 Grad stellen",
        at("06:00", act("set_temperature", "Heizung", 21, room="Wohnzimmer")),
        "Every day at 06:00 | Set Living heating (Living room) to 21 degrees",
    ),
]


@pytest.mark.parametrize(("message", "wish", "want"), GOOD, ids=[g[0] for g in GOOD])
def test_everyday_wishes_give_the_card(message, wish, want):
    got = card(answer(message, wish))
    if want is not None:
        assert got == want
    assert chat.may_be_wish(message) and chat.about_the_house(message)


# -- what the reviews found, and more: the card or the sentence ---------------------------------


def unread(said):
    return chat.NOT_UNDERSTOOD.format(said)


TWICE = chat._CANNOT["twice"]
WHICH_DAYS, ONLY_WEEKDAYS, A_CONDITION = chat.WHICH_DAYS, chat.ONLY_WEEKDAYS, chat.A_CONDITION
ANOTHER_TIME, FOR_HOW_LONG = chat.ANOTHER_TIME, chat.FOR_HOW_LONG
AT_WHAT_TIME, SOMETHING_ELSE = chat.AT_WHAT_TIME, chat.SOMETHING_ELSE
OFF_LIMITS, WHICH_NIGHT = chat.OFF_LIMITS, chat.WHICH_NIGHT
FAR_FROM_THE_SUN = chat.FAR_FROM_THE_SUN
K, H = KITCHEN, HALL


def mo(words, *a, **kw):
    return when(words, "", "motion", *a, start_room="hall", **kw)


SUNDAYLESS = ["mon", "tue", "wed", "thu", "fri", "sat"]
REVIEWED = [
    # days that the words take back
    (
        "turn on the hall light at 7 am every day but Sunday",
        at("07:00", H, weekdays=SUNDAYLESS),
        WHICH_DAYS,
    ),
    (
        "turn on the hall light at 7 am every day, never on Sundays",
        at("07:00", H, weekdays=SUNDAYLESS, also_wants="an_exception"),
        WHICH_DAYS,
    ),
    (
        "Flurlicht jeden Tag um 7 Uhr an, nur sonntags nicht",
        at("07:00", FLUR, weekdays=SUNDAYLESS),
        WHICH_DAYS,
    ),
    (
        "Flurlicht jeden Tag um 7 Uhr an, sonntags nicht",
        at("07:00", FLUR, weekdays=SUNDAYLESS),
        WHICH_DAYS,
    ),
    ("Flurlicht jeden Tag ohne Sonntag um 7 Uhr an", at("07:00", FLUR), unread("ohne Sonntag um")),
    ("turn on the hall light at 7 am every day, skip Sundays", at("07:00", H), unread("skip")),
    ("turn on the hall light at 7am, weekends off", at("07:00", H, weekdays=WEEKDAYS), WHICH_DAYS),
    # once, or not every week
    ("turn off the kitchen light at 11 tonight", at("23:00", K), ONLY_WEEKDAYS),
    ("turn off the kitchen light tonight at 11pm", at("23:00", K), ONLY_WEEKDAYS),
    (
        "mach heute Abend um 23 Uhr das Küchenlicht aus",
        at("23:00", off("Küchenlicht")),
        ONLY_WEEKDAYS,
    ),
    (
        "turn off the kitchen light this Friday at 11pm",
        at("23:00", K, weekdays=["fri"]),
        ONLY_WEEKDAYS,
    ),
    (
        "turn off the kitchen light next Friday at 11pm",
        at("23:00", K, weekdays=["fri"]),
        ONLY_WEEKDAYS,
    ),
    (
        "diesen Freitag um 23 Uhr Küchenlicht aus",
        at("23:00", off("Küchenlicht"), weekdays=["fri"]),
        ONLY_WEEKDAYS,
    ),
    (
        "on every second Monday at 7am hall light on",
        at("07:00", H, weekdays=["mon"]),
        ONLY_WEEKDAYS,
    ),
    (
        "jeden zweiten Montag um 7 Uhr Flurlicht an",
        at("07:00", FLUR, weekdays=["mon"]),
        ONLY_WEEKDAYS,
    ),
    ("every other day at 7am hall light on", at("07:00", H), ONLY_WEEKDAYS),
    (
        "on the first Monday of the month at 7am hall light on",
        at("07:00", H, weekdays=["mon"]),
        ONLY_WEEKDAYS,
    ),
    ("turn on the hall light every hour", at("19:00", H), ONLY_WEEKDAYS),
    # a condition, said by the part of the day or otherwise
    (
        "when there's motion in the hall at night turn on the hall light",
        mo("when there's motion in the hall at night", H, also_wants="a_condition"),
        A_CONDITION,
    ),
    (
        "When motion is seen in the hall during the night, turn on the hall light",
        mo("When motion is seen in the hall", H, also_wants="a_condition"),
        A_CONDITION,
    ),
    (
        "Wenn nachts Bewegung im Flur ist, Flurlicht an",
        mo("Wenn nachts Bewegung im Flur ist", FLUR, also_wants="a_condition"),
        A_CONDITION,
    ),
    (
        "turn on the hall light in the evening when the back door opens",
        when("when the back door opens", "back door", "opens", H, also_wants="a_condition"),
        A_CONDITION,
    ),
    (
        "Turn on the hall light when motion is detected in the hall in the evening",
        mo("when motion is detected in the hall in the evening", H),
        A_CONDITION,
    ),
    (
        "Wenn abends die Back door aufgeht, Flurlicht an",
        when("Wenn abends die Back door aufgeht", "Back door", "opens", FLUR),
        A_CONDITION,
    ),
    (
        "When it is dark and motion is seen in the hall turn on the hall light",
        mo("When it is dark and motion is seen in the hall", H),
        A_CONDITION,
    ),
    (
        "When motion is seen in the hall during the day turn on the hall light",
        mo("When motion is seen in the hall", H),
        A_CONDITION,
    ),
    (
        "When motion is seen in the hall and nobody is home turn on the hall light",
        mo("When motion is seen in the hall and nobody is home", H, also_wants="a_condition"),
        unread("nobody is home"),
    ),
    (
        "when the back door opens at night, turn on the hall light",
        when("when the back door opens", "back door", "opens", H, also_wants="a_condition"),
        A_CONDITION,
    ),
    (
        "when the back door opens only at night, turn on the hall light",
        when(
            "when the back door opens only at night",
            "back door",
            "opens",
            H,
            also_wants="a_condition",
        ),
        A_CONDITION,
    ),
    (
        "when the back door opens, if it's late, turn on the hall light",
        when("when the back door opens", "back door", "opens", H),
        A_CONDITION,
    ),
    ("turn off the light at 11pm if the tv is off", at("23:00", off("bedroom light")), A_CONDITION),
    ("turn off the kitchen light at 11pm when nobody is home", at("23:00", K), A_CONDITION),
    ("turn on the hall light at 7am when I'm on holiday", at("07:00", H), A_CONDITION),
    (
        "turn on the hall light at 7am as long as we are away",
        at("07:00", H, also_wants="a_condition"),
        unread("long"),
    ),
    (
        "turn on the hall light at 7am in case we are away",
        at("07:00", H, also_wants="a_condition"),
        unread("case we are away"),
    ),
    (
        "Flurlicht um 7 Uhr an, solange wir im Urlaub sind",
        at("07:00", FLUR, also_wants="a_condition"),
        A_CONDITION,
    ),
    (
        "sunset kitchen light on, but only on weekdays",
        sun("sunset", on("kitchen light"), weekdays=WEEKDAYS, also_wants="a_condition"),
        A_CONDITION,
    ),
    ("turn on the hall light when it is dark in the hall", sun("sunset", H), A_CONDITION),
    ("In winter turn on the hall light at 5pm", at("17:00", H), unread("winter")),
    (
        "turn on the hall light every day at 5pm from November to March",
        at("17:00", H, also_wants="a_condition"),
        unread("from November to March"),
    ),
    ("turn on the hall light every day at 5pm until Christmas", at("17:00", H), ANOTHER_TIME),
    (
        "turn on the hall light at 5pm on school days during term",
        at("17:00", H, weekdays=WEEKDAYS),
        unread("during term"),
    ),
    # a second time, or for a while
    (
        "turn on the hall light at sunset, off at bedtime",
        sun("sunset", H, also_wants="another_time"),
        unread("off at bedtime"),
    ),
    (
        "hall light on at sunset and off when I go to bed",
        sun("sunset", H, also_wants="another_time"),
        A_CONDITION,
    ),
    (
        "hall light on from sunset for 3 hours",
        sun("sunset", H, also_wants="for_how_long"),
        FOR_HOW_LONG,
    ),
    (
        "hall light on at 7pm, 2 hours later off",
        at("19:00", H, also_wants="another_time"),
        FOR_HOW_LONG,
    ),
    (
        "Flurlicht um 19 Uhr an und nach 2 Stunden aus",
        at("19:00", FLUR, also_wants="for_how_long"),
        FOR_HOW_LONG,
    ),
    ("Flurlicht um 19 Uhr an und nach 2 Stunden aus", at("19:00", FLUR, FLUR_OFF), FOR_HOW_LONG),
    (
        "hall light on at 7pm then off after an hour",
        at("19:00", H, off("hall light")),
        FOR_HOW_LONG,
    ),
    (
        "hall light on at 7pm then off after an hour",
        at("19:00", H, also_wants="another_time"),
        FOR_HOW_LONG,
    ),
    (
        "hall light on at sunset and off an hour later",
        sun("sunset", H, off("hall light"), offset=60),
        FOR_HOW_LONG,
    ),
    ("turn the hall light on and off at 7pm", at("19:00", H, off("hall light")), TWICE),
    ("turn the hall light on at 7am instead of 8am", at("07:00", H), ANOTHER_TIME),
    (
        "turn on the hall light at 7am but on weekends at 9am",
        at("07:00", H, weekdays=WEEKDAYS),
        ANOTHER_TIME,
    ),
    ("between 7pm and 8pm hall light on", at("19:00", H), ANOTHER_TIME),
    ("5 minutes before 7am turn on the hall light", at("06:55", H), AT_WHAT_TIME),
    ("turn on the hall light 10 minutes after 7am", at("07:10", H), AT_WHAT_TIME),
    # something the fields don't hold
    (
        "turn on the hall light at half brightness at 7pm",
        at("19:00", on("hall light", value=50)),
        unread("half brightness at"),
    ),
    ("Turn on the hall light dimly at 7pm every day", at("19:00", H), unread("dimly")),
    (
        "dim the hall light by 30% at 7pm",
        at("19:00", act("set_brightness", "hall light", 30)),
        unread("by 30%"),
    ),
    (
        "raise the living room heating by 5 degrees at 7pm",
        at("19:00", act("set_temperature", "heating", 5, room="living room")),
        unread("by 5 degrees"),
    ),
    (
        "Heizung im Wohnzimmer um 6 Uhr um 5 Grad höher",
        at("06:00", act("set_temperature", "Heizung", 5, room="Wohnzimmer")),
        unread("5 Grad höher"),
    ),
    (
        "open the office blind halfway at 7am",
        at("07:00", act("open", "office blind")),
        unread("halfway"),
    ),
    (
        "open the office blind to 50% at 7am",
        at("07:00", act("open", "office blind", 50)),
        unread("50%"),
    ),
    ("open the office blind 50 at 7am", at("07:00", act("open", "office blind", 50)), unread("50")),
    (
        "turn off the bedroom light at 9pm at 40 percent",
        at("21:00", off("bedroom light", value=40)),
        unread("40 percent"),
    ),
    (
        "turn on the kitchen light at 7am but only 30%",
        at("07:00", on("kitchen light")),
        unread("but only 30%"),
    ),
    ("turn off the dark blue light at 11pm", at("23:00", off("light")), ANOTHER_TIME),
    (
        "Tell me a story in which every night at 11pm the kitchen light goes off",
        at("23:00", K),
        SOMETHING_ELSE,
    ),
    ("Don't turn off the kitchen light at 11pm", at("23:00", K), unread("Don't")),
    ("Never turn on the hall light at 7am", at("07:00", H), unread("Never turn on")),
    ("stop turning on the hall light at 7am", at("07:00", H), unread("stop turning")),
    ("Schalte das Flurlicht um 7 Uhr nicht mehr an", at("07:00", FLUR), unread("nicht mehr")),
    # more, or other, than the model gave
    (
        "Every night at 11 turn off the kitchen light and the hall light",
        at("23:00", K),
        unread("hall"),
    ),
    ("Every night at 11 turn off the kitchen light and the lamp", at("23:00", K), unread("lamp")),
    (
        "Every night at 11 turn off the kitchen light, the hall light and the porch lamp",
        at("23:00", K),
        unread("hall"),
    ),
    (
        "Every night at 11 turn off the kitchen light, close the office blind",
        at("23:00", K),
        unread("close the office blind"),
    ),
    ("Every night at 11 turn off the kitchen light, hall light", at("23:00", K), unread("hall")),
    (
        "turn off the kitchen light and open the office blind at 11pm",
        at("23:00", K),
        unread("open the office blind"),
    ),
    (
        "um 23 Uhr Küchenlicht aus und Rollos zu",
        at("23:00", off("Küchenlicht")),
        unread("Rollos zu"),
    ),
    (
        "Every night at 11 turn off the kitchen light",
        at("23:00", on("kitchen light")),
        "Every day at 23:00 | Turn off Kitchen light (Kitchen)",
    ),
    (
        "Every night at 11pm close the office blind",
        at("23:00", act("open", "office blind")),
        "Every day at 23:00 | Close Office blind (Office)",
    ),
    (
        "um 7 Uhr abends Schlafzimmer Rollo runter",
        at("19:00", act("open", "Schlafzimmer Rollo")),
        "Every day at 19:00 | Close Schlafzimmer Rollo",
    ),
    (
        "turn off the kitchen light and turn on the hall light at 11pm",
        at("23:00", on("kitchen light"), off("hall light")),
        unread("off"),
    ),
    ("Every day at 7am turn on the hall light", at("07:00", on("porch lamp")), unread("hall")),
    (
        "Every day at 7am turn on the light in the hall",
        at("07:00", on("light", room="bedroom")),
        "Which one do you mean: Bedroom light (Bedroom) or Bedside lamp "
        "(Bedroom)? Say it again with its name. Nothing was saved.",
    ),
    # times
    ("jeden Abend um dreiviertel acht Flurlicht an", at("19:45", FLUR), AT_WHAT_TIME),
    ("jeden Morgen um viertel acht Flurlicht an", at("07:15", FLUR), AT_WHAT_TIME),
    ("at 2300 turn off the kitchen light every day", at("23:00", K), AT_WHAT_TIME),
    ("turn on hall light at 7ish every evening", at("19:00", H), AT_WHAT_TIME),
    ("Friday night at 1 turn off the kitchen light", at("01:00", K, weekdays=["fri"]), WHICH_NIGHT),
    # days read by code
    (
        "turn on the hall light at 7am on school days",
        at("07:00", H, weekdays=WEEKDAYS),
        "Monday to Friday at 07:00 | Turn on Hall light (Hall)",
    ),
    (
        "Hall light on at 6:45 am on weekdays",
        at("06:45", H, weekdays=WEEKDAYS),
        "Monday to Friday at 06:45 | Turn on Hall light (Hall)",
    ),
    (
        "Flurlicht werktags um 6:45 Uhr an",
        at("06:45", FLUR, weekdays=WEEKDAYS),
        "Monday to Friday at 06:45 | Turn on Flurlicht (Hall)",
    ),
    (
        "Flurlicht an Schultagen um 6:45 Uhr an",
        at("06:45", FLUR, weekdays=WEEKDAYS),
        "Monday to Friday at 06:45 | Turn on Flurlicht (Hall)",
    ),
    (
        "Flurlicht unter der Woche um 6:45 Uhr an",
        at("06:45", FLUR, weekdays=WEEKDAYS),
        "Monday to Friday at 06:45 | Turn on Flurlicht (Hall)",
    ),
    (
        "Flurlicht am Wochenende um 9 Uhr an",
        at("09:00", FLUR, weekdays=["sat", "sun"]),
        "Every weekend at 09:00 | Turn on Flurlicht (Hall)",
    ),
    (
        "turn on the hall light at 9am on weekends",
        at("09:00", H),
        "Every weekend at 09:00 | Turn on Hall light (Hall)",
    ),
    (
        "Mon-Fri at 7am hall light on",
        at("07:00", H, weekdays=WEEKDAYS),
        "Monday to Friday at 07:00 | Turn on Hall light (Hall)",
    ),
    (
        "Mo-Fr um 7 Uhr Flurlicht an",
        at("07:00", FLUR),
        "Monday to Friday at 07:00 | Turn on Flurlicht (Hall)",
    ),
    (
        "Montag bis Freitag um 7 Uhr Flurlicht an",
        at("07:00", FLUR, weekdays=WEEKDAYS),
        "Monday to Friday at 07:00 | Turn on Flurlicht (Hall)",
    ),
    (
        "every monday, wed and fri 7am hall light on",
        at("07:00", H, weekdays=["mon", "wed", "fri"]),
        "Every Monday, Wednesday and Friday at 07:00 | Turn on Hall light (Hall)",
    ),
    (
        "every Tue and Thu at 7am hall light on",
        at("07:00", H),
        "Every Tuesday and Thursday at 07:00 | Turn on Hall light (Hall)",
    ),
    (
        "jeden Di und Do um 7 Uhr Flurlicht an",
        at("07:00", FLUR, weekdays=["tue", "thu"]),
        "Every Tuesday and Thursday at 07:00 | Turn on Flurlicht (Hall)",
    ),
    (
        "every weeknight at 11 turn off the kitchen light",
        at("23:00", K, weekdays=WEEKDAYS),
        "Monday to Friday at 23:00 | Turn off Kitchen light (Kitchen)",
    ),
    (
        "turn off the kitchen light at 11pm on Friday, Saturday and Sunday",
        at("23:00", K, weekdays=["fri", "sat", "sun"]),
        "Every Friday, Saturday and Sunday at 23:00 | Turn off Kitchen light (Kitchen)",
    ),
    (
        "turn on the hall light at 7am on school days",
        at("07:00", H, weekdays=["mon"]),
        "Monday to Friday at 07:00 | Turn on Hall light (Hall)",
    ),
    ("turn on the hall light at 7am every day", at("07:00", H, weekdays=["mon"]), WHICH_DAYS),
    (
        "turn on the hall light at 7am every day",
        at("07:00", H, weekdays=WEEKDAYS + ["sat", "sun"]),
        "Every day at 07:00 | Turn on Hall light (Hall)",
    ),
    # clock readings that stay
    (
        "jeden Tag um halb acht Flurlicht an",
        at("07:30", FLUR),
        "Every day at 07:30 | Turn on Flurlicht (Hall)",
    ),
    (
        "jeden Abend um viertel vor acht Flurlicht an",
        at("19:45", FLUR),
        "Every day at 19:45 | Turn on Flurlicht (Hall)",
    ),
    (
        "every evening at half seven hall light on",
        at("19:30", H),
        "Every day at 19:30 | Turn on Hall light (Hall)",
    ),
    (
        "every night at 1 turn off the kitchen light",
        at("01:00", K),
        "Every day at 01:00 | Turn off Kitchen light (Kitchen)",
    ),
    (
        "jede Nacht um 12 Küchenlicht aus",
        at("00:00", off("Küchenlicht")),
        "Every day at 00:00 | Turn off Küchenlicht (Kitchen)",
    ),
    (
        "um 12 Uhr nachts Küchenlicht aus",
        at("00:00", off("Küchenlicht")),
        "Every day at 00:00 | Turn off Küchenlicht (Kitchen)",
    ),
    (
        "every day at 12 turn off the kitchen light",
        at("12:00", K),
        "Every day at 12:00 | Turn off Kitchen light (Kitchen)",
    ),
    (
        "every morning at 5 to 7 hall light on",
        at("06:55", H),
        "Every day at 06:55 | Turn on Hall light (Hall)",
    ),
    ("Flurlicht um 7 Uhr an", at("19:00", FLUR), "Every day at 07:00 | Turn on Flurlicht (Hall)"),
    (
        "Schalte das Flurlicht um 8 Uhr abends an",
        at("08:00", FLUR),
        "Every day at 20:00 | Turn on Flurlicht (Hall)",
    ),
    (
        "turn off kitchen light 11pm sharp",
        at("23:00", K),
        "Every day at 23:00 | Turn off Kitchen light (Kitchen)",
    ),
    (
        "turn on the hall light at 20:30 every day",
        at("20:30", on("hall light", value=20)),
        "Every day at 20:30 | Turn on Hall light (Hall)",
    ),
    (
        "turn the living room heating on at 7am to 21 degrees",
        at("07:00", act("turn_on", "heating", 21, room="living room")),
        "Every day at 07:00 | Set Living heating (Living room) to 21 degrees",
    ),
    (
        "turn the living room heating to 21 at 21:00",
        at("21:00", act("set_temperature", "heating", 21, room="living room")),
        "Every day at 21:00 | Set Living heating (Living room) to 21 degrees",
    ),
    # the sun
    (
        "hall light on 45 min before sunset",
        sun("sunset", H, offset=-15),
        "Every day, 45 minutes before sunset | Turn on Hall light (Hall)",
    ),
    (
        "hall light on an hour after sunset every monday",
        sun("sunset", H, offset=60),
        "Every Monday, 60 minutes after sunset | Turn on Hall light (Hall)",
    ),
    (
        "Flurlicht an, sobald es dunkel wird",
        sun("sunset", FLUR),
        "Every day at sunset | Turn on Flurlicht (Hall)",
    ),
    (
        "Flurlicht aus wenn es hell wird",
        sun("sunset", FLUR_OFF),
        "Every day at sunrise | Turn off Flurlicht (Hall)",
    ),
    (
        "hall light on when the sun goes down",
        sun("sunset", H),
        "Every day at sunset | Turn on Hall light (Hall)",
    ),
    (
        "hall light on when the sun sets",
        sun("sunset", H, starts="other"),
        "Every day at sunset | Turn on Hall light (Hall)",
    ),
    (
        "hall light off when the sun comes up",
        sun("sunrise", off("hall light")),
        "Every day at sunrise | Turn off Hall light (Hall)",
    ),
    (
        "Flurlicht an wenn die Sonne untergeht",
        sun("sunset", FLUR),
        "Every day at sunset | Turn on Flurlicht (Hall)",
    ),
    (
        "Flurlicht aus wenn die Sonne aufgeht",
        sun("sunrise", FLUR_OFF),
        "Every day at sunrise | Turn off Flurlicht (Hall)",
    ),
    (
        "hall light on 150 minutes before sunset on Fridays",
        sun("sunset", H, offset=-150),
        FAR_FROM_THE_SUN,
    ),
    (
        "hall light on 150 minutes before sunset",
        sun("sunset", H, offset=-150),
        "Every day, 150 minutes before sunset | Turn on Hall light (Hall)",
    ),
    # the device that starts it
    (
        "When I turn on the kitchen light, turn off the porch lamp",
        when("When I turn on the kitchen light", "kitchen light", "turns_on", off("porch lamp")),
        "When Kitchen light (Kitchen) is switched on | Turn off Porch lamp (Porch)",
    ),
    (
        "When the office blind closes turn on the desk plug",
        when("When the office blind closes", "office blind", "closes", on("desk plug")),
        "When Office blind (Office) is closed | Turn on Desk plug (Office)",
    ),
    (
        "When the laundry window has been open for 20 minutes turn on the kitchen light",
        when(
            "When the laundry window has been open for 20 minutes",
            "laundry window",
            "opens",
            on("kitchen light"),
            for_minutes=2,
        ),
        "When Laundry window (Laundry) has been open for 20 minutes | Turn on "
        "Kitchen light (Kitchen)",
    ),
    (
        "When the laundry window has been open for 2 hours turn on the kitchen light",
        when(
            "When the laundry window has been open for 2 hours",
            "laundry window",
            "opens",
            on("kitchen light"),
            for_minutes=2,
        ),
        "When Laundry window (Laundry) has been open for 120 minutes | Turn on "
        "Kitchen light (Kitchen)",
    ),
    (
        "When the laundry window has been open for half an hour turn on the kitchen light",
        when(
            "When the laundry window has been open for half an hour",
            "laundry window",
            "opens",
            on("kitchen light"),
            for_minutes=30,
        ),
        "When Laundry window (Laundry) has been open for 30 minutes | Turn on "
        "Kitchen light (Kitchen)",
    ),
    (
        "When the laundry window has been open for 45 seconds turn on the kitchen light",
        when(
            "When the laundry window has been open for 45 seconds",
            "laundry window",
            "opens",
            on("kitchen light"),
            for_minutes=45,
        ),
        FOR_HOW_LONG,
    ),
    (
        "when the back door opens turn on the hall light for 2 minutes",
        when("when the back door opens", "back door", "opens", H, for_minutes=2),
        FOR_HOW_LONG,
    ),
    (
        "When no motion is seen in the hall for 10 minutes turn off the hall light",
        mo("When no motion is seen in the hall for 10 minutes", off("hall light"), for_minutes=10),
        "When Hall motion (Hall) has seen no motion for 10 minutes | Turn off Hall light (Hall)",
    ),
    (
        "Wenn im Flur 10 Minuten keine Bewegung ist, Flurlicht aus",
        mo("Wenn im Flur 10 Minuten keine Bewegung ist", FLUR_OFF, for_minutes=10),
        "When Hall motion (Hall) has seen no motion for 10 minutes | Turn off Flurlicht (Hall)",
    ),
    (
        "When motion stops in the hall turn off the hall light",
        mo("When motion stops in the hall", off("hall light")),
        "When Hall motion (Hall) stops seeing motion | Turn off Hall light (Hall)",
    ),
    (
        "When there has been no motion in the hall for 10 minutes, turn off the hall light",
        when(
            "When there has been no motion in the hall for 10 minutes",
            "",
            "none",
            off("hall light"),
            for_minutes=10,
            start_room="hall",
        ),
        "When Hall motion (Hall) has seen no motion for 10 minutes | Turn off Hall light (Hall)",
    ),
    (
        "Wenn im Flur nicht mehr Bewegung ist, Flurlicht aus",
        mo("Wenn im Flur nicht mehr Bewegung ist", FLUR_OFF),
        "When Hall motion (Hall) stops seeing motion | Turn off Flurlicht (Hall)",
    ),
    (
        "When the back door is not closed for 5 minutes turn on the hall light",
        when(
            "When the back door is not closed for 5 minutes",
            "back door",
            "closes",
            H,
            for_minutes=5,
        ),
        unread("not closed for"),
    ),
    (
        "When motion is not seen in the hall turn off the hall light",
        mo("When motion is not seen in the hall", off("hall light")),
        unread("not seen in"),
    ),
    (
        "When the back door closes, turn off the hall light",
        when("When the back door closes", "back door", "opens", off("hall light")),
        # The words about the start say what happens, whatever the model read.
        "When Back door is closed | Turn off Hall light (Hall)",
    ),
    (
        "Turn off the motion light when the back door closes",
        when("when the back door closes", "back door", "closes", off("hall light")),
        unread("motion"),
    ),
    (
        "Wenn das Küchenlicht ausgeht, Flurlicht aus",
        when("Wenn das Küchenlicht ausgeht", "Küchenlicht", "turns_off", FLUR_OFF),
        "When Küchenlicht (Kitchen) is switched off | Turn off Flurlicht (Hall)",
    ),
    (
        "Wenn das Küchenlicht ausgeht, Flurlicht aus",
        when("Wenn das Küchenlicht ausgeht", "Küchenlicht", "turns_on", FLUR_OFF),
        "When Küchenlicht (Kitchen) is switched off | Turn off Flurlicht (Hall)",
    ),
    (
        "When the front door is unlocked turn on the hall light",
        when("When the front door is unlocked", "front door", "locks", H),
        "When Front door is unlocked | " + ON_HALL,
    ),
    (
        "When the coffee machine is switched on turn on the kitchen light, and the hall light",
        when(
            "When the coffee machine is switched on",
            "coffee machine",
            "turns_on",
            on("kitchen light"),
        ),
        unread("hall"),
    ),
    (
        "whenever the big door opens turn on the porch lamp",
        when("whenever the big door opens", "big door", "opens", on("porch lamp")),
        "When Big door is opened | Turn on Porch lamp (Porch)",
    ),
    # off limits
    ("open the big door at 7am", at("07:00", act("open", "big door")), OFF_LIMITS),
    ("turn off the freezer at 7pm", at("19:00", off("freezer")), OFF_LIMITS),
]


@pytest.mark.parametrize(
    ("message", "wish", "want"), REVIEWED, ids=[f"{n}-{r[0]}" for n, r in enumerate(REVIEWED)]
)
def test_reviewed_wishes(message, wish, want):
    got = answer(message, wish)
    assert (card(got) if got.card else got.text) == want


# -- words that looked like filler and were not -------------------------------------------------

HALL_AT_7 = "Every day at 07:00 | Turn on Hall light (Hall)"


@pytest.mark.parametrize(
    "message, wish, want",
    [
        ("turn on the hall light at 7am once", at("07:00", H), unread("once")),
        ("turn on the hall light once at 7am", at("07:00", H), unread("once")),
        (
            "turn on the hall light once the sun sets",
            sun("sunset", H),
            "Every day at sunset | Turn on Hall light (Hall)",
        ),
        ("turn off the kitchen light at 11pm from Monday", at("23:00", K), unread("from Monday")),
        ("Flurlicht von Montag um 7 Uhr an", at("07:00", H), unread("von Montag")),
        (
            "turn on the hall light from Monday to Friday at 7am",
            at("07:00", H),
            "Monday to Friday at 07:00 | Turn on Hall light (Hall)",
        ),
        (
            "turn off the back door light when the back door closes",
            when("when the back door closes", "back door", "closes", off("hall light")),
            unread("back door"),
        ),
    ],
)
def test_words_that_change_the_wish_are_not_filler(message, wish, want):
    got = answer(message, wish)
    assert (card(got) if got.card else got.text) == want


@pytest.mark.parametrize(
    "message",
    [
        "turn on the hall light at 7am for me",
        "turn on the hall light at 7am, thanks",
        "turn on the hall light at 7am, thank you",
        "I need the hall light on at 7am",
        "could you set up an automation to turn on the hall light at 7am",
        "create a rule that turns on the hall light at 7am",
        "Flurlicht um 7 Uhr an, danke",
        "Kannst du mir bitte das Flurlicht um 7 Uhr einschalten",
    ],
)
def test_politeness_and_asking_for_it_are_understood(message):
    assert card(answer(message, at("07:00", H))) == HALL_AT_7


# -- the second review: every word in its place --------------------------------------------------

P, ST, STO = on("porch lamp"), on("Stehlampe"), off("Stehlampe")
BL, BC = act("open", "office blind"), act("close", "office blind")
HO, BD = off("hall light"), "when the back door opens"
BEDROOM, DOWNSTAIRS = off("bedroom light"), off("hall light", room="downstairs")


def opens(words, *actions, **fields):
    return when(words, "back door", "opens", *actions, **fields)


def condition(wish):
    """The same wish as a model that noticed the condition would fill it in."""
    return (wish[0], {**wish[1], "also_wants": "a_condition"})


#: A schedule word that may belong to one of the actions only.
PLACED_WRONG = [
    ("turn on the hall light at 6 and the porch lamp in the evening", at("18:00", H, P)),
    ("Um 7 Uhr Flurlicht an und abends Stehlampe aus", at("19:00", FLUR, STO)),
    ("um 7 das Flurlicht aus, abends die Stehlampe an", at("19:00", FLUR_OFF, ST)),
    (
        "The kitchen light on at 8 and the porch lamp off in the morning",
        at("08:00", on("kitchen light"), off("porch lamp")),
    ),
    ("Flurlicht bei Sonnenuntergang an und nachts die Stehlampe aus", sun("sunset", FLUR, STO)),
    ("Um 22 Uhr Flurlicht an und nachts Stehlampe aus", at("22:00", FLUR, STO)),
    ("turn on the porch lamp at sunset and at night close the office blind", sun("sunset", P, BC)),
    (
        "on Mondays turn on the hall light and on Fridays the porch lamp at 7am",
        at("07:00", H, P, weekdays=["mon", "fri"]),
    ),
    ("Turn on the hall light every day at 7am and on Sundays the porch lamp", at("07:00", H, P)),
    (
        "On weekdays open the office blind and at weekends turn on the hall light at 9am",
        at("09:00", BL, H),
    ),
    ("At sunset turn on the porch lamp, on Fridays turn on the hall light", sun("sunset", P, H)),
    (
        f"{BD} turn on the hall light and on Sundays the porch lamp",
        opens(BD, H, P),
    ),
    ("every night turn off the kitchen light and the hall light at 11", at("23:00", K, HO)),
    ("Turn the kitchen light off at 11pm, and the hall", at("23:00", K, HO)),
]


@pytest.mark.parametrize(("message", "wish"), PLACED_WRONG, ids=[r[0] for r in PLACED_WRONG])
def test_a_schedule_word_between_two_actions(message, wish):
    assert answer(message, wish).text == ANOTHER_TIME


@pytest.mark.parametrize(
    ("message", "wish", "want"),
    [
        (
            "Every Friday, and every Saturday at 9am turn on the hall light",
            at("09:00", H),
            "Every Friday and Saturday at 09:00 | " + ON_HALL,
        ),
        (
            "on Fridays turn on the hall light at 9am on Saturdays",
            at("09:00", H),
            WHICH_DAYS,
        ),
        ("turn on the hall light every day at 9am on Saturdays", at("09:00", H), WHICH_DAYS),
        (
            "Every Friday evening at 9 turn on the hall light",
            at("21:00", H),
            "Every Friday at 21:00 | " + ON_HALL,
        ),
        ("turn on the hall light at 7am and in the evening", at("07:00", H), unread("evening")),
        (
            "Every evening, turn on the hall light at 7",
            at("19:00", H),
            "Every day at 19:00 | " + ON_HALL,
        ),
        (
            "Every weekday at 6:30 open the office blind and turn the hall light on",
            at("06:30", BL, H, weekdays=WEEKDAYS),
            "Monday to Friday at 06:30 | Open Office blind (Office); " + ON_HALL,
        ),
        (
            "Every weekday open the office blind and turn on the hall light at 6:30",
            at("06:30", BL, H, weekdays=WEEKDAYS),
            "Monday to Friday at 06:30 | Open Office blind (Office); " + ON_HALL,
        ),
        (
            "turn off the kitchen light and the hall light at 11 every night",
            at("23:00", K, HO),
            f"Every day at 23:00 | {OFF_KITCHEN}; Turn off Hall light (Hall)",
        ),
        (
            "jeden Abend das Flurlicht um 10 Uhr aus",
            at("10:00", FLUR_OFF),
            "Every day at 22:00 | Turn off Flurlicht (Hall)",
        ),
        ("Montag/Freitag um 7 Uhr Flurlicht an", at("07:00", FLUR), None),
    ],
)
def test_schedule_words_in_their_place(message, wish, want):
    got = answer(message, wish)
    assert want is None and got.card or (card(got) if got.card else got.text) == want


@pytest.mark.parametrize(
    ("message", "wish"),
    [
        ("Turn on the hall light at 7am when I get to the hall", at("07:00", H)),
        ("Turn on the hall light at 7am when I am in the hall", at("07:00", H)),
        ("Turn on the hall light at 7am as soon as I want", at("07:00", H)),
        ("Turn on the hall light at 7am when it's Monday", at("07:00", H, weekdays=["mon"])),
        ("At sunset when the hall light is on turn on the porch lamp", sun("sunset", P)),
        ("at 11pm when the bedroom light is off turn off the hall light", at("23:00", HO)),
        ("Turn the hall light off at 11pm when the bedroom light is off", at("23:00", HO)),
        ("Mach um 23 Uhr das Küchenlicht aus wenn die Stehlampe aus ist", at("23:00", STO)),
        ("Flurlicht um 23 Uhr aus sobald ich da bin", at("23:00", FLUR_OFF)),
    ],
)
def test_a_when_that_does_not_lead_to_the_time(message, wish):
    assert answer(message, wish).text == A_CONDITION


@pytest.mark.parametrize(
    ("message", "wish"),
    [
        ("when it is 7am turn on the hall light", at("07:00", H)),
        ("wenn es 7 Uhr ist Flurlicht an", at("07:00", FLUR)),
        ("once it gets dark turn on the porch lamp", sun("sunset", P)),
        ("Flurlicht an, wenn es draußen dunkel wird", sun("sunset", FLUR)),
        ("turn on the porch lamp when it gets dark outside", sun("sunset", P)),
        ("when the sun has set turn on the porch lamp", sun("sunset", P)),
    ],
)
def test_a_when_that_leads_to_the_time(message, wish):
    assert answer(message, wish).card is not None


@pytest.fixture
def more_lights(monkeypatch):
    connection.clear_cache()
    extra = [
        state("light.night", "off", "Night light"),
        state("light.xmas", "off", "Christmas lights"),
    ]
    house(monkeypatch, rooms=ROOMS, states=HOUSE + extra)


N = on("night light")


@pytest.mark.parametrize(
    ("message", "wish", "want"),
    [
        (
            "When motion is seen in the hall at night, turn on the night light",
            mo("When motion is seen in the hall", N),
            A_CONDITION,
        ),
        (f"{BD} at night, turn on the night light", opens(BD, N), A_CONDITION),
        (
            "turn on the Christmas lights at 5pm at Christmas",
            at("17:00", on("Christmas lights")),
            unread("Christmas"),
        ),
        ("turn off the night light at 7", at("07:00", off("night light")), None),
        ("turn the light on the porch on at 7am", at("07:00", on("light", room="porch")), None),
        (
            f"{BD} turn on the light on the porch",
            opens(BD, on("light", room="porch")),
            None,
        ),
        (
            "turn off the hall light in the hall in the hall at 7am",
            at("07:00", HO),
            unread("hall"),
        ),
    ],
)
def test_a_word_of_a_name_names_the_device_once(more_lights, message, wish, want):
    got = answer(message, wish)
    assert got.card is not None if want is None else got.text == want


@pytest.mark.parametrize("sign", ["-", "+", "−", "±", "<", ">", "≤", "≥", "~", "minus ", "über "])
def test_a_sign_before_a_value(sign):
    wish = at("19:00", act("set_temperature", "living heating", value=18))
    got = answer(f"set the living heating to {sign}18 degrees at 7pm", wish)
    assert got.card is None


BOTH_OPEN = "When the back door and window open"
TWO_OPEN = "When the back door and the window open"
STILL = "When there is no motion in the hall for 10 minutes and then motion"
TWO_LIGHTS = "When the hall light and lamp turn on"


@pytest.mark.parametrize(
    ("message", "wish"),
    [
        (f"{BOTH_OPEN}, turn on the hall light", opens(BOTH_OPEN, H)),
        (f"{TWO_OPEN} turn on the hall light", opens(TWO_OPEN, H)),
        (f"{TWO_LIGHTS}, turn on the porch lamp", when(TWO_LIGHTS, "hall light", "turns_on", P)),
        (f"{STILL}, turn on the hall light", mo(STILL, H, for_minutes=10)),
        ("Turn off the bedroom light and the bedroom lamp at 11pm", at("23:00", BEDROOM)),
        ("turn off the hall light downstairs at 11pm", at("23:00", DOWNSTAIRS)),
        ("Lass das Flurlicht um 23 Uhr an", at("23:00", FLUR)),
        ("Lasse das Flurlicht um 23 Uhr aus", at("23:00", FLUR_OFF)),
        ("leave the hall light on at 11pm", at("23:00", H)),
        ("keep the hall light off at 11pm", at("23:00", HO)),
        ("turn off all lights in the hall at 11pm", at("23:00", off("all lights"))),
    ],
)
def test_the_smaller_refusals(message, wish):
    got = answer(message, wish)
    assert got.card is None and got.text.endswith(("separate messages.", "Nothing was saved."))


@pytest.mark.parametrize(
    ("message", "wish"),
    [
        ("Turn off the kitchen light on Friday at midnight", at("00:00", K, weekdays=["fri"])),
        ("Freitags um 1 Uhr nachts Küchenlicht aus", at("01:00", off("Küchenlicht"))),
        ("Friday evening at 12 turn off the kitchen light", at("00:00", K, weekdays=["fri"])),
        ("Flurlicht freitags um 24 Uhr aus", at("00:00", FLUR_OFF)),
    ],
)
def test_a_day_and_the_night(message, wish):
    assert answer(message, wish).text == WHICH_NIGHT


EVERYDAY = [
    ("If the back door opens turn on the hall light", opens("If the back door opens", H)),
    ("Falls die Back door aufgeht, Flurlicht an", opens("Falls die Back door aufgeht", FLUR)),
    ("Turn on the hall light at 7am only on weekdays", at("07:00", H, weekdays=WEEKDAYS)),
    ("Flurlicht nur werktags um 7 Uhr an", at("07:00", FLUR, weekdays=WEEKDAYS)),
    ("Flurlicht nur am Wochenende um 7 Uhr an", at("07:00", FLUR, weekdays=["sat", "sun"])),
    ("Schalte auch das Flurlicht um 7 Uhr an", at("07:00", FLUR)),
    ("Turn on the hall light at 7am too", at("07:00", H)),
    ("Turn on the hall light at 7am as well", at("07:00", H)),
    ("From now on turn off the kitchen light at 11pm", at("23:00", K)),
    ("Ab jetzt um 23 Uhr das Küchenlicht aus", at("23:00", off("Küchenlicht"))),
    ("Ab sofort um 23 Uhr das Küchenlicht aus", at("23:00", off("Küchenlicht"))),
    ("The hall light should go off at midnight", at("00:00", HO)),
    ("The hall light should go on at 7am", at("07:00", H)),
    ("Turn on the hall light on workdays at 7am", at("07:00", H, weekdays=WEEKDAYS)),
    ("Am Mo/Mi/Fr um 7 Uhr Flurlicht an", at("07:00", FLUR, weekdays=["mon", "wed", "fri"])),
    ("Start the coffee machine at 6:30 every morning", at("06:30", on("coffee machine"))),
    ("Starte die Coffee machine um 6:30 Uhr", at("06:30", on("coffee machine"))),
    ("Guten Abend, schalte um 7 Uhr das Flurlicht an", at("07:00", FLUR)),
    ("Good evening, turn on the hall light every day at 7", at("07:00", H)),
    ("Flurlicht um 24 Uhr aus", at("00:00", FLUR_OFF)),
    ("Turn off all lights at 11pm", at("23:00", off("all lights"))),
    ("Mach um 22 Uhr alle Lichter aus", at("22:00", off("alle Lichter"))),
]


@pytest.mark.parametrize(("message", "wish"), EVERYDAY, ids=[r[0] for r in EVERYDAY])
def test_more_everyday_words(message, wish):
    assert chat.may_be_wish(message) and chat.about_the_house(message)
    got = answer(message, wish)
    assert got.card is not None, got.text
    if "Guten Abend" in message:
        assert got.card.lines.when == "Every day at 07:00"


@pytest.mark.parametrize(
    ("message", "claims"),
    [
        ("never turn on the porch lamp at 7am", True),
        ("stop turning on the hall light every evening", True),
        ("delete the automation that turns the porch lamp on at sunset", True),
        ("turn on the hall light at 7am " + "please " * 60, True),
        ("turn on the hall light at 7am", False),  # the model is asked
        ("turn on the hall light", False),
        ("remind me to turn off the hall light every night", False),
        ("is the porch lamp on every night?", False),
    ],
)
def test_a_message_the_chat_model_could_claim(message, claims):
    assert chat.may_claim(message) is claims


# -- ordinary ways of asking -------------------------------------------------------------------

AT7 = "Every day at 07:00 | "
AT22 = "Every day at 22:00 | "
ON_PORCH = "Turn on Porch lamp (Porch)"
OFF_PORCH = "Turn off Porch lamp (Porch)"
ON_COFFEE = "Turn on Coffee machine (Kitchen)"
ON_STEH = "Turn on Stehlampe (Living room)"
FAN_ON = "Turn on Bedroom fan (Bedroom)"
COFFEE, PL, PLO = on("coffee machine"), on("porch lamp"), off("porch lamp")
FAN, FAN_OFF = on("bedroom fan"), off("bedroom fan")
ROBOT = act("start_cleaning", "robot")
BLIND_UP, BLIND_DOWN = act("open", "office blind"), act("close", "office blind")
RADIO = act("pause", "television")
HEAT = act("set_temperature", "living heating", value=18)
BDO, HM = "When Back door is opened | ", "When Hall motion (Hall) sees motion | "


def seven(*actions, **fields):
    return at("07:00", *actions, **fields)


def ten(*actions, **fields):
    return at("22:00", *actions, **fields)


def moves(words, *actions, **fields):
    return when(words, "", "none", *actions, start_room="hall", **fields)


WAYS = [
    # politeness and wishes
    ("hall light on at 7am pls", seven(H), AT7 + ON_HALL),
    ("yo, hall light on at 7am", seven(H), AT7 + ON_HALL),
    ("hiya, can the hall light come on at 7am?", seven(H), AT7 + ON_HALL),
    ("Could the porch lamp go off at 10pm?", ten(PLO), AT22 + OFF_PORCH),
    ("I'd love the hall light on at 7am", seven(H), AT7 + ON_HALL),
    ("Would be nice if the hall light came on at 7am", seven(H), AT7 + ON_HALL),
    ("would you be so kind as to turn on the hall light at 7am", seven(H), AT7 + ON_HALL),
    ("kindly turn on the hall light at 7am", seven(H), AT7 + ON_HALL),
    ("have the porch lamp switch itself off at 10pm", ten(PLO), AT22 + OFF_PORCH),
    ("Moin! Um 7 Uhr Flurlicht an, plz", seven(FLUR), AT7 + ON_FLUR),
    ("Huhu, um 7 Uhr das Flurlicht anmachen", seven(FLUR), AT7 + ON_FLUR),
    ("Wäre schön, wenn um 7 Uhr das Flurlicht angeht", seven(FLUR), AT7 + ON_FLUR),
    ("Könntest du dafür sorgen, dass um 7 Uhr das Flurlicht an ist?", seven(FLUR), AT7 + ON_FLUR),
    ("Ich hätte gern um 7 Uhr die Stehlampe an", seven(ST), AT7 + ON_STEH),
    ("Könnte die Stehlampe um 7 Uhr angehen?", seven(ST), AT7 + ON_STEH),
    # verbs
    ("fire up the coffee machine at 7am", seven(COFFEE), AT7 + ON_COFFEE),
    ("power up the coffee machine at 7am", seven(COFFEE), AT7 + ON_COFFEE),
    ("run the bedroom fan at 7am", seven(FAN), AT7 + FAN_ON),
    ("stop the bedroom fan at 10pm", ten(FAN_OFF), AT22 + "Turn off Bedroom fan (Bedroom)"),
    ("kick off the robot at 7am", seven(ROBOT), AT7 + "Start Robot"),
    ("could the robot get going at 7am", seven(ROBOT), AT7 + "Start Robot"),
    ("shut off the porch lamp at 10pm", ten(PLO), AT22 + OFF_PORCH),
    ("lights out at 10pm: porch lamp off", ten(PLO), AT22 + OFF_PORCH),
    ("pull the office blind down at 10pm", ten(BLIND_DOWN), AT22 + "Close Office blind (Office)"),
    ("put the television on pause at 10pm", ten(RADIO), AT22 + "Pause Television (Living room)"),
    (
        "warm the living room to 18 degrees at 7am",
        seven(act("set_temperature", "heating", 18, room="living room")),
        AT7 + "Set Living heating (Living room) to 18 degrees",
    ),
    ("Um 7 Uhr die Coffee machine anschmeißen", seven(COFFEE), AT7 + ON_COFFEE),
    ("Um 7 Uhr die Stehlampe anknipsen", seven(ST), AT7 + ON_STEH),
    ("Um 7 Uhr knips die Stehlampe an", seven(ST), AT7 + ON_STEH),
    ("Um 22 Uhr die Stehlampe abschalten", ten(STO), AT22 + "Turn off Stehlampe (Living room)"),
    ("Um 7 Uhr den Robot losschicken", seven(ROBOT), AT7 + "Start Robot"),
    ("Um 7 Uhr soll der Robot loslegen", seven(ROBOT), AT7 + "Start Robot"),
    (
        "Um 22 Uhr das Office blind runterlassen",
        ten(BLIND_DOWN),
        AT22 + "Close Office blind (Office)",
    ),
    ("Um 7 Uhr das Office blind hochziehen", seven(BLIND_UP), AT7 + "Open Office blind (Office)"),
    ("Halte um 22 Uhr das Television an", ten(RADIO), AT22 + "Pause Television (Living room)"),
    # what starts it
    ("When the hall sensor picks up movement, hall light on", moves("", H), HM + ON_HALL),
    ("When something moves in the hall, turn on the hall light", moves("", H), HM + ON_HALL),
    ("Wenn sich im Flur etwas bewegt, Flurlicht an", moves("", FLUR), HM + ON_FLUR),
    ("Sobald der Melder im Flur jemanden sieht, Flurlicht an", moves("", FLUR), HM + ON_FLUR),
    (
        "if nothing moves in the hall for 5 minutes turn off the hall light",
        moves("if nothing moves in the hall for 5 minutes", off("hall light"), for_minutes=5),
        "When Hall motion (Hall) has seen no motion for 5 minutes | Turn off Hall light (Hall)",
    ),
    (
        "if the back door stays open for 5 minutes, turn on the hall light",
        opens("the back door stays open", H, for_minutes=5),
        "When Back door has been open for 5 minutes | " + ON_HALL,
    ),
    (
        "after the back door has been closed for 3 minutes turn off the hall light",
        when(
            "after the back door has been closed for 3 minutes",
            "back door",
            "none",
            off("hall light"),
            for_minutes=3,
        ),
        "When Back door has been closed for 3 minutes | Turn off Hall light (Hall)",
    ),
    (
        "when the back door has been open for more than 5 minutes, hall light on",
        opens("", H, for_minutes=5),
        "When Back door has been open for 5 minutes | " + ON_HALL,
    ),
    (
        "Wenn die Back door länger als 5 Minuten offen ist, Flurlicht an",
        opens("", FLUR, for_minutes=5),
        "When Back door has been open for 5 minutes | " + ON_FLUR,
    ),
    (
        "Wenn die Back door seit 2 Minuten offen ist, Flurlicht an",
        opens("", FLUR, for_minutes=2),
        "When Back door has been open for 2 minutes | " + ON_FLUR,
    ),
    (
        "When the back door is closed again, turn on the hall light",
        opens("When the back door is closed again", H),
        "When Back door is closed | " + ON_HALL,
    ),
    (
        "Sobald die Back door wieder geschlossen ist, Flurlicht an",
        opens("", FLUR),
        "When Back door is closed | " + ON_FLUR,
    ),
    (
        "turn on the hall light as soon as the back door opens",
        opens("the back door opens", H),
        BDO + ON_HALL,
    ),
    (
        "Flurlicht an, sobald die Back door aufgeht",
        when("", "Back door", "locks", FLUR),
        BDO + ON_FLUR,
    ),
    (
        "when the office blind goes up, turn off the porch lamp",
        when("when the office blind goes up", "office blind", "none", PLO),
        "When Office blind (Office) is opened | " + OFF_PORCH,
    ),
    (
        "Wenn die Office blind unten sind, Stehlampe an",
        when("", "Office blind", "none", ST),
        "When Office blind (Office) is closed | " + ON_STEH,
    ),
    (
        "When the big door opens, turn on the porch lamp",
        when("When the big door opens", "big door", "opens", PL),
        "When Big door is opened | " + ON_PORCH,
    ),
    # repairs of the model's slips
    (
        "Um 7 Uhr soll die Stehlampe angehen",
        seven(act("turn_on", "9999999999", words="Stehlampe angehen")),
        AT7 + ON_STEH,
    ),
    (
        "porch lamp and hall light on at 7am",
        seven(on("porch lamp and hall light")),
        AT7 + ON_PORCH + "; " + ON_HALL,
    ),
    (
        "um 7 Uhr die Stehlampe und das Flurlicht an",
        seven(on("Stehlampe und das Flurlicht")),
        AT7 + ON_STEH + "; " + ON_FLUR,
    ),
    # days and times
    (
        "hall light on at 7am on Friday, Saturday and Sunday",
        seven(H),
        "Every Friday, Saturday and Sunday at 07:00 | " + ON_HALL,
    ),
    (
        "Fr, Sa und So um 7 Uhr Flurlicht an",
        seven(FLUR),
        "Every Friday, Saturday and Sunday at 07:00 | " + ON_FLUR,
    ),
    (
        "an jedem Werktag um 7 Uhr Flurlicht an",
        seven(FLUR),
        "Monday to Friday at 07:00 | " + ON_FLUR,
    ),
    (
        "sunrise plus 45 minutes: porch lamp off",
        sun("sunrise", PLO, offset=45),
        "Every day, 45 minutes after sunrise | " + OFF_PORCH,
    ),
    (
        "porch lamp off at quarter to midnight",
        at("23:45", PLO),
        "Every day at 23:45 | " + OFF_PORCH,
    ),
    ("hall light on from 7:00 every day", seven(H), AT7 + ON_HALL),
]


@pytest.mark.parametrize(("message", "wish", "want"), WAYS, ids=[w[0] for w in WAYS])
def test_ordinary_ways_of_asking(message, wish, want):
    assert chat.may_be_wish(message) and chat.about_the_house(message)
    got = answer(message, wish)
    assert card(got) == want


NO_CARD = [
    # a new word with a limit beside it, or in the wrong place
    ("turn on the hall light at 7am if I'd love it", seven(H)),
    ("hall light on at 7am, immediately after I leave", seven(H)),
    ("hall light on at 7am only when it would be nice", seven(H)),
    ("turn on the hall light at 7am on warm days", seven(H)),
    ("turn off the porch lamp at 10pm if kindly asked", ten(PLO)),
    ("hall light on at 7am, not too kindly", seven(H)),
    ("Flurlicht um 7 Uhr an, wenn ich frei hätte", seven(FLUR)),
    ("fire up the coffee machine at 7am unless I'm away", seven(COFFEE)),
    ("fire the coffee machine at 7am", seven(COFFEE)),
    ("run the office blind at 7am", seven(BLIND_UP)),
    ("stop the office blind at 10pm", ten(BLIND_DOWN)),
    ("pull the office blind at 10pm", ten(BLIND_DOWN)),
    ("shut the porch lamp at 10pm", ten(PLO)),
    ("Halte um 22 Uhr das Flurlicht an", ten(FLUR)),
    ("Um 7 Uhr knips die Stehlampe", seven(ST)),
    (
        "When the hall sensor picks up a parcel, hall light on",
        moves("", H),
    ),
    ("When nobody moves in the hall, hall light off", moves("", off("hall light"))),
    (
        "if the back door stays open turn on the hall light",
        opens("the back door stays open", H),
    ),
    (
        "when the back door has been open for less than 5 minutes, hall light on",
        opens("", H, for_minutes=5),
    ),
    (
        "when the back door opens again and again, hall light on",
        opens("when the back door opens", H),
    ),
    (
        "when the back door is closed, turn on the hall light again at 7",
        opens("when the back door is closed", H),
    ),
    ("porch lamp on at 10pm and hall light off again", ten(PL, off("hall light"))),
    (
        "after the back door was closed turn off the hall light",
        when("", "back door", "closes", off("hall light")),
    ),
    ("turn off the hall light 5 minutes after the back door closes", opens("", off("hall light"))),
    ("porch lamp and hall on at 7am", seven(on("porch lamp and hall"))),
    ("porch lamp or hall light on at 7am", seven(on("porch lamp or hall light"))),
    ("Stehlampe um 7 Uhr an", seven(act("turn_on", "9999", words="Flurlicht an"))),
    ("porch lamp off at quarter to midnight on Fridays", at("23:45", H)),
    ("hall light on from Monday at 7", seven(H)),
    (
        "When the television starts playing, hall light on",
        when("", "television", "turns_on", H),
    ),
    ("turn on the porch lamp when the big door opens, and open the big door", seven(PL)),
]


@pytest.mark.parametrize(("message", "wish"), NO_CARD, ids=[r[0] for r in NO_CARD])
def test_the_same_words_with_a_limit_or_out_of_place(message, wish):
    got = chat.prepare_card(reply(*wish[0], **wish[1]), message)
    assert got is None or got.card is None, got.card.lines


def test_a_light_named_after_its_room_or_the_whole_room(monkeypatch):
    connection.clear_cache()
    house(
        monkeypatch,
        rooms=registry.Registry(
            "full",
            {"g": "Garden"},
            {"light.gard": "g", "light.path": "g"},
            area_aliases={"g": ("Garten",)},
        ),
        states=[
            state("light.gard", "off", "Garden lights"),
            state("light.path", "off", "Path lamp"),
        ],
    )
    got = answer("um 7 Uhr die Lichter im Garten an", seven(on("Lichter", room="Garten")))
    assert got.card is None and got.text.startswith("Which one do you mean: Garden lights")
    got = answer("um 7 Uhr alle Lichter im Garten an", seven(on("Lichter", room="Garten")))
    assert got.card is not None


@pytest.mark.parametrize(
    "message",
    [
        "I went for a run at 7",
        "What time does the fan get going at night?",
        "Will the porch lamp come on at sunset?",
        "Have the lights been on every night?",
        "remind me to fire up the coffee machine at 7am",
    ],
)
def test_still_not_a_wish(message):
    assert not chat.may_be_wish(message)


# -- the third review: in its place ------------------------------------------------------------

BD_DE = "wenn die Back door aufgeht"


def opens_de(words, *actions, **fields):
    return when(words, "Back door", "opens", *actions, **fields)


LONG = {"also_wants": "for_how_long"}


@pytest.mark.parametrize(
    ("message", "wish"),
    [
        (f"Turn on the hall light {BD} for 5 minutes", opens(BD, H, **LONG)),
        (f"Flurlicht an {BD_DE} für 5 Minuten", opens_de(BD_DE, FLUR, **LONG)),
        (
            "Turn on the hall light when motion is seen in the hall for 5 minutes",
            mo("when motion is seen in the hall", H, **LONG),
        ),
        ("Wenn die Back door aufgeht 5 Minuten lang Flurlicht an", opens_de("", FLUR)),
        (
            "Wenn sich im Flur was bewegt 10 Minuten Flurlicht an",
            mo("Wenn sich im Flur was bewegt", FLUR),
        ),
    ],
)
def test_an_amount_after_an_event_is_how_long_it_lasts(message, wish):
    assert answer(message, wish).text == FOR_HOW_LONG


@pytest.mark.parametrize(
    ("message", "wish"),
    [
        (f"{BD} turn on the hall light and when it closes turn it off", opens(BD, H)),
        (f"{BD} turn on the hall light once it's on", opens(BD, H)),
        (f"{BD} turn on the hall light as soon as it goes off", opens(BD, H)),
        (f"{BD} and the hall light is off, turn on the porch lamp", opens(BD, P)),
        (f"{BD} and it is on turn on the porch lamp", opens(BD, P)),
        (f"Flurlicht an {BD_DE} und Stehlampe aus wenn es zugeht", opens_de(BD_DE, FLUR, STO)),
        (
            "Wenn die Back door aufgeht und die Stehlampe an ist, Flurlicht an",
            opens_de("Wenn die Back door aufgeht", FLUR),
        ),
    ],
)
def test_a_second_when_beside_a_device_start(message, wish):
    assert answer(message, wish).text == A_CONDITION


@pytest.mark.parametrize(
    ("message", "wish"),
    [
        (
            "Dimme um 22 Uhr das Flurlicht um 30 Prozent",
            at("22:00", act("set_brightness", "Flurlicht", 30)),
        ),
        (
            "Living heating um 6 Uhr um 10 Grad runter",
            at("06:00", act("set_temperature", "Living heating", 10)),
        ),
        (
            "turn the hall light down 20 percent at 9pm",
            at("21:00", act("set_brightness", "hall light", 20)),
        ),
        (
            "turn the living heating up 10 degrees at 7am",
            at("07:00", act("set_temperature", "living heating", 10)),
        ),
        ("set the bedroom fan to speed 3 at 10pm", at("22:00", act("set_fan_speed", "fan", 3))),
        ("Bedroom fan um 22 Uhr auf 2", at("22:00", act("set_fan_speed", "Bedroom fan", 2))),
        (
            "dim the hall light and the porch lamp to 30 percent at 9pm",
            at("21:00", act("set_brightness", "hall light and the porch lamp", 30)),
        ),
        (
            "Um 21 Uhr Flurlicht auf 30 Prozent und Stehlampe an",
            at(
                "21:00",
                act("set_brightness", "Flurlicht", 30),
                act("set_brightness", "Stehlampe", 30),
            ),
        ),
    ],
)
def test_a_value_that_is_not_what_the_card_would_set(message, wish):
    assert answer(message, wish).card is None


@pytest.mark.parametrize(
    ("message", "wish", "want"),
    [
        (
            "At 7am hall light on, porch lamp on only on Mondays",
            at("07:00", H, P, weekdays=["mon"]),
            ANOTHER_TIME,
        ),
        (
            "Um 7 Uhr Flurlicht an, Stehlampe nur montags",
            at("07:00", FLUR, ST, weekdays=["mon"]),
            ANOTHER_TIME,
        ),
        (f"Turn on the hall light once {BD}", opens(BD, H), ONLY_WEEKDAYS),
        (f"Once {BD} turn on the hall light", opens(BD, H), ONLY_WEEKDAYS),
        (f"Einmal {BD_DE} Flurlicht an", opens_de(BD_DE, FLUR), ONLY_WEEKDAYS),
        (
            "Lass das Schlafzimmer Rollo um 20 Uhr zu",
            at("20:00", act("close", "Schlafzimmer Rollo")),
            unread("Lass"),
        ),
        (
            "Lass das Schlafzimmer Rollo um 20 Uhr offen",
            at("20:00", act("open", "Schlafzimmer Rollo")),
            unread("Lass"),
        ),
        ("Every Sat do turn on the hall light at 7am", at("07:00", H), unread("do")),
        ("Schalte sonntags do das Flurlicht um 7 Uhr an", at("07:00", FLUR), unread("do")),
    ],
)
def test_words_in_the_wrong_place(message, wish, want):
    assert answer(message, wish).text == want


@pytest.mark.parametrize(
    ("message", "wish", "want"),
    [
        ("Mach jeden Freitag so um 7 Uhr das Flurlicht an", at("07:00", FLUR), "Every Friday"),
        ("montags so gegen 7 Uhr Flurlicht an", at("07:00", FLUR), "Every Monday"),
        ("Fr, Sa und So um 7 Uhr Flurlicht an", at("07:00", FLUR), "Every Friday, Saturday and"),
        ("Mo, Do um 7 Uhr Flurlicht an", at("07:00", FLUR), "Every Monday and Thursday"),
        ("jeden Do um 7 Uhr Flurlicht an", at("07:00", FLUR), "Every Thursday"),
    ],
)
def test_so_and_do_are_days_only_in_a_list(message, wish, want):
    assert card(answer(message, wish)).startswith(want)


@pytest.mark.parametrize(
    ("message", "wish"),
    [
        ("At Christmas, turn on the Christmas lights at 5pm", at("17:00", on("Christmas lights"))),
        ("Zu Christmas um 17 Uhr die Christmas lights an", at("17:00", on("Christmas lights"))),
        (
            "In summer, turn on the Summer house light at 9pm",
            at("21:00", on("Summer house light")),
        ),
        (f"{BD} and there is a party, turn on the party light", opens(BD, on("party light"))),
        (f"{BD} at Christmas, turn on the Christmas lights", opens(BD, on("Christmas lights"))),
    ],
)
def test_one_word_of_a_name_alone(monkeypatch, message, wish):
    connection.clear_cache()
    extra = [
        state("light.xmas", "off", "Christmas lights"),
        state("light.summer", "off", "Summer house light"),
        state("light.party", "off", "Party light"),
    ]
    house(monkeypatch, rooms=ROOMS, states=HOUSE + extra)
    assert answer(message, wish).card is None


@pytest.mark.parametrize(
    ("message", "wish", "want"),
    [
        ("Turn on the Sunday lamp at 8pm", at("20:00", on("Sunday lamp")), "Every day at 20:00"),
        (
            "Turn on the Sunday lamp at 8pm on Mondays",
            at("20:00", on("Sunday lamp"), weekdays=["mon"]),
            "Every Monday at 20:00",
        ),
        ("Um 20 Uhr die Sunday lamp an", at("20:00", on("Sunday lamp")), "Every day at 20:00"),
    ],
)
def test_a_day_in_a_name_is_no_schedule(monkeypatch, message, wish, want):
    connection.clear_cache()
    house(monkeypatch, rooms=ROOMS, states=HOUSE + [state("light.sun", "off", "Sunday lamp")])
    assert card(answer(message, wish)) == f"{want} | Turn on Sunday lamp"


@pytest.mark.parametrize(
    "message",
    [
        "The hall light went on at 7am",
        "The office blind broke when I closed it",
        "Once I turned on the coffee machine and forgot it",
        "Der Fernseher läuft jeden Abend",
        "Ich mache jeden Abend um 11 das Küchenlicht aus",
        "If I leave the porch lamp on all night, how much power does it use",
        "Have the office blinds been closed every night",
        "Every night at 11pm I turn off the kitchen light, is that wise",
        "Das Flurlicht war gestern um 23 Uhr noch an",
        "Wenn ich das Flurlicht anmache, flackert es",
        "It's dark, turn on the hall light",
        "Mach das Licht im Flur an, es ist dunkel",
    ],
)
@pytest.mark.parametrize("starts", ["time", "other"])
def test_a_message_that_asks_for_nothing_is_an_ordinary_turn(message, starts):
    assert chat.prepare_card(reply(HALL, starts=starts, at="07:00"), message) is None


@pytest.mark.parametrize(
    ("message", "wish", "want"),
    [
        ("Schalte das Flurlicht um 23 Uhr ab", at("23:00", FLUR_OFF), "Turn off Flurlicht"),
        ("Dreh um 23 Uhr die Stehlampe ab", at("23:00", STO), "Turn off Stehlampe"),
        (
            "Zieh um 7 Uhr das Schlafzimmer Rollo hoch",
            seven(act("open", "Schlafzimmer Rollo")),
            "Open Schlafzimmer Rollo",
        ),
        (
            "Zieh um 7 Uhr das Schlafzimmer Rollo zu",
            seven(act("close", "Schlafzimmer Rollo")),
            "Close Schlafzimmer Rollo",
        ),
        (
            "Zieh um 7 Uhr das Schlafzimmer Rollo runter",
            seven(act("close", "Schlafzimmer Rollo")),
            "Close Schlafzimmer Rollo",
        ),
        ("send the robot home at 9am", at("09:00", act("return_to_base", "robot")), "Robot"),
        (
            "Wenn jemand die Back door aufmacht, Flurlicht an",
            opens_de("Wenn jemand die Back door aufmacht", FLUR),
            "Turn on Flurlicht",
        ),
        (
            "Wenn 5 Minuten keine Bewegung mehr im Flur war, Flurlicht aus",
            mo("Wenn 5 Minuten keine Bewegung mehr im Flur war", FLUR_OFF, for_minutes=5),
            "Turn off Flurlicht",
        ),
    ],
)
def test_everyday_words_of_the_third_review(message, wish, want):
    assert chat.may_be_wish(message) and chat.about_the_house(message)
    assert want in card(answer(message, wish))


def test_ab_before_a_time_is_from_then_on():
    got = answer("Flurlicht ab 6:15 Uhr an", at("06:15", FLUR))
    assert card(got) == "Every day at 06:15 | Turn on Flurlicht (Hall)"


# -- read from the message, the model's field only a hint ---------------------------------------


def does(words, do, device, room="", value=-1):
    """An action as a model fills it in: its copy of the words and its own reading."""
    return {"words": words, "do": do, "device": device, "room": room, "value": value}


def starts(device, *actions, change="none", **fields):
    """A device start of which the model copied the device only."""
    return when(device, device, change, *actions, **fields)


def model(do, device, words="", **kw):
    return does(words, do, device, **kw)


HALL_ON = model("turn_on", "hall light")
AT7_HALL = "Every day at 07:00 | Turn on Hall light (Hall)"
AT7_OFF = "Every day at 07:00 | Turn off Hall light (Hall)"
OPENED = "When Back door is opened | "
COFFEE_30 = (
    "When Coffee machine (Kitchen) has been on for 30 minutes | Turn off Coffee machine (Kitchen)"
)

SLOPPY = [
    # the whole start clause, whatever the model copied of it
    (
        "when the back door opens turn on the hall light",
        starts("back door", HALL_ON, change="closes"),
        OPENED + ON_HALL,
    ),
    (
        "when the Front door gets locked switch off the hall light",
        starts("Front door", model("turn_off", "hall light"), change="locks"),
        "When Front door is locked | Turn off Hall light (Hall)",
    ),
    (
        "when the coffee machine is switched on turn on the kitchen light",
        starts("coffee machine", model("turn_on", "kitchen light"), change="motion"),
        "When Coffee machine (Kitchen) is switched on | Turn on Kitchen light (Kitchen)",
    ),
    (
        "when theres been no motion on the Hall motion for 5 minutes turn off the hall light",
        starts("Hall motion", model("turn_off", "hall light"), starts="other", for_minutes=3),
        "When Hall motion (Hall) has seen no motion for 5 minutes | Turn off Hall light (Hall)",
    ),
    (
        "wenn die Coffee machine an geht Flurlicht an",
        starts("Coffee machine", model("turn_on", "Flurlicht"), change="turns_off"),
        "When Coffee machine (Kitchen) is switched on | " + ON_FLUR,
    ),
    (
        "wenn der Hall motion sieht was Flurlicht an",
        starts("Hall motion", model("turn_on", "Flurlicht"), starts="other"),
        "When Hall motion (Hall) sees motion | " + ON_FLUR,
    ),
    (
        "when the back door opens the hall light should come on",
        starts("back door", model("turn_off", "hall light")),
        OPENED + ON_HALL,
    ),
    # what to do, from the verbs
    (
        "play the Television at 7am",
        at("07:00", model("other", "Television")),
        "Every day at 07:00 | Play Television (Living room)",
    ),
    (
        "pause the Television at 10pm",
        at("22:00", model("turn_off", "Television")),
        "Every day at 22:00 | Pause Television (Living room)",
    ),
    (
        "run the Robot at 10am",
        at("10:00", model("other", "Robot")),
        "Every day at 10:00 | Start Robot",
    ),
    (
        "send the robot home at 5pm",
        at("17:00", model("other", "robot")),
        "Every day at 17:00 | Send Robot home",
    ),
    (
        "Um 7 Uhr soll der Ventilator im Schlafzimmer mitlaufen",
        at("07:00", model("other", "Ventilator", room="Schlafzimmer")),
        "Every day at 07:00 | Turn on Bedroom fan (Bedroom)",
    ),
    ("switch off the hall light at 7am", at("07:00", HALL_ON), AT7_OFF),
    ("switch on the hall light at 7am", at("07:00", model("other", "hall light")), AT7_HALL),
    (
        "open the office blind at 8am",
        at("08:00", model("close", "office blind")),
        "Every day at 08:00 | Open Office blind (Office)",
    ),
    (
        "at 7am turn the hall light and the porch lamp on",
        at("07:00", model("turn_off", "hall light"), model("turn_off", "porch lamp")),
        "Every day at 07:00 | Turn on Hall light (Hall); Turn on Porch lamp (Porch)",
    ),
    # the days code reads
    (
        "turn on the hall light at 7am on tuesdays",
        at("07:00", HALL_ON, weekdays=["mon"]),
        "Every Tuesday at 07:00 | Turn on Hall light (Hall)",
    ),
    (
        "Flurlicht sonntag bis donnerstag um 22 Uhr aus",
        at("22:00", model("turn_off", "Flurlicht"), weekdays=WEEKDAYS),
        "Every Monday, Tuesday, Wednesday, Thursday and Sunday at 22:00 | "
        "Turn off Flurlicht (Hall)",
    ),
    ("turn on the hall light at 7am", at("07:00", HALL_ON, weekdays=WEEKDAYS), AT7_HALL),
    # other words for a device or its kind
    (
        "Um 8 Uhr die Rollläden im Büro hoch",
        at("08:00", model("turn_on", "Rollläden", room="Büro")),
        "Every day at 08:00 | Open Office blind (Office)",
    ),
    (
        "Um 7 Uhr die Kaffeemaschine anmachen",
        at("07:00", model("turn_on", "Kaffeemaschine")),
        "Every day at 07:00 | Turn on Coffee machine (Kitchen)",
    ),
    (
        "Wenn die Hintertür aufgeht Flurlicht an",
        starts("Hintertür", model("turn_on", "Flurlicht")),
        OPENED + ON_FLUR,
    ),
    (
        "Wenn die Haustür aufgeschlossen wird Flurlicht an",
        starts("Haustür", model("turn_on", "Flurlicht"), change="locks"),
        "When Front door is unlocked | " + ON_FLUR,
    ),
    (
        "wenn das Waschküchefenster zugemacht wird Flurlicht aus",
        starts("Waschküchefenster", model("turn_off", "Flurlicht"), start_room="Waschküche"),
        "When Laundry window (Laundry) is closed | Turn off Flurlicht (Hall)",
    ),
    # harmless additions and slips
    ("um punkt 7 Flurlicht an", at("07:00", FLUR), "Every day at 07:00 | " + ON_FLUR),
    ("turn on teh hall light at 7am sharp", at("07:00", HALL_ON), AT7_HALL),
    ("turn on the hall light at 7am (Hall light)", at("07:00", HALL_ON), AT7_HALL),
    ("turn on the hall light at 7am, the Hall light i mean", at("07:00", HALL_ON), AT7_HALL),
    (
        "turn on the hall light every day at half 9",
        at("08:30", HALL_ON),
        'Do you mean "half past 9"? ' + chat.AT_WHAT_TIME,
    ),
    # the start device switched back
    (
        "when the coffee machine has been on for 30 minutes turn it off again",
        starts("coffee machine", model("turn_off", "it", "turn it off again")),
        COFFEE_30,
    ),
    (
        "wenn die Kaffeemaschine 30 Minuten an ist, schalt sie wieder aus",
        starts("Kaffeemaschine", model("turn_off", "sie", "schalt sie wieder aus")),
        COFFEE_30,
    ),
    (
        "when the coffee machine has been on for more than 30 minutes turn it off",
        starts("coffee machine", model("turn_off", "it", "turn it off")),
        COFFEE_30,
    ),
]


@pytest.mark.parametrize(("message", "wish", "want"), SLOPPY, ids=[s[0] for s in SLOPPY])
def test_read_from_the_message(message, wish, want):
    got = answer(message, wish)
    assert (card(got) if got.card else got.text) == want


@pytest.mark.parametrize(
    ("message", "wish"),
    [
        (
            "when the back door opens lock the Front door",
            starts("back door", model("turn_on", "Front door")),
        ),
        ("Um 22 Uhr die Haustür abschließen", at("22:00", model("turn_on", "Haustür"))),
        (
            "turn off the hall light at 7am, weekends off",
            at("07:00", model("turn_off", "hall light"), weekdays=WEEKDAYS),
        ),
        ("turn on the hall light at 7am on tuseday", at("07:00", HALL_ON, weekdays=["tue"])),
        ("turn on the hall light at 7am (porch lamp)", at("07:00", HALL_ON)),
        ("turn off all the lights at 7am (porch lamp)", at("07:00", off("all the lights"))),
        ("turn on the hall light at 7am, i mean the Porch lamp", at("07:00", HALL_ON)),
        ("turn on the hall light at 7am, also the porch lamp", at("07:00", HALL_ON)),
        ("um 22 Uhr das Flurlicht auschalten", at("22:00", FLUR_OFF)),
        ("um 22 Uhr das Flurlicht ausschaltn", at("22:00", FLUR)),
        (
            "when the coffee machine turns off turn it on again",
            starts("coffee machine", model("turn_on", "it", "turn it on again")),
        ),
        (
            "when the coffee machine has been on for 30 minutes turn it off until 7",
            starts("coffee machine", model("turn_off", "it", "turn it off")),
        ),
        (
            "when the back door opens turn on the hall light again",
            starts("back door", HALL_ON),
        ),
        (
            "close the office blind and open the bedroom blind at 8pm",
            at("20:00", model("open", "office blind"), model("close", "bedroom blind")),
        ),
    ],
)
def test_no_card_from_a_sloppy_field(message, wish):
    got = chat.prepare_card(reply(*wish[0], **wish[1]), message)
    assert got is None or got.card is None, got.card.lines


# -- a word is never rewritten into another ------------------------------------------------------

_PREFIXES = {
    "ab": {"on", "start", "play"},
    "aus": {"on", "start", "play"},
    "an": {"off"},
    "ein": {"off"},
    "auf": {"off", "close"},
    "hoch": {"off", "close"},
    "zu": {"on", "open"},
    "runter": {"on", "open"},
}
_STEMS = {
    "schalten": "geschaltet",
    "machen": "gemacht",
    "gehen": "gegangen",
    "knipsen": "geknipst",
    "schmeißen": "geschmissen",
    "fahren": "gefahren",
    "ziehen": "gezogen",
    "lassen": "gelassen",
    "drehen": "gedreht",
    "stellen": "gestellt",
    "laufen": "gelaufen",
    "schließen": "geschlossen",
}


@pytest.mark.parametrize("prefix", _PREFIXES)
def test_a_separable_verb_is_never_read_the_other_way_round(prefix):
    opposite = _PREFIXES[prefix]
    changes = {f"turns_{what}" for what in opposite} | {f"{what}s" for what in opposite}
    for stem, participle in _STEMS.items():
        for word in (prefix + stem, f"{prefix}zu{stem}", prefix + participle):
            assert not automation_words.said_to_do(word, True) & opposite, word
            assert automation_words.change_said(f"wenn das Licht {word}") not in changes, word


@pytest.mark.parametrize(
    "word",
    "abzuschalten abmachen abmacht abzumachen abgehen abgeht abzugehen abknipsen".split(),
)
def test_ab_is_off(word):
    wish = at("22:00", model("turn_off", "Flurlicht", f"das Flurlicht {word}"))
    got = answer(f"Das Flurlicht soll um 22 Uhr {word}", wish)
    assert card(got) == "Every day at 22:00 | Turn off Flurlicht (Hall)"


@pytest.mark.parametrize(
    ("message", "wish"),
    [
        # a wrong "do" for a device called by a German word
        (
            "Um 7 Uhr Kaffeemaschine und Flurlicht an und Stehlampe aus",
            at(
                "07:00",
                model("turn_off", "Kaffeemaschine"),
                model("turn_on", "Flurlicht"),
                model("turn_off", "Stehlampe"),
            ),
        ),
        # an action or a start the message never mentions
        (
            "turn off the hall light at 11pm",
            at("23:00", off("hall light"), off("desk plug")),
        ),
        (
            "when the back door opens turn on the hall light",
            at(
                "",
                HALL_ON,
                on("bedroom light"),
                starts="device",
                start_words="when the back door opens",
                start_device="back door",
                start_change="opens",
            ),
        ),
        ("when it opens turn on the hall light", starts("back door", HALL_ON)),
        # "an" may be the direction and not the day's
        ("Flurlicht um 7 Uhr an sonntags aus", at("07:00", FLUR_OFF, weekdays=["sun"])),
        ("Flurlicht um 7 Uhr an Sonntag aus", at("07:00", FLUR_OFF, weekdays=["sun"])),
        # an explanation behind another device
        (
            "at 11pm turn off the porch lamp and turn on the hall light, I mean the porch lamp",
            at("23:00", off("porch lamp"), HALL_ON),
        ),
    ],
)
def test_no_card_when_a_word_is_out_of_its_place(message, wish):
    got = chat.prepare_card(reply(*wish[0], **wish[1]), message)
    assert got is None or got.card is None, got.card.lines


@pytest.mark.parametrize(
    ("message", "wish", "want"),
    [
        (
            "Flurlicht an Sonntagen um 9 Uhr aus",
            at("09:00", FLUR_OFF, weekdays=["sun"]),
            "Every Sunday at 09:00 | Turn off Flurlicht (Hall)",
        ),
        (
            "switch the hall light back on at 7am",
            at("07:00", HALL_ON),
            "Every day at 07:00 | Turn on Hall light (Hall)",
        ),
        (
            "shut the hall light off at 7am",
            at("07:00", off("hall light")),
            "Every day at 07:00 | Turn off Hall light (Hall)",
        ),
    ],
)
def test_a_few_more_ways_of_saying_it(message, wish, want):
    assert card(answer(message, wish)) == want


def test_a_full_name_behind_an_article_is_that_device_alone(monkeypatch):
    lamps = [state("light.porch_all", "off", "Porch lights"), *HOUSE]
    rooms = replace(ROOMS, entity_area={**ROOMS.entity_area, "light.porch_all": "a2"})
    house(monkeypatch, rooms=rooms, states=lamps)
    connection.clear_cache()
    wish = sun("sunset", on("die Porch lights", room="Porch"), offset=15)
    got = answer("Mach bitte 15 Minuten nach Sonnenuntergang die Porch lights an", wish)
    assert card(got) == "Every day, 15 minutes after sunset | Turn on Porch lights (Porch)"


@pytest.mark.parametrize("name", ["Den Spot", "Die Bar", "A Star"])
def test_a_name_that_begins_like_an_article_stays_whole(monkeypatch, name):
    both = [state("light.one", "off", name), state("light.two", "off", name.split()[1])]
    house(monkeypatch, rooms=ROOMS, states=[*both, *HOUSE])
    connection.clear_cache()
    got = answer(f"Turn on {name} at 7am", at("07:00", on(name)))
    assert got.card is None or card(got) == f"Every day at 07:00 | Turn on {name}"


def test_a_polite_question_behind_the_start_is_a_wish():
    message = "Wenn das Flurlicht angeht, kannst du die Stehlampe ausschalten?"
    assert automation_words.is_request(automation_words.lower(message))
    for said in (
        "ist das flurlicht an, weißt du das?",
        "when it gets dark, will the porch lamp turn on?",
        "wenn es dunkel wird, könnte die stehlampe angehen",
    ):
        assert not automation_words.is_request(said)


@pytest.mark.parametrize("word", ["q" * 300, "licht" * 60])
def test_a_long_run_of_letters_costs_nothing(word):
    began = time.monotonic()
    automation_words.made_of(word, automation_words.all_kind_words())
    chat.may_be_wish(f"hello {word[:290]}")
    assert time.monotonic() - began < 0.2
