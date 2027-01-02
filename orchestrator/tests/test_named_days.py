# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The days a line of the brief names, and whether its source names them (LUM-1201)."""

from __future__ import annotations

from datetime import date

import pytest
from models.agent import AgentSource
from services.named_days import Named
from services.named_days import read_days
from services.named_days import unsupported

# A Tuesday.
TODAY = date(2027, 8, 10)
STATEMENT = (
    "Council tax statement, issued 12 March 2027, for 9 Orchard Row. The yearly charge is "
    "collected by direct debit in ten instalments on the first day of each month from April to "
    "January. You do not need to do anything."
)


@pytest.mark.parametrize(
    "text, dates, weekdays, ahead",
    [
        ("Pay on 3 May 2028", (date(2028, 5, 3),), (), ()),
        ("bis 03.05.2028", (date(2028, 5, 3),), (), ()),
        ("on 28 December and December 29", ((12, 28), (12, 29)), (), ()),
        ("the 28th of December", ((12, 28),), (), ()),
        ("28 december", ((12, 28),), (), ()),
        ("am 28. März, bis 28.12.", ((3, 28), (12, 28)), (), ()),
        ("Due on the 28th.", ((None, 28),), (), ()),
        ("by the 28th of the month", ((None, 28),), (), ()),
        ("Fällig am 28. und bis zum 29.", ((None, 28), (None, 29)), (), ()),
        ("zum 28.", ((None, 28),), (), ()),
        ("MONDAY, Freitag morgen, Dienstagabend, Sonnabend", (), (0, 4, 1, 5), ()),
        ("on Fri, by Sat and am Fr. da", (), (4, 5, 4), ()),
        ("Fri 13 August", ((8, 13),), (4,), ()),
        ("tomorrow, übermorgen", (), (), (2, 1)),
        ("The day after tomorrow", (), (), (2,)),
        ("Morgen zum Arzt", (), (), (1,)),
        ("in 3 days, in zwei Tagen, in seven days", (), (), (3, 2, 7)),
    ],
)
def test_reading(text, dates, weekdays, ahead):
    assert read_days(text) == Named(dates, weekdays, ahead)


@pytest.mark.parametrize(
    "text",
    [
        "Open 24/7",
        "Add 1/2 cup",
        "Meet at 9.30.",
        "Sag guten Morgen",
        "heute Morgen, jeden Morgen, am Morgen",
        "Sonnenschein",
        "the 80th birthday",
        "on the 2nd floor",
        "Pay the 2nd instalment",
        "Er wohnt am 3. Stock",
        "you may 2",
        "So we sat in the sun. Do it.",
        "Today: sign the form, tonight or heute",
    ],
)
def test_no_day(text):
    assert read_days(text) == Named((), (), ())


def _source(kind="document", *, title="t", when="", text="", day=None, passage="", created=None):
    return AgentSource(
        "s1", kind, "1", title, when, text, day=day, passage=passage, created=created
    )


EVENT = _source("event", when="Wednesday 11 August 2027, 08:40", day=date(2027, 8, 11))
BILL = _source(passage="Please pay by 13 August 2027.")
# Written the day before, a Monday.
NOTE = _source(
    "note",
    when="Monday 9 August 2027",
    text="Bins go out Thursday. Call her tomorrow.",
)


@pytest.mark.parametrize(
    "line, source",
    [
        ("Physio tomorrow", EVENT),
        ("Physio on Wednesday", EVENT),
        ("Physio on 11 August", EVENT),
        ("Physio am 11.8.", EVENT),
        ("Physio Wednesday, August 11", EVENT),
        ("Pay the bill by Friday the 13th", BILL),
        ("Pay by 13 August", BILL),
        ("Bins on Thursday", NOTE),
        ("Call her on Tuesday", NOTE),
        ("Call her today", NOTE),
        ("Today: sign the form", _source()),
        ("Form due today", _source(passage="Return by 10 August 2027.")),
        ("Ring due today", _source("note")),
        ("Nothing named here", _source()),
    ],
)
def test_supported(line, source):
    assert not unsupported(line, source, TODAY)


