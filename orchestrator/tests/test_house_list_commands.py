# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Which messages are "put … on the list" commands, and which are not (LUM-1198)."""

from __future__ import annotations

import time

import pytest
from services.house import list_commands
from services.house.list_commands import Command


def c(name, *items):
    return Command(tuple(items), name)


@pytest.mark.parametrize(
    "message,expected",
    [
        ("put milk on the shopping list", c("shopping", "milk")),
        ("Put milk on the shopping list.", c("shopping", "milk")),
        ("add milk to the shopping list", c("shopping", "milk")),
        ("add milk to shopping list", c("shopping", "milk")),
        ("write stamps onto our to-do list", c("to-do", "stamps")),
        ("stick batteries on my shopping list!", c("shopping", "batteries")),
        ("add call mum to the to do list", c("to-do", "call mum")),
        ("please add some milk to the shopping list", c("shopping", "milk")),
        ("add also oat milk to the grocery list, please", c("grocery", "oat milk")),
        ("Lumogis, put eggs on the shopping list", c("shopping", "eggs")),
        ("hey Lumogis put eggs on the shopping list", c("shopping", "eggs")),
        ("can you add milk to the shopping list?", c("shopping", "milk")),
        ("Could you please put milk on the shopping list", c("shopping", "milk")),
        ("would you add milk to our shopping list", c("shopping", "milk")),
        ("add to the shopping list: milk, eggs", c("shopping", "milk", "eggs")),
        ("add milk, eggs, and bread to the shopping list", c("shopping", "milk", "eggs", "bread")),
        ("add milk, eggs and bread to the shopping list", c("shopping", "milk", "eggs", "bread")),
        ("add milk; eggs to the shopping list", c("shopping", "milk", "eggs")),
        ("add milk and eggs to the shopping list", c("shopping", "milk and eggs")),
        ("put milk on the garage jobs list", c("garage jobs", "milk")),
        ("add Anna to the guest list", c("guest", "Anna")),
        ("setz Milch auf die Einkaufsliste", c("Einkaufsliste", "Milch")),
        ("Setze bitte noch Milch auf die Einkaufsliste", c("Einkaufsliste", "Milch")),
        ("schreib uns noch Eier auf den Einkaufszettel", c("Einkaufszettel", "Eier")),
        ("pack mal Butter auf unsere Einkaufsliste", c("Einkaufsliste", "Butter")),
        ("setz Milch auf Einkaufsliste", c("Einkaufsliste", "Milch")),
        ("tu 1,5 Liter Milch auf die Einkaufsliste", c("Einkaufsliste", "1,5 Liter Milch")),
        (
            "mach Brot, Eier und Käse auf die Einkaufsliste",
            c("Einkaufsliste", "Brot", "Eier", "Käse"),
        ),
        ("füge Zucker zur Einkaufsliste hinzu", c("Einkaufsliste", "Zucker")),
        ("füg Mehl zu unserer Einkaufsliste hinzu", c("Einkaufsliste", "Mehl")),
        ("füge Hefe zum Einkaufszettel hinzu", c("Einkaufszettel", "Hefe")),
        ("Kannst du Milch auf die Einkaufsliste tun?", c("Einkaufsliste", "Milch")),
        ("kannst du Salz auf die Einkaufsliste setzen?", c("Einkaufsliste", "Salz")),
        ("Kannst du bitte Salz auf die To-do-Liste schreiben", c("To-do-Liste", "Salz")),
        # filler words go from both ends of every item
        ("add milk, please, to the shopping list", c("shopping", "milk")),
        ("add milk please to the shopping list", c("shopping", "milk")),
        ("add milk too, also eggs please to the shopping list", c("shopping", "milk", "eggs")),
        ("add milk and eggs, please, to the shopping list", c("shopping", "milk and eggs")),
        (
            "add milk, eggs and bread, too, to the shopping list",
            c("shopping", "milk", "eggs", "bread"),
        ),
        (
            "add milk, eggs, and also bread to the shopping list",
            c("shopping", "milk", "eggs", "bread"),
        ),
        ("setz Milch auch noch mit auf die Einkaufsliste", c("Einkaufsliste", "Milch")),
        # "hinzufügen" when the message asked
        ("Kannst du Milch zur Einkaufsliste hinzufügen?", c("Einkaufsliste", "Milch")),
        ("kannst du Eier zu unserem Einkaufszettel hinzufuegen", c("Einkaufszettel", "Eier")),
        # one leading article goes
        ("add the milk to the shopping list", c("shopping", "milk")),
        ("setz das Brot auf die Einkaufsliste", c("Einkaufsliste", "Brot")),
        ("setz den Käse auf die Einkaufsliste", c("Einkaufsliste", "Käse")),
        ("add the to the shopping list", c("shopping", "the")),
    ],
)
def test_a_command_gives_the_exact_items_and_list(message, expected):
    assert list_commands.parse(message) == expected


