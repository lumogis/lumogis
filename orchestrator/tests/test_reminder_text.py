# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Reading a chat sentence as a reminder (LUM-1143). Pure functions, no I/O."""

# ruff: noqa: E501  (a sentence and what it reads as stay on one line)

from __future__ import annotations

import datetime as dt
import time
from zoneinfo import ZoneInfo

import pytest
from services.reminder_text import read
from services.schedule_times import Schedule

#: Wednesday 30 December 2026, 14:20.
NOW = dt.datetime(2026, 12, 30, 14, 20, tzinfo=ZoneInfo("Australia/Brisbane"))

WEEKDAYS = "mon,tue,wed,thu,fri"
SUGGESTED = None  # no time said

# (sentence, a piece of the text, repeat, every, weekdays, date, time)
# date: None when no day is said; for month and year the day the schedule keeps.
MEASURED = [
    ("Remind me on Friday at 9 to call the plumber", "plumber", "none", 1, "", "2027-01-01", "09:00"),
    ("Remind me tomorrow at 7:30 am to take the bins in", "bins", "none", 1, "", "2026-12-31", "07:30"),
    ("Remind me every second Tuesday at 6 pm to put the recycling out", "recycling", "week", 2, "tue", None, "18:00"),
    ("remind me in 20 minutes to check the oven", "oven", "none", 1, "", "2026-12-30", "14:40"),
    ("Remind me on 1 March at 9am to renew the car registration", "registration", "none", 1, "", "2027-03-01", "09:00"),
    ("Remind me every day at 7 am to water the garden", "water", "day", 1, "", None, "07:00"),
    ("Every weekday at 8:15 remind me to pack the lunch boxes", "lunch", "week", 1, WEEKDAYS, None, "08:15"),
    ("Remind me every Monday and Thursday at 5 pm to take my medicine", "medicine", "week", 1, "mon,thu", None, "17:00"),
    ("Remind me on the 15th of every month at 10 to pay the rent", "rent", "month", 1, "", "15", "10:00"),
    ("Remind me every year on 12 May at 8 am about Mum's birthday", "birthday", "year", 1, "", "05-12", "08:00"),
    ("Remind me tonight at 8 to call Dad", "dad", "none", 1, "", "2026-12-30", "20:00"),
    ("Can you remind me next Monday to send the invoice?", "invoice", "none", 1, "", "2027-01-04", SUGGESTED),
    ("remind me to buy milk", "milk", "none", 1, "", None, SUGGESTED),
    ("Remind me in 3 days at noon to return the library books", "library", "none", 1, "", "2027-01-02", "12:00"),
    ("Please remind me on 24/01/2027 at 16:45 to pick up the cake", "cake", "none", 1, "", "2027-01-24", "16:45"),
    ("Remind me every 3 weeks on Saturday at 10 to mow the lawn", "mow", "week", 3, "sat", None, "10:00"),
    ("Remind me in two hours to move the car", "car", "none", 1, "", "2026-12-30", "16:20"),
    ("Remind me on Sunday evening to put the bins out", "bins", "none", 1, "", "2027-01-03", "19:00"),
    ("Remind me tomorrow to ask Sam about the 5 pm meeting", "5 pm meeting", "none", 1, "", "2026-12-31", SUGGESTED),
    ("Remind me at half past six to feed the cat", "cat", "none", 1, "", None, "18:30"),
    ("Erinnere mich am Freitag um 9 Uhr, den Klempner anzurufen", "Klempner", "none", 1, "", "2027-01-01", "09:00"),
    ("Erinner mich morgen um halb acht an die Mülltonnen", "tonnen", "none", 1, "", "2026-12-31", "07:30"),
    ("Erinnere mich jeden zweiten Dienstag um 18 Uhr an die gelbe Tonne", "Tonne", "week", 2, "tue", None, "18:00"),
    ("Erinnere mich in 20 Minuten an den Ofen", "Ofen", "none", 1, "", "2026-12-30", "14:40"),
    ("Erinnere mich am 1. März um 9 Uhr, das Auto umzumelden", "Auto", "none", 1, "", "2027-03-01", "09:00"),
    ("Erinnere mich jeden Tag um 7 Uhr, die Blumen zu gießen", "Blumen", "day", 1, "", None, "07:00"),
    ("Erinnere mich werktags um 8:15 an die Brotdosen", "Brot", "week", 1, WEEKDAYS, None, "08:15"),
    ("Erinnere mich montags und donnerstags um 17 Uhr an meine Tabletten", "Tablet", "week", 1, "mon,thu", None, "17:00"),
    ("Erinnere mich am 15. jedes Monats um 10 Uhr an die Miete", "Miete", "month", 1, "", "15", "10:00"),
    ("Erinnere mich jedes Jahr am 12. Mai um 8 Uhr an Mamas Geburtstag", "Geburtstag", "year", 1, "", "05-12", "08:00"),
    ("Erinnere mich übermorgen um 14:30 an den Zahnarzt", "Zahnarzt", "none", 1, "", "2027-01-01", "14:30"),
    ("Kannst du mich heute Abend um 8 daran erinnern, Papa anzurufen?", "Papa", "none", 1, "", "2026-12-30", "20:00"),
    ("Erinnere mich in zwei Wochen an die Rechnung", "Rechnung", "none", 1, "", "2027-01-13", SUGGESTED),
    ("Erinnere mich alle drei Wochen samstags um 10 ans Rasenmähen", "Rasen", "week", 3, "sat", None, "10:00"),
    ("Erinnere mich daran, Milch zu kaufen", "Milch", "none", 1, "", None, SUGGESTED),
    ("Erinnere mich nächsten Montag um viertel nach neun an die Rechnung", "Rechnung", "none", 1, "", "2027-01-04", "09:15"),
]  # fmt: skip


def _draft(sentence: str, now: dt.datetime = NOW):
    reading = read(sentence, now)
    assert reading is not None and reading.kind == "draft", reading
    return reading.draft


@pytest.mark.parametrize("sentence,piece,repeat,every,weekdays,day,at", MEASURED)
def test_the_measured_sentences(sentence, piece, repeat, every, weekdays, day, at):
    d = _draft(sentence)

    assert piece.lower() in d.text.lower()
    assert (d.repeat, d.every, ",".join(d.weekdays)) == (repeat, every, weekdays)
    if repeat == "month":
        assert d.date.day == int(day)
    elif repeat == "year":
        assert f"{d.date:%m-%d}" == day
    elif repeat == "none" and day:
        assert d.date.isoformat() == day
    elif repeat == "none":
        assert not d.day_said
    if at is None:
        assert not d.time_said
        assert d.time == dt.time(9, 0)
    else:
        assert f"{d.time:%H:%M}" == at
    assert not d.unsure