@pytest.mark.parametrize(
    "line, source",
    [
        ("Charge due tomorrow", _source(text=STATEMENT)),
        ("Charge due on Friday", _source(text=STATEMENT)),
        ("Charge due on 13 August", _source(text=STATEMENT)),
        ("Charge due on the 13th.", _source(text=STATEMENT)),
        ("Ratenzahlung in 3 Tagen", _source(text=STATEMENT)),
        ("Physio Wednesday 12 August", EVENT),
        ("Physio Thursday, 11 August", EVENT),
        ("Pay by 11 August", BILL),
        ("Form due today", _source()),
        ("Formular heute fällig", _source()),
        ("Call her on 13 August", NOTE),
        # A document has no day of writing to count from.
        ("Call tomorrow", _source(text="Ring us tomorrow.")),
    ],
)
def test_not_supported(line, source):
    assert unsupported(line, source, TODAY)


@pytest.mark.parametrize(
    "line",
    [
        "Am 28. wird die Rate eingezogen",
        "Die Rate wird am 28. abgebucht",
        "Bis zum 28. zahlen",
        "ab dem 28. gilt das",
        "den 28. zahlen",
        "The charge on the 28th is taken automatically",
        "By the 28th you must pay",
        "Due the 28th by noon",
        "Due 28th",
    ],
)
def test_a_day_alone_before_a_word(line):
    assert read_days(line).dates == ((None, 28),)


@pytest.mark.parametrize(
    "line",
    [
        "The 1st and 2nd forms are missing",
        "The 2nd of 3 vaccinations",
        "Zum 3. und letzten Mal",
        "on the 2nd floor",
        "Only 2 may attend",
        "Children under 12 may ride free",
        "Am nächsten Morgen, jeden zweiten Morgen",
        "Kapitel 3.2. lesen",
        "Open on 24/7, cut by 1/2, rise by 2.5",
    ],
)
def test_words_that_are_no_day(line):
    assert read_days(line) == Named((), (), ())


@pytest.mark.parametrize(
    "line, weekdays",
    [
        ("So Monday is the last day", (0,)),
        ("Homework: Do Monday's sheet", (0,)),
    ],
)
def test_so_and_do_are_words(line, weekdays):
    assert read_days(line).weekdays == weekdays


def test_a_number_after_a_time_is_no_day():
    assert read_days("Meeting at 08:30 December 28").dates == ((12, 28),)


# The Friday of the review's examples.
FRIDAY = date(2026, 12, 25)


@pytest.mark.parametrize(
    "line",
    [
        "Due Mon",
        "Fällig Mo.",
        "Due FRI",
        "due on fri",
        "Fällig 28.12",
        "Due on 28/12",
        "On december 28 pay",
        "Due within 3 days",
        "Due in a week",
        "Due in 2 weeks",
        "Fällig heute",
        "Heute ist die Rate fällig",
        "Payment is due by today",
    ],
)
def test_a_document_without_a_day_supports_none(line):
    assert unsupported(line, _source(), FRIDAY)


@pytest.mark.parametrize("line", ["Dentist today at 15:30", "Zahnarzt heute um 15:30"])
def test_today_is_checked_for_an_appointment(line):
    tomorrow = _source("event", day=date(2026, 12, 26))
    assert unsupported(line, tomorrow, FRIDAY)
    assert not unsupported(line, _source("event", day=FRIDAY), FRIDAY)


@pytest.mark.parametrize(
    "line, said",
    [
        ("Camp starts on 28 December", "Camp 28-30 December"),
        ("Camp on 29 December", "Camp December 28-30"),
        ("Ferienlager ab 28.12.", "vom 28. bis 30.12."),
        ("Ferienlager am 29.12.", "vom 28.12. bis 30.12."),
        ("Return by 28 December", "by 28/12"),
        ("Bis 28.12. abgeben", "Abgabe bis 28.12"),
        ("Due on the 28th", "Rent due 28th"),
        ("Fee due on 1 January", "the first of January"),
        ("Training on Tuesday", "Training Tue 18:00"),
        ("Müll am Dienstag", "Müll Di"),
        ("Open on Wednesday", "Open Monday to Friday"),
        ("Open on Wednesday", "Mon-Fri"),
        ("Offen am Mittwoch", "Mo-Fr"),
        ("Results in 10 days", "Results in 10 days"),
    ],
)
def test_a_source_is_read_generously(line, said):
    assert not unsupported(line, _source(text=said), FRIDAY)


