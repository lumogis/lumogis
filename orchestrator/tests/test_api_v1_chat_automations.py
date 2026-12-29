# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# ruff: noqa: F811 - fixtures are imported from the modules that define them
"""A wish through the real chat route (ADR 454): a card and nothing else, or a sentence, or the
ordinary turn with a note that nothing was set up.

The home model is faked at ``chat_automations.ask``, the house as in ``_automation_house``.
"""

from __future__ import annotations

import time

import pytest
from routes.api_v1 import chat as v1_chat
from services.house import connection
from services.house.errors import HouseReadError
from tests._automation_house import house
from tests._automation_house import rooms
from tests.test_api_v1_chat_actions import carried
from tests.test_api_v1_chat_actions import keys
from tests.test_api_v1_chat_actions import send
from tests.test_api_v1_chat_actions import text
from tests.test_chat_automations import act
from tests.test_chat_automations import reply
from tests.test_chat_list_command import client  # noqa: F401 - fixture
from tests.test_chat_list_command import env  # noqa: F401 - fixture

from services import chat_actions
from services import chat_automations

WISH = "Turn off the kitchen light at 11 every night."


@pytest.fixture
def home(env, monkeypatch):
    class Home:
        ask = reply()
        asked: list = []
        warmed: list = []
        loaded = True
        model = "house"

    Home.asked, Home.warmed = [], []

    def ask(user_id, message):
        Home.asked.append(message)
        if isinstance(Home.ask, BaseException):
            raise Home.ask
        return Home.ask

    connection.clear_cache()
    Home.ha = house(monkeypatch, rooms=rooms(Kitchen=("light.kitchen",)))
    monkeypatch.setattr(chat_actions, "home_model", lambda user_id: Home.model)
    monkeypatch.setattr(chat_actions, "is_loaded", lambda model: Home.loaded)
    monkeypatch.setattr(chat_actions, "warm_up", lambda model: Home.warmed.append(model))
    monkeypatch.setattr(chat_automations, "ask", ask)
    yield Home
    connection.clear_cache()


def note_of(env):
    return env.model[-1].get("system_note") or ""


def test_card_then_text_all_saved_and_nothing_written(client, env, home):
    chunks = send(client, WISH)

    assert keys(chunks) == ["proposal", "text"]
    card = carried(chunks, "proposal")
    assert card["kind"] == "automation"
    assert card["lines"] == {
        "when": "Every day at 23:00",
        "does": ["Turn off Kitchen light (Kitchen)"],
    }
    assert text(chunks) == chat_automations.CARD_TEXT
    (finish,) = env.finish
    assert finish["status"] == "complete" and finish["proposal"] == card
    assert finish["kept_local_seen"] is True
    assert env.model == [] and home.ha.posts == []


def test_a_sentence_and_no_card(client, env, home):
    home.ask = reply(act("turn_off", "freezer"))
    chunks = send(client, "Turn off the freezer at 11 every night.")
    assert keys(chunks) == ["text"] and text(chunks) == chat_automations.OFF_LIMITS
    assert env.finish[0].get("proposal") is None and env.model == []


@pytest.mark.parametrize("answer", [reply(wants="something_else"), TimeoutError(), ValueError("x")])
def test_no_card_is_an_ordinary_turn_that_knows_it(client, env, home, answer):
    home.ask = answer
    assert text(send(client, WISH)) == "model answer"
    assert chat_automations.NOTE in note_of(env)


def test_a_model_still_loading(client, env, home):
    home.loaded = False
    assert text(send(client, WISH)) == "model answer"
    deadline = time.monotonic() + 5
    while not home.warmed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert home.asked == [] and home.warmed == ["house"]
    assert chat_automations.NOTE in note_of(env) and "starting" in note_of(env)


def test_no_home_model(client, env, home):
    home.model = None
    assert text(send(client, WISH)) == "model answer" and home.asked == []
    assert chat_automations.NOTE in note_of(env)


def test_with_web_search_on_no_model_is_asked(env, home):
    from models.api_v1 import ChatCompletionRequest

    body = ChatCompletionRequest.model_validate(
        {
            "model": "x",
            "stream": True,
            "web_search": True,
            "messages": [{"role": "user", "content": WISH}],
        }
    )
    got = v1_chat._automation_turn(body, user_id="u", turn_ids=None, project_id=None)
    assert got == (None, chat_automations.NOTE, False) and home.asked == []


@pytest.mark.parametrize(
    "message", ["turn off the kitchen light", "is the porch light on?", "What's for dinner?"]
)
def test_an_ordinary_message_is_left_alone(client, env, home, message):
    assert text(send(client, message)) == "model answer"
    assert home.asked == [] and chat_automations.NOTE not in note_of(env)


def test_without_a_house_nothing_changes(client, env, home, monkeypatch):
    monkeypatch.setattr(connection, "house_available", lambda: False)
    assert text(send(client, WISH)) == "model answer"
    assert home.asked == [] and chat_automations.NOTE not in note_of(env)


def test_a_reminder_keeps_its_way(client, env, home):
    send(client, "remind me every day at 8 to take my pills")
    assert home.asked == []


def test_an_unreadable_house(client, env, home, monkeypatch):
    def fail(*a, **k):
        raise HouseReadError("unreachable")

    monkeypatch.setattr(chat_automations.automations, "prepare", fail)
    assert text(send(client, WISH)) == chat_automations.UNREACHABLE


def test_an_unexpected_error_still_answers(client, env, home, monkeypatch):
    def fail(*a, **k):
        raise KeyError("secret")

    monkeypatch.setattr(chat_automations, "prepare_card", fail)
    assert text(send(client, WISH)) == chat_actions.FAILED


def test_nothing_said_is_logged(client, env, home, caplog):
    caplog.set_level("INFO")
    send(client, WISH)
    ours = " ".join(
        r.getMessage()
        for r in caplog.records
        if r.name.endswith(("chat_automations", "house.automations", "api_v1.chat"))
    )
    assert "kitchen" not in ours.lower() and "card" in ours
    assert v1_chat._ASK_LIMIT_S + v1_chat._PREPARE_LIMIT_S < 120


def test_a_wish_the_gate_keeps_back_is_noted(client, env, home):
    assert text(send(client, f"never {WISH}")) == "model answer"
    assert home.asked == [] and chat_automations.NOTE in note_of(env)