# More ways of saying it: (sentence, text, date, time, rule). A rule is "repeat every days".
VARIED = [
    ("remind me on the 3rd of March to book the flights", "Book the flights", "2027-03-03", "09:00", ""),
    ("remind me at 5pm to leave", "Leave", "2026-12-30", "17:00", ""),
    ("remind me at 4 to start dinner", "Start dinner", "2026-12-30", "16:00", ""),
    ("remind me at quarter to 8 to leave for school", "Leave for school", "2026-12-30", "19:45", ""),
    ("remind me in a week to check the battery", "Check the battery", "2027-01-06", "09:00", ""),
    ("remind me in half an hour to flip the roast", "Flip the roast", "2026-12-30", "14:50", ""),
    ("remind me every other Friday to water the orchid", "Water the orchid", "2027-01-01", "09:00", "week 2 fri"),
    ("remind me each morning to take my pills", "Take my pills", "2026-12-31", "09:00", "day 1"),
    ("remind me to call Ana on Friday at 9", "Call Ana", "2027-01-01", "09:00", ""),
    ("don't let me forget the passports on Friday", "The passports", "2027-01-01", "09:00", ""),
    ("Don't let me forget Sam's party this Saturday at 2", "Sam's party", "2027-01-02", "14:00", ""),
    ("set a reminder for 6pm: feed the dog", "Feed the dog", "2026-12-30", "18:00", ""),
    ("hey can you remind me this evening to ring mum", "Ring mum", "2026-12-30", "19:00", ""),
    ("could you please remind me at noon tomorrow to move the bins?", "Move the bins", "2026-12-31", "12:00", ""),
    ("remind me on March 1st to pay the insurance", "Pay the insurance", "2027-03-01", "09:00", ""),
    ("remind me monthly on the 3rd to pay the phone bill", "Pay the phone bill", "2027-01-03", "09:00", "month 1"),
    ("remind me on the last day of every month to submit hours", "Submit hours", "2026-12-31", "09:00", "month 1"),
    ("remind me on weekends at 10 to water the plants", "Water the plants", "2027-01-02", "10:00", "week 1 sat,sun"),
    ("remind me weekly to empty the dehumidifier", "Empty the dehumidifier", "2026-12-31", "09:00", "week 1 thu"),
    ("remind me Tuesdays and Thursdays at 7am to swim", "Swim", "2026-12-31", "07:00", "week 1 tue,thu"),
    ("remind me every Monday to Friday at 7 to get up", "Get up", "2026-12-31", "07:00", f"week 1 {WEEKDAYS}"),
    ("remind me 10 minutes from now to check the pasta", "Check the pasta", "2026-12-30", "14:30", ""),
    ("remind me in a fortnight to check", "Check", "2027-01-13", "09:00", ""),
    ("remind me first thing tomorrow to email Jo", "Email Jo", "2026-12-31", "09:00", ""),
    ("remind me on Thursday the 7th to see the dentist", "See the dentist", "2027-01-07", "09:00", ""),
    ("remind me on Monday 12 April to renew", "Renew", "2027-04-12", "09:00", ""),
    ("remind me on Friday night to lock the shed", "Lock the shed", "2027-01-01", "20:00", ""),
    ("remind me at midnight to submit the form", "Submit the form", "2026-12-31", "00:00", ""),
    ("remind me tomorrow 7:30 to leave", "Leave", "2026-12-31", "07:30", ""),
    ("remind me at twenty past nine tonight to call", "Call", "2026-12-30", "21:20", ""),
    ("I need you to remind me to call the bank on Monday", "Call the bank", "2027-01-04", "09:00", ""),
    ("Tomorrow at 9, remind me to call the school", "Call the school", "2026-12-31", "09:00", ""),
    ("erinnere mich daran, Ana am Freitag um 9 anzurufen", "Ana anzurufen", "2027-01-01", "09:00", ""),
    ("erinnere mich heute um 18 uhr an den müll", "Den müll", "2026-12-30", "18:00", ""),
    ("erinnere mich um viertel vor acht an die schule", "Die schule", "2026-12-30", "19:45", ""),
    ("erinnere mich in einer stunde an die wäsche", "Die wäsche", "2026-12-30", "15:20", ""),
    ("erinnere mich jeden abend an die tabletten", "Die tabletten", "2026-12-30", "19:00", "day 1"),
    ("Erinner mich uebermorgen frueh an die Waesche", "Die Waesche", "2027-01-01", "09:00", ""),
    ("erinnere mich naechsten freitag um halb drei an den friseur", "Den friseur", "2027-01-01", "14:30", ""),
    ("erinnere mich jeden Monat am 1. an die Miete", "Die Miete", "2027-01-01", "09:00", "month 1"),
    ("Erinnere mich am Montagabend an den Chor", "Den Chor", "2027-01-04", "19:00", ""),
    ("erinnere mich um 8 Uhr abends an den Film", "Den Film", "2026-12-30", "20:00", ""),
    ("Stell mir eine Erinnerung für Freitag um 14 Uhr: Auto abholen", "Auto abholen", "2027-01-01", "14:00", ""),
    ("erinnere mich am 24.1. um 16:45 an den kuchen", "Den kuchen", "2027-01-24", "16:45", ""),
    ("Jeden Montag erinnere mich um 8 an das Meeting", "Das Meeting", "2027-01-04", "08:00", "week 1 mon"),
    ("erinnere mich in anderthalb stunden an den braten", "Den braten", "2026-12-30", "15:50", ""),
]  # fmt: skip


@pytest.mark.parametrize("sentence,text,day,at,rule", VARIED)
def test_other_ways_of_saying_it(sentence, text, day, at, rule):
    d = _draft(sentence)

    got = "" if d.repeat == "none" else f"{d.repeat} {d.every} {','.join(d.weekdays)}".strip()
    assert (d.text, d.date.isoformat(), f"{d.time:%H:%M}", got, d.unsure) == (
        text,
        day,
        at,
        rule,
        False,
    )