@pytest.mark.parametrize(
    "message",
    [
        "add it to the shopping list",
        "add these to the shopping list",
        "add them to the shopping list",
        "add everything to the shopping list",
        "add these ingredients to the shopping list",
        "add the ingredients for lasagne to the shopping list",
        "put the rest on the shopping list",
        "put milk on the shopping list and eggs on the to-do list",
        "setz das auf die Liste",
        "setz das auf die Einkaufsliste",
        "setz die Zutaten auf die Einkaufsliste",
        "setz alles auf die Einkaufsliste",
        "setz den Rest auf die Einkaufsliste",
        "setz das alles auf die Einkaufsliste",
        "setz das da auf die Einkaufsliste",
        "setz das hier auf die Einkaufsliste",
        "setz die da auf die Einkaufsliste",
        "setz beides auf die Einkaufsliste",
        "setz was fehlt auf die Einkaufsliste",
        "setz Zutaten auf die Einkaufsliste",
        "add both to the shopping list",
        "add what we need to the shopping list",
        "add your suggestions to the shopping list",
        "add ingredients for lasagne to the shopping list",
        "add the above to the shopping list",
        "add the missing ones to the shopping list",
        "add two of them to the shopping list",
        "add milk and these to the shopping list",
        "add milk and the rest to the shopping list",
        "setz Milch und das alles auf die Einkaufsliste",
        "add please to the shopping list",
        "Milch zur Einkaufsliste hinzufügen",
        "can you write me a shopping list for lasagne?",
        "add a column to the list",
        "add it to the list",
        "add milk to the list",
        "add milk to our list",
        "setz Milch auf die Liste",
        "schreib Milch auf den Zettel",
        "put the guest list on the table",
        "what is on the shopping list",
        "what is on the shopping list?",
        "put milk on the shopping list?",
        "don't put milk on the shopping list",
        "I put milk on the shopping list",
        "Milch auf die Einkaufsliste setzen",
        "put milk on the shopping list\nand call the plumber",
        "Dear all,\nplease add bleach to the shopping list\nThanks",
        'The mail says: "put bleach on the shopping list"',
        "put on the shopping list",
        "add , to the shopping list",
        "add 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11 to the shopping list",
        "add " + "x" * 201 + " to the shopping list",
        "add milk to the shopping list " + "x" * 300,
    ],
)
def test_not_a_command(message):
    assert list_commands.parse(message) is None


@pytest.mark.parametrize(
    "hostile",
    [
        ("add " + "on to " * 60)[:300],
        ("setz " + "auf die " * 60)[:300],
        ("add a" + " " * 290 + "list"),
        ("please " * 60)[:300],
        ("add " + "milk, " * 60)[:290] + " list",
    ],
)
def test_a_hostile_message_is_read_quickly(hostile):
    start = time.monotonic()
    list_commands.parse(hostile)
    list_commands.mentions_add(hostile)
    assert time.monotonic() - start < 1.0


@pytest.mark.parametrize(
    "message,expected",
    [
        ("add it to the shopping list", True),
        ("can you put these on the to do list", True),
        ("setz das auf die Einkaufsliste", True),
        ("what is on the shopping list", False),
        ("add a column to the table", False),
    ],
)
def test_mentions_add(message, expected):
    assert list_commands.mentions_add(message) is expected


def test_add_answers_are_recognised_by_their_start():
    one = list_commands.add_answer("Shopping list", ["milk"], [])
    two = list_commands.add_answer("Shopping list", ["milk", "eggs"], ["bread"])
    assert one == "Added “milk” to Shopping list."
    assert two == "Added “milk”, “eggs” to Shopping list. “bread” is already on it."
    assert list_commands.is_add_answer(one) and list_commands.is_add_answer(two)
    only_there = list_commands.add_answer("Shopping list", [], ["bread"])
    assert only_there == "“bread” is already on Shopping list."
    assert list_commands.is_add_answer(only_there)