@pytest.mark.parametrize("said", ["Do not pay.", "So we wait.", "Fr. Weber rings.", "24/7"])
def test_a_source_word_is_still_no_day(said):
    assert read_days(said, source=True) == Named((), (), ())


def test_the_days_between_of_a_long_appointment():
    camp = _source("event", when="Monday 28 December 2026 to Wednesday 30 December 2026")
    assert not unsupported("Camp on 29 December", camp, FRIDAY)


@pytest.mark.parametrize(
    "line",
    ["Due 27 December 2026", "Due 1 Auguſt", "Due 2 Aprıl", "Due in ſeven days"],
)
def test_an_odd_letter_never_raises(line):
    odd = _source(passage="Printed 1 Auguſt, 2 Aprıl, in ſeven days. 1 Auguſt-3 Auguſt.")
    # An unreadable date is no date, in the line and in the source.
    assert unsupported(line, odd, FRIDAY) is (line == "Due 27 December 2026")


def test_a_bare_weekday_is_one_of_the_week_ahead():
    issued = _source(text="Issued 23 December 2026")  # last Wednesday
    assert unsupported("Charge due Wednesday", issued, FRIDAY)
    assert not unsupported("Charge due Wednesday", _source(text="Open Wednesday"), FRIDAY)


def test_a_weekday_beside_a_date_may_be_the_sources_own():
    bins = _source(text="Pay by 13 August 2027. Bins go out Monday.")
    assert not unsupported("Pay by 13 August, bins Monday", bins, TODAY)


def test_without_a_year_a_year_each_way_and_a_day_alone_31_days():
    old = _source(text="Signed 28 December 2025")
    assert not unsupported("Signed on 28 December", old, FRIDAY)
    assert unsupported("Due on the 23rd.", _source(passage="Due 23 February 2027"), FRIDAY)


def test_a_note_counts_from_the_day_it_was_written_or_changed():
    note = _source(
        "note", when="Friday 13 August 2027", text="Call tomorrow", created=date(2027, 8, 9)
    )
    assert not unsupported("Call on 10 August", note, TODAY)
    assert not unsupported("Call on 14 August", note, TODAY)
    assert unsupported("Call on 9 August", note, TODAY)  # not for the day itself


def test_the_day_and_the_title_of_a_source_count():
    assert not unsupported("Pay on 13 August", _source(day=date(2027, 8, 13)), TODAY)
    assert not unsupported("Pay on 13 August", _source(title="Bill 13 August 2027"), TODAY)


def test_a_suggestions_note_is_read_apart_from_its_title():
    assert not unsupported("Book room 12", _source(), TODAY, note="May need a key")
    assert unsupported("Pay", _source(), TODAY, note="Due on Monday")


# ── a source with a regular rule gives no day ──

# A Thursday; the 28th of December 2026 is a Monday.
THURSDAY = date(2026, 12, 24)


@pytest.mark.parametrize(
    "rule",
    [
        "every Friday",
        "every second Friday",
        "every other Friday",
        "every first Friday",
        "every 2nd Friday",
        "every last Friday of the month",
        "each Friday evening",
        "on alternate Fridays",
        "on alternate Friday",
        "each of these weeks",
        "every 3rd",
        "Fridays",
        "freitagabends",
        "jeden Freitag",
        "jeden Di",
        "alle zwei Wochen",
        "14-tägig",
        "vierzehntägig",
        "zweiwöchentlich",
        "biweekly",
        "weekly",
        "fortnightly",
        "monthly",
        "quarterly",
        "yearly",
        "monatlich",
        "vierteljährlich",
        "jährlich",
        "every 3 weeks",
        "every second day",
        "every working day of the month",
        "on the first day of each month",
        "am 1. jeden Monats",
        "$38.90 a month",
        "per month",
        "im Monat",
        "pro Monat",
    ],
)
@pytest.mark.parametrize("kind", ["note", "document"])
def test_a_source_with_a_rule_gives_no_day(rule, kind):
    source = _source(kind, passage=f"Recycling {rule}.", created=THURSDAY)
    for line in (
        "Recycling today",
        "Recycling tonight",
        "Recycling this morning",
        "Recycling this afternoon",
        "Recycling this evening",
        "Recycling now",
        "Recycling heute",
        "Recycling jetzt",
        "Recycling is due",
        "Recycling ist fällig",
        "Recycling tomorrow",
        "Recycling in 2 days",
        "Recycling on Friday",
        "Recycling on 25 December",
        "Recycling on the 28th.",
        f"Recycling today, {rule}",
        f"Recycling is due, {rule} on 29 December",
    ):
        assert unsupported(line, source, THURSDAY), line
    assert not unsupported(f"Recycling {rule}", source, THURSDAY)
    assert not unsupported("Put out the recycling", source, THURSDAY)