@pytest.mark.parametrize(
    "sentence",
    [
        "remind me next week to chase the plumber",
        "remind me to call her when I get home",
        "remind me on 31 February to test",
        "remind me at 3 or 4 to stretch",
        "remind me Monday or Tuesday to call",
        "remind me tomorrow at 9 and at 5 to take pills",
        "remind me daily at 8am and 8pm to take the drops",
        "erinnere mich zweimal täglich an Wasser",
        "remind me later to check",
        "remind me end of the week to file taxes",
        "erinnere mich am Ende der Woche an die Steuern",
        "remind me in a bit to check",
        "remind me 2 hours before the flight",
        "remind me to submit the report before Friday",
        "remind me on Christmas to call gran",
        "remind me at 10 on New Year's Day to call",
        "remind me to call the plumber tomorrow. He leaves at 5pm.",
        "remind me today at 2 to water",
        "remind me today to water",
    ],
)
def test_a_reading_that_may_be_wrong_says_so(sentence):
    assert _draft(sentence).unsure


@pytest.mark.parametrize(
    "sentence",
    [
        "Remind me what we agreed about the roof",
        "Remind me of the wifi name",
        "Remind me again what we decided",
        "Remind me, what is the wifi password?",
        "remind me the name of the plumber",
        "Erinnere mich nochmal, wie wir das gemacht haben",
        "Remind me when the meeting is",
        "remind me what we planned for Friday",
        "Remind me who is coming on Saturday",
        "remind me how I fixed it last Tuesday",
        "Can you remind me how to reset the router?",
        "This song reminds me of home",
        "She asked me to remind her tomorrow",
        "Tom reminds me of my dad",
        "how do I set a reminder?",
        "stop reminding me",
        "Woran erinnert dich das?",
        "remind me to " + "x" * 500,
    ],
)
def test_an_ordinary_message_is_not_a_request(sentence):
    assert read(sentence, NOW) is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Remind me when I get home to water the plants",
        "Remind me when the bins go out",
        "remind me if it rains to close the windows",
        "Every morning remind me what the weather is",
        "remind me tomorrow what the weather is",
        "Erinnere mich, sobald es regnet, die Wäsche reinzuholen",
    ],
)
def test_what_a_clock_cannot_do(sentence):
    assert read(sentence, NOW).kind == "cannot"


@pytest.mark.parametrize(
    "sentence",
    [
        "show my reminders",
        "Can you list all my reminders, please?",
        "what reminders do I have?",
        "What are my reminders",
        "delete my reminder about the bins",
        "pause all my reminders",
        "Zeig mir meine Erinnerungen",
        "Welche Erinnerungen habe ich?",
        "lösche alle Erinnerungen",
        "verschiebe die Erinnerung zum Zahnarzt",
    ],
)
def test_asking_for_the_list(sentence):
    assert read(sentence, NOW).kind == "manage"


@pytest.mark.parametrize("sentence", ["Every day at 7 remind me to walk", "every day at 7"])
def test_a_repeating_time_is_not_moved_to_the_evening(sentence):
    d = _draft(sentence if "remind" in sentence else f"remind me {sentence} to walk")
    assert d.time == dt.time(7, 0)


def test_every_monday_at_9_said_on_a_monday_afternoon_stays_in_the_morning():
    d = _draft("remind me every Monday at 9 to walk", NOW + dt.timedelta(days=5))
    assert (d.date.isoformat(), d.time) == ("2027-01-11", dt.time(9, 0))


def test_the_31st_starts_in_a_month_that_has_one():
    february = NOW.replace(year=2027, month=2, day=10)
    d = _draft("remind me every month on the 31st to pay", february)

    assert d.date.isoformat() == "2027-03-31"
    zone = ZoneInfo("Australia/Brisbane")
    rule = Schedule(start=d.date, at=d.time, zone=zone, repeat="month")
    assert "on the 31st, or the last day" in rule.words(rule.next_after(february), now=february)


def test_later_sentences_stay_part_of_the_text():
    d = _draft("Remind me tomorrow at 9 to call the plumber. His number is 07 5550 0000.")
    assert d.text == "Call the plumber. His number is 07 5550 0000."


def test_nothing_left_is_called_reminder():
    assert _draft("set a reminder for tomorrow at 9").text == "Reminder"


def test_input_built_to_backtrack_ends_quickly():
    for sentence in (
        "remind me " + "on " * 160,
        "remind me " + "every monday and " * 30,
        "remind me " + "1 " * 240,
        "remind me at " + "9:" * 240,
        "please " * 70,
        "remind me in " + "1 hour and " * 50,
        "remind me every day " + "except " * 70,
        "remind me about our " * 30,
        "remind me the " + "1 " * 240,
        "bitte " * 80 + "erinnern",
        "remind me " + "monday and " * 45,
        "x, please " * 49 + "remind me",
        "x, " + "please " * 70 + "remind me",
        "remind me " + "zxqwv " * 80,
        "x, remind me " + "before " * 70,
        "remind me " + "in 2h " * 80,
        "remind me " + "5 to " * 100,
        "remind me " + "every 3 " * 60,
        "remind me " + "every other month on the " * 20,
        "remind me " + "every " + "teen" * 120,
        "remind me " + "alle zig-" * 60,
    ):
        started = time.perf_counter()
        read(sentence[:500], NOW)
        assert time.perf_counter() - started < 0.05


# ── from the review of the first version ─────────────────────────────────────


def _read_as(sentence: str, now: dt.datetime = NOW) -> tuple:
    d = _draft(sentence, now)
    rule = "" if d.repeat == "none" else f"{d.repeat} {d.every} {','.join(d.weekdays)}".strip()
    return d.text, d.date.isoformat(), f"{d.time:%H:%M}", rule, d.unsure


@pytest.mark.parametrize("sentence,day,at,rule", [
    ("remind me on 2/2 at 10am to go", "2027-02-02", "10:00", ""),
    # "am" is the English morning, never the German preposition
    ("remind me at 6 am on Friday to go", "2027-01-01", "06:00", ""),
    ("remind me at 5 am every Friday to go", "2027-01-01", "05:00", "week 1 fri"),
    ("remind me at 12 am on Friday to go", "2027-01-01", "00:00", ""),
    # lengths of time in two parts
    ("remind me in 1 hour 30 minutes to go", "2026-12-30", "15:50", ""),
    ("remind me in 2 hours and 30 minutes to go", "2026-12-30", "16:50", ""),
    ("remind me in an hour and a half to go", "2026-12-30", "15:50", ""),
    ("remind me in two and a half hours to go", "2026-12-30", "16:50", ""),
    ("erinnere mich in 1 Stunde 30 Minuten an go", "2026-12-30", "15:50", ""),
    ("erinnere mich in anderthalb Stunden an go", "2026-12-30", "15:50", ""),
    # minutes before and after the hour
    ("remind me at 5 to 8 to go", "2026-12-30", "19:55", ""),
    ("remind me at ten past 8 to go", "2026-12-30", "20:10", ""),
    ("remind me at quarter to 9 pm to go", "2026-12-30", "20:45", ""),
    ("remind me on Friday at quarter to 12 pm to go", "2027-01-01", "11:45", ""),
    ("erinnere mich um 5 nach 8 an go", "2026-12-30", "20:05", ""),
    ("erinnere mich um 10 vor 8 an go", "2026-12-30", "19:50", ""),
    ("erinnere mich um acht Uhr dreißig an go", "2026-12-31", "08:30", ""),
])  # fmt: skip
def test_times_read_right(sentence, day, at, rule):
    assert _read_as(sentence)[1:] == (day, at, rule, False)