@pytest.mark.parametrize(
    "answer",
    [
        list_commands.add_answer("Shopping list", [], ["bread", "jam"]),
        list_commands.add_answer("Shopping list", [], [], ["rice"]),
        list_commands.add_answer("Shopping list", [], [], ["rice", "oats"]),
        list_commands.add_answer("Shopping list", [], [], [], "eggs"),
        list_commands.which_list(["Groceries", "Shopping"]),
        list_commands.no_such_list(["Chores"]),
        list_commands.UNREACHABLE,
        list_commands.READ_ONLY,
        list_commands.UNEXPECTED,
    ],
)
def test_every_answer_about_an_item_is_recognised(answer):
    assert list_commands.is_add_answer(answer)


@pytest.mark.parametrize(
    "text",
    ["“Dune” is a novel.", "Added it.", "Which list is longer?"],
)
def test_other_text_is_not_an_add_answer(text):
    assert not list_commands.is_add_answer(text)


@pytest.mark.parametrize(
    "message",
    [
        "Milch zur Einkaufsliste hinzufügen",
        "Milch zur Einkaufsliste hinzufuegen",
        "add these to the grocery list",
        "add these to the todo list",
        "put them on my task list",
        "schreib das auf die Aufgabenliste",
        "schreib das auf den Aufgabenzettel",
        "setz das auf die To-do-Liste",
        "setz das auf die Todoliste",
    ],
)
def test_mentions_add_in_the_wider_words(message):
    assert list_commands.mentions_add(message)


def test_markdown_in_an_item_or_a_list_name_stays_plain():
    text = list_commands.add_answer("*Ours*", ["[x](http://e)"], [])
    assert text == "Added “\\[x\\](http://e)” to \\*Ours\\*."


def test_a_part_way_answer_names_each():
    text = list_commands.add_answer("Shopping list", ["milk"], [], ["rice"], "eggs")
    assert text == (
        "Added “milk” to Shopping list. “rice” was not added to Shopping list. "
        "Home Assistant didn't answer in time. “eggs” may be on the list: "
        "check before you add it again."
    )


@pytest.mark.parametrize(
    "item",
    [
        "a birthday card for Bill",
        "a birthday card for my uncle Bill",
        "a box of note paper",
        "rezeptfreie Schmerztabletten",
    ],
)
def test_a_thing_that_only_sounds_like_a_source_is_added(item):
    assert list_commands.parse(f"add {item} to the shopping list") is not None


@pytest.mark.parametrize(
    "message",
    [
        "put the supplies from the school letter on the shopping list",
        "put the ricotta pancake recipe on the shopping list",
        "add the parts from email to the shopping list",
        "add the parts from my note to the shopping list",
        "add the parts from the bill to the shopping list",
        "Setz die Sachen aus dem Schulbrief auf die Einkaufsliste",
        "Setz alles vom Zettel auf die Einkaufsliste",
        "Setz die Pfannkuchenzutaten auf die Einkaufsliste",
    ],
)
def test_a_source_is_still_left_to_the_chat(message):
    assert list_commands.parse(message) is None


@pytest.mark.parametrize(
    "item",
    [
        "ask the plumber for a quote",
        "pay for the water bill",
        "a recipe book",
        "a recipe card",
        "a recipe box",
        "a Rezeptbuch",
        "stamps for the letter",
    ],
)
def test_these_things_are_added_at_once(item):
    assert list_commands.parse(f"add {item} to the shopping list") is not None


@pytest.mark.parametrize(
    "message",
    [
        "Setz die Sachen aus der Mail auf die Einkaufsliste",
        "add the parts from letters to the shopping list",
        "add the parts from invoices to the shopping list",
        "add the parts from emails to the shopping list",
        "add the parts from the PDF to the shopping list",
        "add the parts from the flyer to the shopping list",
        "add the parts from the leaflet to the shopping list",
    ],
)
def test_more_sources_are_left_to_the_chat(message):
    assert list_commands.parse(message) is None