@pytest.mark.parametrize(
    "line, said",
    [
        ("Bins every second Friday", "Bins every second Friday"),
        ("Bins every second Friday", "Tonne alle zwei Wochen freitags"),
        ("The rent goes out monthly", "Rent monthly on the 1st"),
        ("Rent on the 1st of each month", "Collected on the first day of each month"),
        ("Results in 10 days, sent weekly", "Weekly: results in 10 days"),
    ],
)
def test_a_line_may_repeat_the_rule(line, said):
    # Distances are no part of a rule: they are never repeated from such a source.
    assert unsupported(line, _source(text=said), THURSDAY) is ("10 days" in line)


@pytest.mark.parametrize(
    "line",
    [
        "Bins every Monday",
        "Bins every Friday, next on Tuesday",
        "Rent on the 5th of every month",
        "Bins every Friday, also 29 December",
    ],
)
def test_a_line_with_a_rule_names_no_other_day(line):
    assert unsupported(line, _source(text="Bins every Friday."), THURSDAY)


@pytest.mark.parametrize("where", ["title", "text", "passage"])
def test_a_rule_counts_wherever_the_source_has_it(where):
    source = _source(**{where: "Bins go out every\nFriday"})
    assert unsupported("Bins on Friday", source, THURSDAY)


@pytest.mark.parametrize(
    "said",
    [
        "Each child gets a card",
        "Wie immer",
        "Every one of us is asked to bring a cake on the day",
        "Alle sind eingeladen",
        "Do the sheet",
    ],
)
def test_words_that_are_no_rule(said):
    source = _source("note", text=f"Monday. {said}.", created=THURSDAY)
    assert not unsupported("Bring it on Monday", source, THURSDAY)


@pytest.mark.parametrize("kind", ["note", "document"])
@pytest.mark.parametrize("dated", ["own day", "in the text"])
def test_a_full_date_beside_a_rule_still_counts(kind, dated):
    if dated == "own day":
        source = _source(kind, passage="Billed monthly.", day=date(2026, 12, 29))
    else:
        passage = "Broadband, billed monthly. Please pay 58 dollars by 29 December 2026."
        source = _source(kind, passage=passage)
    for line in ("Broadband due 29 December", "Broadband due on Tuesday"):
        assert not unsupported(line, source, THURSDAY), line
    assert not unsupported("Broadband due tomorrow", source, date(2026, 12, 28))
    assert not unsupported("Broadband due today", source, date(2026, 12, 29))
    assert unsupported("Broadband due today", source, date(2026, 12, 28))
    assert unsupported("Broadband due on Wednesday", source, THURSDAY)
    assert unsupported("Broadband due", source, date(2026, 12, 28))
    assert not unsupported("Broadband", source, THURSDAY, note="Due 29 December")


def test_an_appointment_with_a_rule_in_its_title_is_checked_as_before():
    event = _source("event", title="Weekly training", day=date(2026, 12, 25))
    assert not unsupported("Training tomorrow", event, THURSDAY)
    assert not unsupported("Training on Friday", event, THURSDAY)
    camp = _source(
        "event",
        title="Weekly camp",
        when="Monday 28 December 2026 to Wednesday 30 December 2026",
    )
    assert not unsupported("Camp on 29 December", camp, THURSDAY)


@pytest.mark.parametrize(
    "line, said, today",
    [
        (
            "Council tax payment is due tomorrow, Wednesday 11 August.",
            "The yearly charge is collected by direct debit in ten instalments on the first "
            "day of each month from April to January.",
            date(2027, 8, 10),
        ),
        (
            "Mortgage payment of $812.40 is automatically withdrawn today.",
            "Your payment of 812.40 dollars is withdrawn from your chequing account every "
            "second Friday by pre-authorized debit.",
            date(2028, 5, 11),
        ),
        (
            "A monthly water heater rental charge of $38.90 is due.",
            "The rental charge of 38.90 dollars a month appears on your gas bill.",
            date(2028, 5, 11),
        ),
    ],
)
def test_the_faulty_lines_of_the_second_and_third_measurement(line, said, today):
    assert unsupported(line, _source(passage=said), today)