def test_a_number_of_people_is_no_time():
    d = _draft("remind me to book a table for five to eight people on Friday")
    assert not d.time_said
    assert d.text == "Book a table for five to eight people"


@pytest.mark.parametrize(
    "sentence",
    [
        "Create a reminder email template",
        "Set a reminder in Python code",
        "Give me a reminder of the rules of chess",
        "Add a reminder to the letter that payment is due",
        "Make a reminder for me",
        "Remind me of what happened on 3 May",
        "Remind me about what we discussed on Monday",
        "Remind me about the trip we took on 3 May 2019",
        "Erinnere mich an das, was wir am Montag besprochen haben",
        "On Monday you didn't remind me",
        "Ich kann mich an Montag nicht erinnern",
    ],
)
def test_more_ordinary_messages(sentence):
    assert read(sentence, NOW) is None


@pytest.mark.parametrize(
    "sentence",
    [
        "set a reminder",
        "Add a reminder for Friday",
        "Set a reminder to call Jo",
        "set a reminder, please",
    ],
)
def test_a_reminder_as_asked_for(sentence):
    assert read(sentence, NOW).kind == "draft"


@pytest.mark.parametrize("sentence,text,day,at,rule", [
    ("Dentist on Friday at 10:40, please remind me", "Dentist", "2027-01-01", "10:40", ""),
    ("I need to take my antibiotics at 8am every day, remind me please", "I need to take my antibiotics", "2026-12-31", "08:00", "day 1"),
    ("Dentist on Friday at 10:40. Remind me please.", "Dentist", "2027-01-01", "10:40", ""),
    ("ich muss um viertel nach 3 die kinder abholen, erinner mich dran", "Ich muss die kinder abholen", "2026-12-30", "15:15", ""),
    ("Jeden Montag um 17 Uhr an den Klavierunterricht erinnern", "Den Klavierunterricht", "2027-01-04", "17:00", "week 1 mon"),
    ("Am Freitag um 9 Uhr an die Miete, bitte daran erinnern", "Die Miete", "2027-01-01", "09:00", ""),
    ("erinner mich morgen um 9 dran, dass der Müll raus muss", "Der Müll raus muss", "2026-12-31", "09:00", ""),
    ("Vergiss nicht, mich morgen um 9 daran zu erinnern, Jo anzurufen", "Jo anzurufen", "2026-12-31", "09:00", ""),
    ("Sag mir morgen um 9 Bescheid wegen der Wäsche", "Wegen der Wäsche", "2026-12-31", "09:00", ""),
    ("Gib mir am Freitag um 9 Bescheid", "Reminder", "2027-01-01", "09:00", ""),
    ("remind us on Friday at 9 to go", "Go", "2027-01-01", "09:00", ""),
    ("erinnere uns morgen um 9 an go", "Go", "2026-12-31", "09:00", ""),
    ("erinere mich uebermorgen um 9 an go", "Go", "2027-01-01", "09:00", ""),
    ("remind me on wensday at 9 to go", "Go", "2027-01-06", "09:00", ""),
    ("remind me thurs at 9am to go", "Go", "2026-12-31", "09:00", ""),
    ("remind me sat 10am to mow", "Mow", "2027-01-02", "10:00", ""),
    ("remind me on Mondays and Wednesday at 9am to go", "Go", "2027-01-04", "09:00", "week 1 mon,wed"),
    ("remind me tomorrow arvo to go", "Go", "2026-12-31", "15:00", ""),
    ("erinnere mich am Fr um 9 Uhr an go", "Go", "2027-01-01", "09:00", ""),
    ("erinnere mich jeden Di um 9 Uhr an go", "Go", "2027-01-05", "09:00", "week 1 tue"),
])  # fmt: skip
def test_more_ways_of_asking(sentence, text, day, at, rule):
    assert _read_as(sentence) == (text, day, at, rule, False)


def test_two_days_with_on_are_taken_as_weekly_and_checked():
    assert _read_as("remind me on Mon and Wed at 9am to go")[3:] == ("week 1 mon,wed", True)


@pytest.mark.parametrize("sentence,text,day,at", [
    ("remind me tomorrow at 9am to tell Sam the concert starts at 7pm on Saturday", "Tell Sam the concert starts at 7pm on Saturday", "2026-12-31", "09:00"),
    ("Erinnere mich am Sonntagabend daran, Papa zu sagen, dass die Handwerker am Montag um 7 kommen", "Papa zu sagen, dass die Handwerker am Montag um 7 kommen", "2027-01-03", "19:00"),
    ("Bitte erinnere mich übermorgen früh an den Zahnarzttermin um 14 Uhr", "Den Zahnarzttermin um 14 Uhr", "2027-01-01", "09:00"),
    ("remind me tomorrow morning about the dentist at 2pm", "The dentist at 2pm", "2026-12-31", "09:00"),
    ("remind me in 2 hours about the 3pm call", "The 3pm call", "2026-12-30", "16:20"),
])  # fmt: skip
def test_what_was_not_used_stays_in_the_text(sentence, text, day, at):
    got = _read_as(sentence)
    assert got[:3] == (text, day, at)
    # "the 3pm call" is the text's own time; the others have to be checked
    assert got[4] is not text.startswith("The 3pm")


@pytest.mark.parametrize(
    "sentence",
    [
        "remind me at 5 to start dinner",
        "remind me at 6 on Friday to go",
        "remind me on Friday to go except if it is raining",
        "remind me on Friday to leave before 5",
        "remind me on Friday to pack from Monday",
        "remind me tomorrow to plan the week",
        "remind me tomorrow to ask about the sun cream on sat",
        "erinnere mich morgen an die Fahrt ab Montag",
        "remind me at 9 to meet for 2 hours",
        "remind me tomorrow to go on 3",
        "remind me on 3 May 1998 to go",
    ],
)
def test_any_word_of_time_left_over_is_checked(sentence):
    assert _draft(sentence).unsure


@pytest.mark.parametrize(
    "sentence",
    [
        "remind me every hour to drink",
        "remind me every 36 hours to drink",
        "remind me every few days to go",
        "remind me every couple of days to go",
        "remind me every 90 days to go",
        "remind me every 100 days to go",
        "remind me every 60 weeks to go",
        "remind me every eighteen months to go",
        "remind me every 2 nights to go",
        "remind me every half hour to drink",
        "remind me every quarter of an hour to drink",
        "remind me on the first every 3 months to go",
        "remind me every third day of the month to go",
        "erinnere mich jeden dritten Tag im Monat an den Müll",
        "erinnere mich alle paar Tage an den Müll",
        "erinnere mich alle ein paar Wochen an den Müll",
        "erinnere mich alle anderthalb Wochen an den Müll",
        "erinnere mich alle halbe Stunde zu trinken",
        "erinnere mich jede zweite Nacht an die Tablette",
        "remind me every first Monday of the month to go",
        "remind me on the first Monday of every month to go",
        "remind me every weekday except Friday at 7 to go",
        "erinnere mich jeden ersten Montag im Monat an den Stammtisch",
        "erinnere mich werktags außer freitags um 7 an go",
        "Every 3 months change the filter, remind me from May",
        "Every 100 days change the filter, remind me tomorrow",
        "Every few days water the plants, remind me at 9",
    ],
)
def test_a_repeat_a_schedule_cannot_do(sentence):
    assert read(sentence, NOW).kind == "unsupported"


@pytest.mark.parametrize("days", ["14 days", "2 weeks"])
def test_two_weeks_can_be_said_in_days(days):
    d = _draft(f"remind me every {days} to go")
    assert (d.repeat, d.every) == ("week", 2)


def test_hours_are_counted_as_time_passes_when_the_clocks_change():
    berlin = dt.datetime(2027, 3, 27, 22, 0, tzinfo=ZoneInfo("Europe/Berlin"))  # 02:00 is skipped
    assert _read_as("remind me in 12 hours to go", berlin)[1:3] == ("2027-03-28", "11:00")


# ── from the second review ───────────────────────────────────────────────────


def _full(sentence: str):
    d = _draft(sentence)
    day_and_time = f"{d.date:%m-%d} {d.time:%H:%M}"
    return d.text, day_and_time, d.repeat, d.every, ",".join(d.weekdays), d.unsure


@pytest.mark.parametrize("sentence,text,when", [
    ("remind me tomorrow about the form we got from school", "The form we got from school", "12-31 09:00"),
    ("remind me in 2 hours about the cake we ordered", "The cake we ordered", "12-30 16:20"),
    ("remind me about the meeting we have on Friday at 10", "The meeting we have", "01-01 10:00"),
    ("erinnere mich morgen an das, was wir besprochen haben", "Das, was wir besprochen haben", "12-31 09:00"),
    ("vergiss nicht, mich daran zu erinnern, morgen Milch zu kaufen", "Milch zu kaufen", "12-31 09:00"),
    ("Setze eine Erinnerung auf morgen um 9: Milch", "Milch", "12-31 09:00"),
    ('set a reminder "bins" for tomorrow', '"bins"', "12-31 09:00"),
    ("Set reminder for tomorrow 9am", "Reminder", "12-31 09:00"),
    ("Erinnere mich Fr 9 Uhr an die Miete", "Die Miete", "01-01 09:00"),
    ("The bins go out tonight. Can you remind me?", "The bins go out", "12-30 20:00"),
    ("Dentist on Friday, could you remind us?", "Dentist", "01-01 09:00"),
    ("Could you give me a nudge on Saturday at quarter to ten to ring the vet", "Ring the vet", "01-02 09:45"),
    ("Lass mich nicht vergessen, Oma anzurufen", "Oma anzurufen", "12-31 09:00"),
    ("erinner mich in ner halben stunde an die nudeln", "Die nudeln", "12-30 14:50"),
    ("erinnere mich an einem Dienstag an den Müll", "Den Müll", "01-05 09:00"),
    ("erinnere mich morgen an die Fahrt ab Bonn", "Die Fahrt ab Bonn", "12-31 09:00"),
    ("remind me on Friday to buy presents for Christmas", "Buy presents for Christmas", "01-01 09:00"),
    ("remind me tomorrow morning about money", "Money", "12-31 09:00"),
])  # fmt: skip
def test_read_with_certainty(sentence, text, when):
    got = _full(sentence)
    assert (got[0], got[1], got[5]) == (text, when, False)


@pytest.mark.parametrize(
    "sentence",
    [
        "Remind me of what happened on 3 May",
        "Schreib einen Text, um Tom morgen an das Treffen zu erinnern",
        "Erinnerst du mich noch an unser Gespräch?",
        "Kannst du mich erinnern, wann der Elternabend ist?",
        "add reminder support to the app",
        "I told you, remind me",
    ],
)
def test_no_request_after_all(sentence):
    assert read(sentence, NOW) is None


@pytest.mark.parametrize("said,when", [
    ("in 24 hours", "12-31 14:20"),
    ("in 36 hours", "01-01 02:20"),
    ("in 2 days and 3 hours", "01-01 17:20"),
    ("in 2 days", "01-01 09:00"),
    ("in a fortnight", "01-13 09:00"),
    ("in 2h", "12-30 16:20"),
    ("in 2 h", "12-30 16:20"),
    ("in 10min", "12-30 14:30"),
    ("in 30m", "12-30 14:50"),
    ("in 1h 30m", "12-30 15:50"),
    ("in forty minutes", "12-30 15:00"),
])  # fmt: skip
@pytest.mark.parametrize("request_", ["remind me {} to go", "erinnere mich {} an go"])
def test_time_from_now_goes_by_the_unit(request_, said, when):
    assert _full(request_.format(said))[:2] == ("Go", when)


@pytest.mark.parametrize(
    "sentence",
    [
        "remind me on the 1st and 15th to pay",
        "remind me every month on the 1st and 15th to pay",
        "remind me in 10 minutes and in 2 hours to check",
        "remind me in 10 minutes and in half an hour to check",
        "remind me tomorrow to check the pump runs every 2 months",
        "remind me to call on thursdya",
        "erinner mich morgn um 10 an den Zahnarzt",
        "remind me to buy presents before Christmas",
        "remind me after work to go",
    ],
)
def test_something_was_not_taken_so_it_is_checked(sentence):
    assert _draft(sentence).unsure