# ── the second review of the built check ──

# A Saturday.
SATURDAY = date(2026, 12, 26)


@pytest.mark.parametrize(
    "said, line",
    [
        ("Rent goes out on the 1st of the month", "Rent is due today"),
        ("Rent goes out on the 1st of the month", "Rent goes out today"),
        ("Rent goes out on the 1st of the month", "Rent is due"),
        ("Rent goes out on the\n1st of the month", "Rent is due today"),
        ("Miete am 1. des Monats überweisen", "Heute Miete überweisen"),
        ("Miete am 1. des Monats überweisen", "Miete ist fällig"),
        ("Rent at the end of the month", "Rent is due"),
        ("Miete zum Monatsende", "Heute Miete überweisen"),
        ("Bins once a week, Tuesday", "Bins go out today"),
        ("Bins once a week, Tuesday", "Put the bins out tonight"),
        ("Tonne einmal pro Woche, Dienstag", "Heute Tonne rausstellen"),
        ("Tonne einmal die Woche, Dienstag", "Heute Tonne rausstellen"),
        ("Cleaner comes first Friday of the month", "Cleaner comes today"),
        ("Gym $15 a week", "Gym fee is due today"),
        ("The premium is $640 a year", "Premium is due"),
        ("Service every six to eight weeks", "Service today"),
    ],
)
@pytest.mark.parametrize("kind", ["note", "document"])
def test_a_common_rule_gives_no_today(said, line, kind):
    assert unsupported(line, _source(kind, text=said, created=SATURDAY), SATURDAY)


@pytest.mark.parametrize(
    "said, line",
    [
        ("Rent goes out on the 1st of the month", "Rent is due on 1 January"),
        ("Rent goes out on the 1st of the month", "Rent is due on the 1st of the month"),
        ("Miete am 1. des Monats überweisen", "Miete ist am 1. Januar fällig"),
    ],
)
def test_a_day_of_the_month_is_known(said, line):
    assert not unsupported(line, _source("note", text=said), SATURDAY)


@pytest.mark.parametrize("line", ["Rent is due today", "Rent goes out today"])
def test_on_the_day_of_the_month_it_is_today(line):
    said = _source("note", text="Rent goes out on the 1st of the month")
    assert not unsupported(line, said, date(2027, 1, 1))


@pytest.mark.parametrize(
    "said, line",
    [
        ("Alle Kinder bis Dienstag anmelden", "Kinder bis Dienstag anmelden"),
        ("Alle Unterlagen bis Montag abgeben", "Unterlagen bis Montag abgeben"),
        ("Reply within a month. Bring it Monday.", "Reply on Monday"),
        ("Dentist in a month. Buy bread tomorrow", "Buy bread tomorrow"),
        ("Abschlag im Monat Dezember. Montag anrufen.", "Montag anrufen"),
        ("Antibiotics every day until 30 December 2026", "Take the antibiotics today"),
        ("Antibiotika jeden Tag bis 30.12.2026", "Heute Antibiotika nehmen"),
    ],
)
def test_ordinary_words_are_no_rule(said, line):
    assert not unsupported(line, _source("note", text=said, created=SATURDAY), SATURDAY)


@pytest.mark.parametrize(
    "passage, line",
    [
        (
            "26 December 2026. Your monthly statement. Please pay $214.30 by 29 December.",
            "Pay $214.30 by 29 December",
        ),
        ("Ihr monatlicher Abschlag. Bitte zahlen Sie bis 29.12.", "Abschlag bis 29.12. zahlen"),
        ("Abschlag im Monat Dezember, fällig am 29.12.", "Abschlag ist am 29.12. fällig"),
    ],
)
def test_a_day_with_its_month_counts_beside_a_rule(passage, line):
    assert not unsupported(line, _source(passage=passage), SATURDAY)


def test_a_period_beside_a_rule_supports_only_its_ends():
    period = _source(passage="Billed monthly, 1 December to 31 December.")
    assert unsupported("Pay by 29 December", period, SATURDAY)