@pytest.mark.parametrize("sentence,text,when,repeat,every,weekdays", [
    ("Set a daily reminder at 9am", "Reminder", "12-31 09:00", "day", 1, ""),
    ("take the antibiotics at 9pm every night, can you remind me", "Take the antibiotics", "12-30 21:00", "day", 1, ""),
    ("Ich muss jeden Abend um 8 meine Tablette nehmen, erinnerst du mich?", "Ich muss meine Tablette nehmen", "12-30 20:00", "day", 1, ""),
    ("werktags um 6:45 Uhr bitte erinnern dass ich Brote schmieren muss", "Ich Brote schmieren muss", "12-31 06:45", "week", 1, WEEKDAYS),
    ("every 6 weeks on a Tuesday at 4:30 pm remind me to get my hair cut", "Get my hair cut", "01-05 16:30", "week", 6, "tue"),
])  # fmt: skip
def test_requests_that_were_missed(sentence, text, when, repeat, every, weekdays):
    assert _full(sentence) == (text, when, repeat, every, weekdays, False)


@pytest.mark.parametrize("sentence,text,when", [
    ("Am Freitag um 14 Uhr erinnern, dass Papa um 16 Uhr am Flughafen landet", "Papa um 16 Uhr am Flughafen landet", "01-01 14:00"),
    ("Meine Steuerunterlagen muss ich nächste Woche Mittwoch abgeben, erinnere mich bitte am Montag davor", "Meine Steuerunterlagen muss ich nächste Woche Mittwoch abgeben", "01-04 09:00"),
    ("The report is due Friday. Remind me on Thursday", "The report is due Friday", "12-31 09:00"),
])  # fmt: skip
def test_a_clause_the_request_and_a_schedule(sentence, text, when):
    got = _full(sentence)
    assert (got[0], got[1], got[5]) == (text, when, True)


@pytest.mark.parametrize(
    "sentence",
    [
        "remind me the day before mum's birthday on 12 March to buy a card",
        "remind me the day before the party on Saturday",
        "remind me shortly before the call at 4pm to prepare",
        "erinnere mich eine Stunde vor dem Termin um 15 Uhr loszufahren",
        "erinnere mich am Abend vor der Abreise am Freitag zu packen",
        "remind me before bed to take my tablets",
        "erinnere mich nach dem Essen zu spülen",
        "erinnere mich bis Freitag zu zahlen",
        "remind me on Friday to leave before the rush",
    ],
)
def test_a_time_that_stands_to_something_else_is_checked(sentence):
    assert _draft(sentence).unsure


def test_a_stray_ab_is_dropped_and_checked():
    d = _draft("erinnere mich jeden Tag ab Montag um 8 die Tablette zu nehmen")

    assert (d.text, d.repeat, d.unsure) == ("Die Tablette zu nehmen", "day", True)


@pytest.mark.parametrize(
    "sentence",
    [
        "Lass uns nicht vergessen, dass Oma Geburtstag hat",
        "Lass uns nicht vergessen, Oma anzurufen",
        "Lass mich nicht vergessen, dass Oma da ist",
        "Is the shop open tomorrow, can you remind me?",
        "Do we have milk, remind me tomorrow",
        "Is the shop open? Please remind me",
        "Ist der Laden morgen offen, erinnerst du mich?",
        "Hat der Laden morgen offen, bitte erinnern",
        "Set a daily reminder in cron, what is the syntax?",
        "Set a daily reminder on my iPhone, how?",
        "Give me a nudge if I'm wrong",
        "Am 8. Mai erinnern wir uns",
        "erinnere mich so 3 Stunden vorher",
        "I need a reminder email",
        "I want a reminder app",
        "reminder emails are annoying",
        "Ich möchte nicht jeden Tag daran erinnert werden",
        "Ich möchte erinnert werden",
        "Erinnerst du mich an unseren Urlaub?",
        "Ich brauche eine Erinnerung an den Müll",
    ],
)
def test_talk_of_reminding_is_no_request(sentence):
    assert read(sentence, NOW) is None


@pytest.mark.parametrize("sentence,unsure", [
    ("Lass mich nicht vergessen, Oma anzurufen", False),
    ("The shop is open tomorrow, can you remind me?", False),
    ("Zahnarzt am Freitag um 9, erinnerst du mich?", False),
    ("Dentist on Friday at 9, remind me?", True),
    ("Dentist on Friday, will you remind me?", True),
    ("Am 8. Mai erinnern an das Kriegsende", True),
])  # fmt: skip
def test_requests_that_may_be_talk_say_so(sentence, unsure):
    assert _draft(sentence).unsure is unsure


@pytest.mark.parametrize("sentence,text,day", [
    ("erinnere mich mi 14:00 zum Sport zu gehen", "Zum Sport zu gehen", "01-06"),
    ("erinnere mich do 9 Uhr anzurufen", "Anzurufen", "12-31"),
    ("erinnere mich do 7.1. anzurufen", "Anzurufen", "01-07"),
    ("erinnere mich mi 2 Flaschen zu kaufen", "Mi 2 Flaschen zu kaufen", "12-31"),
])  # fmt: skip
def test_german_short_days_that_are_also_words(sentence, text, day):
    got = _full(sentence)
    assert (got[0], got[1][:5]) == (text, day)


@pytest.mark.parametrize("sentence,text,when,repeat", [
    ("I need a reminder to call Sam on Friday", "Call Sam", "01-01 09:00", "none"),
    ("I want a daily reminder to stretch", "Stretch", "12-31 09:00", "day"),
    ("reminder tmrw 6am go for a run", "Go for a run", "12-31 06:00", "none"),
    ("reminder: call Sam tomorrow", "Call Sam", "12-31 09:00", "none"),
    ("Ich möchte morgen an die Miete erinnert werden", "Die Miete", "12-31 09:00", "none"),
    ("Ich will am 1. an die Miete erinnert werden", "Die Miete", "01-01 09:00", "none"),
    ("Erinnerst du mich morgen an den Müll", "Den Müll", "12-31 09:00", "none"),
    ("Erinnerst du mich daran, morgen den Müll rauszubringen?", "Den Müll rauszubringen", "12-31 09:00", "none"),
    ("Ich brauche morgen eine Erinnerung, den Müll rauszubringen", "Den Müll rauszubringen", "12-31 09:00", "none"),
    ("Ich brauche am Freitag um 9 eine Erinnerung an den Müll", "Den Müll", "01-01 09:00", "none"),
])  # fmt: skip
def test_further_request_forms(sentence, text, when, repeat):
    got = _full(sentence)
    assert (got[0], got[1], got[2], got[5]) == (text, when, repeat, False)


@pytest.mark.parametrize("sentence,when", [
    ("erinnere mich werktags um 6:45 ans Brot", "12-31 06:45"),
    ("erinnere mich um 6:45 ans Brot", "12-31 06:45"),
    ("erinnere mich um 8:30 abends ans Brot", "12-30 20:30"),
    ("erinnere mich um 6 ans Brot", "12-30 18:00"),
])  # fmt: skip
def test_a_german_clock_with_minutes_stays_as_written(sentence, when):
    assert _full(sentence)[1] == when


@pytest.mark.parametrize("days", ["every weekday", "every day"])
def test_an_english_early_clock_on_a_working_repeat_is_checked(days):
    assert _draft(f"remind me {days} at 6:45 to go").unsure
    assert not _draft(f"remind me {days} at 6:45am to go").unsure


# ── every few days, months and years (LUM-1203) ──────────────────────────────


# (sentence, text, date, time, repeat, every, unsure)
@pytest.mark.parametrize("sentence,text,day,at,repeat,every,unsure", [
    ("Remind me every other day at 8 to water the tomatoes", "Water the tomatoes", "12-31", "08:00", "day", 2, False),
    ("remind me every 3 days to go", "Go", "12-31", "09:00", "day", 3, False),
    ("remind me every second day at 9 to go", "Go", "12-31", "09:00", "day", 2, False),
    ("remind me every 2nd day to water", "Water", "12-31", "09:00", "day", 2, False),
    ("erinnere mich alle 3 Tage an die Blumen", "Die Blumen", "12-31", "09:00", "day", 3, False),
    ("erinnere mich jeden zweiten Tag an die Blumen", "Die Blumen", "12-31", "09:00", "day", 2, False),
    ("remind me every other morning to stretch", "Stretch", "12-31", "09:00", "day", 2, False),
    ("erinnere mich jeden zweiten Abend um 8 an die Tabletten", "Die Tabletten", "12-30", "20:00", "day", 2, False),
    ("remind me tomorrow at 9 every 3 days to water", "Water", "12-31", "09:00", "day", 3, False),
    ("remind me every 2nd week to water", "Water", "12-31", "09:00", "week", 2, False),
    ("remind me every 4th week to water", "Water", "12-31", "09:00", "week", 4, False),
    ("remind me every 3 months to check the filter", "Check the filter", "12-31", "09:00", "month", 3, True),
    ("remind me every other month to check the filter", "Check the filter", "12-31", "09:00", "month", 2, True),
    ("remind me every 3rd month to water", "Water", "12-31", "09:00", "month", 3, True),
    ("remind me quarterly to check the filter", "Check the filter", "12-31", "09:00", "month", 3, True),
    ("remind me every quarter to check the filter", "Check the filter", "12-31", "09:00", "month", 3, True),
    ("remind me every half year to see the dentist", "See the dentist", "12-31", "09:00", "month", 6, True),
    ("erinnere mich alle drei Monate an den Filter", "Den Filter", "12-31", "09:00", "month", 3, True),
    ("erinnere mich jeden zweiten Monat an den Filter", "Den Filter", "12-31", "09:00", "month", 2, True),
    ("erinnere mich vierteljährlich an den Filter", "Den Filter", "12-31", "09:00", "month", 3, True),
    ("erinnere mich halbjährlich an den Zahnarzt", "Den Zahnarzt", "12-31", "09:00", "month", 6, True),
    ("erinnere mich jedes halbe Jahr an den Zahnarzt", "Den Zahnarzt", "12-31", "09:00", "month", 6, True),
    ("remind me once every 3 months to flip the mattress", "Flip the mattress", "12-31", "09:00", "month", 3, True),
    ("remind me every 3 months on the 1st to change the filter", "Change the filter", "01-01", "09:00", "month", 3, False),
    ("remind me on the 1st of every third month to change the filter", "Change the filter", "01-01", "09:00", "month", 3, False),
    ("remind me on the 15th every 3 months to pay", "Pay", "01-15", "09:00", "month", 3, False),
    ("Erinnere mich alle drei Monate am 1. an den Filter", "Den Filter", "01-01", "09:00", "month", 3, False),
    ("erinnere mich am 1. jedes dritten Monats an den Filter", "Den Filter", "01-01", "09:00", "month", 3, False),
    ("remind me at 9 every 3 months to pay the rent", "Pay the rent", "12-31", "09:00", "month", 3, True),
    ("remind me every 2 years to renew the passport", "Renew the passport", "12-31", "09:00", "year", 2, True),
    ("remind me every 4th year to water", "Water", "12-31", "09:00", "year", 4, True),
    ("remind me every other year on 12 May to renew the passport", "Renew the passport", "05-12", "09:00", "year", 2, False),
    ("erinnere mich alle zwei Jahre an den Pass", "Den Pass", "12-31", "09:00", "year", 2, True),
    ("erinnere mich jedes zweite Jahr am 12. Mai an den Pass", "Den Pass", "05-12", "09:00", "year", 2, False),
    # Something does not go with the rhythm: the words stay, or the draft is checked.
    ("remind me every 3 months check the gutters on weekends", "Check the gutters on weekends", "12-31", "09:00", "month", 3, True),
    ("remind me to check the gutters on weekends every 3 months", "Check the gutters on weekends", "12-31", "09:00", "month", 3, True),
    ("remind me every 2 days on weekdays to go", "On weekdays to go", "12-31", "09:00", "day", 2, True),
    ("remind me every 2 days to take the daily pill", "Take the daily pill", "12-31", "09:00", "day", 2, True),
    ("remind me every 3 months on Monday to go", "Go", "01-04", "09:00", "month", 3, True),
    ("remind me on Friday every 2 days to go", "Go", "01-01", "09:00", "day", 2, True),
    ("remind me tomorrow to check the pump runs every 2 months", "Check the pump runs", "12-31", "09:00", "month", 2, True),
    # The rhythm stands before "remind me".
    ("Alle 6 Monate soll ich die Filter wechseln, erinnere mich ab dem 1. Februar", "Alle 6 Monate soll ich die Filter wechseln", "02-01", "09:00", "month", 6, True),
    ("Every 3 months change the filter, remind me on Monday", "Every 3 months change the filter", "01-04", "09:00", "month", 3, True),
    ("Every 2 days water the plants, remind me at 9", "Every 2 days water the plants", "12-31", "09:00", "day", 2, True),
])  # fmt: skip
def test_every_few_days_months_and_years(sentence, text, day, at, repeat, every, unsure):
    d = _draft(sentence)

    assert (d.text, f"{d.date:%m-%d}", f"{d.time:%H:%M}") == (text, day, at)
    assert (d.repeat, d.every, d.unsure) == (repeat, every, unsure)


@pytest.mark.parametrize("sentence", [
    "remind me every quarter past 9 to drink",
    "remind me every quarter to 9 to drink",
    "remind me every quarter after nine to drink",
])  # fmt: skip
def test_a_quarter_beside_an_hour_is_no_three_months(sentence):
    d = _draft(sentence)
    assert d.repeat == "none" and d.unsure


@pytest.mark.parametrize("sentence", [
    "remind me every 15th to pay",
    "remind me every 15th day of the month to pay",
])  # fmt: skip
def test_a_numbered_day_of_the_month_is_still_a_date(sentence):
    d = _draft(sentence)
    assert (d.repeat, d.every, d.date.day) == ("month", 1, 15)


def test_a_rhythm_that_names_a_thing_stays_in_the_text():
    d = _draft("remind me to read about the every 3 weeks meeting")
    assert (d.text, d.repeat, d.unsure) == ("Read about the every 3 weeks meeting", "none", True)


# (sentence, text, date, time, repeat, every, unsure)
@pytest.mark.parametrize("sentence,text,day,at,repeat,every,unsure", [
    # A date in numbers or with a month's name after the rhythm is one date.
    ("Erinnere mich alle 6 Monate am 1.4. an den Reifenwechsel", "Den Reifenwechsel", "2027-04-01", "09:00", "month", 6, False),
    ("remind me every 6 months on 15/3 at 9am to change the filter", "Change the filter", "2027-03-15", "09:00", "month", 6, False),
    ("remind me every 3 months on 1 March to change the filter", "Change the filter", "2027-03-01", "09:00", "month", 3, False),
    ("Erinnere mich alle 3 Monate am 1. März an den Filter", "Den Filter", "2027-03-01", "09:00", "month", 3, False),
    ("Erinnere mich jeden Monat am 1.2. an die Miete", "Die Miete", "2027-02-01", "09:00", "month", 1, False),
    # A rhythm inside the text is checked.
    ("remind me on the 1st of every month to check the filter is changed every 3 months", "Check the filter is changed", "2027-01-01", "09:00", "month", 3, True),
    ("remind me on the 5th to tell mum the rent rises every 6 months", "Tell mum the rent rises", "2027-01-05", "09:00", "month", 6, True),
    ("Erinnere mich am 1. daran, dass der Filter alle 3 Monate gewechselt wird", "Der Filter gewechselt wird", "2027-01-01", "09:00", "month", 3, True),
    ("remind me in 2 hours to tell mum she needs the drops every 2 days", "Tell mum she needs the drops", "2026-12-30", "16:20", "day", 2, True),
    # A number after "at" or "um" is a time, not a day of the month.
    ("remind me at 9 every month to pay", "Pay", "2026-12-31", "09:00", "month", 1, False),
    ("remind me at 9:30 every month to pay rent", "Pay rent", "2026-12-31", "09:30", "month", 1, False),
    ("remind me at 9.30 every month to pay rent", "Pay rent", "2026-12-31", "09:30", "month", 1, False),
    ("remind me at half past 9 every month to pay", "Pay", "2026-12-31", "09:30", "month", 1, False),
    ("remind me at 9 monthly to pay", "Pay", "2026-12-31", "09:00", "month", 1, False),
    ("erinnere mich um 9 jedes Monats an die Miete", "Die Miete", "2026-12-31", "09:00", "month", 1, False),
    ("remind me at 5 every month to pay", "Pay", "2026-12-30", "17:00", "month", 1, True),
    # A start said first.
    ("Starting tomorrow, remind me every 4 days to feed the starter", "Feed the starter", "2026-12-31", "09:00", "day", 4, True),
    ("Ab morgen erinnere mich alle 3 Tage an die Blumen", "Die Blumen", "2026-12-31", "09:00", "day", 3, True),
    ("Starting Monday, remind me at 9 to take the pills", "Take the pills", "2027-01-04", "09:00", "none", 1, True),
    ("Ab Montag erinnere mich um 9 an die Tabletten", "Die Tabletten", "2027-01-04", "09:00", "none", 1, True),
    # A month's name before "?".
    ("Can you remind me to call Tom on 5 May?", "Call Tom", "2027-05-05", "09:00", "none", 1, False),
    # "starting" belongs to the day.
    ("remind me to change the filter starting 1 March every 6 months", "Change the filter", "2027-03-01", "09:00", "month", 6, False),
    # A year with no month.
    ("remind me every 2 years on the 5th to renew the passport", "Renew the passport", "2027-01-05", "09:00", "year", 2, True),
    ("remind me to check the engine is starting tomorrow every 3 days", "Check the engine is starting", "2026-12-31", "09:00", "day", 3, False),
    # Three sentences that were missed. "From" is not read, so the second is checked as before.
    ("Can you remind me to change the water filter every 6 months starting 1 March?", "Change the water filter", "2027-03-01", "09:00", "month", 6, False),
    ("Remind me to worm the dog every quarter from 10 January at 5pm", "Worm the dog from 10 January", "2026-12-30", "17:00", "month", 3, True),
    ("starting tomorrow, remind me every 4 days at 7am to feed the sourdough starter", "Feed the sourdough starter", "2026-12-31", "07:00", "day", 4, True),
])  # fmt: skip
def test_rhythms_after_review(sentence, text, day, at, repeat, every, unsure):
    d = _draft(sentence)

    assert (d.text, f"{d.date}", f"{d.time:%H:%M}") == (text, day, at)
    assert (d.repeat, d.every, d.unsure) == (repeat, every, unsure)


@pytest.mark.parametrize("sentence", [
    "remind me every 3 months on the first Monday to check the alarms",
    "Erinnere mich alle 3 Monate am ersten Montag an den Rauchmelder",
])  # fmt: skip
def test_the_first_monday_of_every_few_months_is_refused(sentence):
    assert read(sentence, NOW).kind == "unsupported"


def test_a_time_from_now_with_a_rhythm_is_checked():
    d = _draft("remind me in 2 hours to tell mum she needs the drops every 2 weeks")
    assert d.unsure
