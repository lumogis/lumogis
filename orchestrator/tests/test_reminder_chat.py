# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A reminder sentence in chat (LUM-1143): the fixed answer and the chat route."""

# ruff: noqa: F811 - fixtures are imported from the modules that define them

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from routes.api_v1 import chat as v1_chat
from services.house import list_commands
from tests.test_chat_saved_turns import _body
from tests.test_chat_saved_turns import _sse
from tests.test_chat_saved_turns import chat_env  # noqa: F401 - fixture
from tests.test_chat_saved_turns import client  # noqa: F401 - fixture
from tests.test_chat_voice_flag import captured  # noqa: F401 - fixture

from services import context_budget
from services import reminder_chat

#: Wednesday 30 December 2026, 14:20 in Brisbane.
NOW = dt.datetime(2026, 12, 30, 4, 20, tzinfo=dt.timezone.utc)
ASK = "Remind me on Friday at 9 to call the plumber"


@pytest.fixture(autouse=True)
def zone(monkeypatch):
    monkeypatch.setenv("TZ", "Australia/Brisbane")


def _answer(question, **kw):
    return reminder_chat.answer("alice", question, now=NOW, **kw)


# ── the fixed answer ─────────────────────────────────────────────────────────


def test_a_draft_says_what_was_read_and_that_nothing_is_set():
    got = _answer(ASK)

    assert got.text == (
        'I can remind you: "Call the plumber", Friday 1 January 2027, 9:00 am, once. '
        "Nothing is set until you press Set reminder below. Under Reminders you see what is set."
    )
    card = dict(got.card)
    assert uuid.UUID(card.pop("id"))
    assert card == {
        "kind": "draft",
        "text": "Call the plumber",
        "date": "2027-01-01",
        "time": "09:00",
        "repeat": "none",
        "every": 1,
        "weekdays": [],
        "timezone": "Australia/Brisbane",
        "when": "Friday 1 January 2027, 9:00 am, once",
        "unsure": False,
    }


def test_no_time_said_and_an_unsure_reading_are_told():
    assert "You didn't say when, so I suggest a time." in _answer("remind me to buy milk").text
    unsure = _answer("remind me Monday or Tuesday to call")
    assert unsure.text.endswith("Please check the date and time.")
    assert unsure.card["unsure"] is True


def test_a_time_that_has_passed_still_has_words():
    got = _answer("remind me today at 2 to water")
    assert got.card["when"] == "Wednesday 30 December, 2:00 pm, once"


def test_spoken_answers_point_at_the_card():
    assert _answer(ASK, voice=True).text.endswith(
        "Nothing is set until you press Set reminder on the card in the chat."
    )


def test_markdown_in_the_text_is_escaped():
    got = _answer("remind me tomorrow to read [this](http://x) *now* <b> #1 a|b `c` d_e ~~f~~")
    assert r"\[this\](http\://x) \*now\* \<b\> \#1 a\|b \`c\` d\_e \~\~f\~\~" in got.text
    assert got.card["text"].startswith("Read [this]")


def test_cannot_and_manage():
    cannot = _answer("Remind me when I get home to feed the cat")
    assert (cannot.text, cannot.card) == (reminder_chat.CANNOT, None)
    manage = _answer("show my reminders")
    assert (manage.text, manage.card) == (reminder_chat.MANAGE, {"kind": "list"})


def test_the_card_carries_how_often():
    got = _answer("remind me every other day at 8 to water the tomatoes")
    assert (got.card["repeat"], got.card["every"]) == ("day", 2)
    assert got.card["when"].startswith("every 2 days at 8:00 am")


def test_a_repeat_that_cannot_be_done_says_what_can():
    got = _answer("remind me every 3 hours to drink")
    assert got.card is None
    assert got.text == (
        "I can't repeat a reminder that way yet. I can repeat it every day, every weekday, on "
        "days of the week you choose, or every few days, weeks, months or years. "
        "I haven't set a reminder."
    )


def test_without_a_zone_no_time_is_guessed(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    got = _answer(ASK)
    assert (got.text, got.card) == (reminder_chat.CANNOT_TIME, None)


def test_the_members_zone_decides_what_tomorrow_is(monkeypatch):
    monkeypatch.setenv("TZ", "Pacific/Auckland")  # already Thursday when it is 4:20 UTC
    late = dt.datetime(2026, 12, 30, 12, 0, tzinfo=dt.timezone.utc)
    got = reminder_chat.answer("alice", "remind me tomorrow at 9 to walk", now=late)
    assert got.card["date"] == "2027-01-01"


def test_an_ordinary_message_and_a_broken_reader_are_left_to_the_model(monkeypatch, caplog):
    assert _answer("what is the wifi password?") is None

    def boom(*_a, **_kw):
        raise ValueError("secret words")

    monkeypatch.setattr(reminder_chat.reminder_text, "read", boom)
    assert _answer(ASK) is None
    assert "ValueError" in caplog.text and "secret words" not in caplog.text


# ── the chat route ───────────────────────────────────────────────────────────


@pytest.fixture
def no_model(monkeypatch, chat_env):
    """A reminder sentence must not reach a model, a search, retrieval or the route log."""

    def forbidden(*_a, **_kw):
        raise AssertionError("must not be called")

    for name in ("build_injected_context", "ask_stream", "ask"):
        monkeypatch.setattr(v1_chat, name, forbidden)
    monkeypatch.setattr(v1_chat.routing, "choose_candidate", forbidden)
    monkeypatch.setattr(v1_chat.routing, "record_route", forbidden)
    monkeypatch.setattr(v1_chat.web_search_svc, "run", forbidden)
    return chat_env


def _saved(**extra):
    return _body(
        messages=[{"role": "user", "content": ASK}],
        conversation_id=str(uuid.uuid4()),
        user_message_id=str(uuid.uuid4()),
        **extra,
    )


def _text(chunks):
    return "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks)


def test_the_route_answers_and_saves_the_turn(client, no_model):
    resp = client.post("/api/v1/chat/completions", json=_saved(web_search=True))

    assert resp.status_code == 200
    chunks = _sse(resp)
    first = chunks[0]["lumogis"]
    assert chunks[0]["model"] == "Lumogis"
    assert first["route"]["path"] == "local" and first["route"]["model"] == "Lumogis"
    assert first["reminder"]["kind"] == "draft"
    assert first["conversation"]["assistant_message_id"]
    assert _text(chunks).startswith('I can remind you: "Call the plumber"')
    (begin,) = no_model["begin"]
    assert begin["question"] == ASK
    assert (begin["model"], begin["conversation_model"]) == ("Lumogis", "claude")
    assert begin["route"].path == "local"
    (fin,) = no_model["finish"]
    assert (fin["status"], fin["content"]) == ("complete", _text(chunks))
    assert fin["steps"] is None


def test_regenerate_replaces_the_answer(client, no_model):
    target = str(uuid.uuid4())
    client.post(
        "/api/v1/chat/completions",
        json=_saved(after_message_id=str(uuid.uuid4()), replaces_message_id=target),
    )
    assert no_model["begin"][0]["replaces_message_id"] == target


def test_a_temporary_chat_saves_nothing(client, no_model):
    resp = client.post(
        "/api/v1/chat/completions", json=_body(messages=[{"role": "user", "content": ASK}])
    )
    first = _sse(resp)[0]["lumogis"]
    assert first["reminder"]["kind"] == "draft" and "conversation" not in first
    assert no_model["begin"] == [] and no_model["finish"] == []


def test_a_refusal_carries_no_card(client, no_model):
    resp = client.post(
        "/api/v1/chat/completions",
        json=_body(messages=[{"role": "user", "content": "remind me when it rains"}]),
    )
    assert "reminder" not in _sse(resp)[0]["lumogis"]


def test_the_answer_is_saved_before_the_first_byte(no_model):
    """A client that leaves before reading anything loses nothing."""
    ids = v1_chat.TurnIdsIn(str(uuid.uuid4()), str(uuid.uuid4()), None)
    response = v1_chat._core_turn(
        v1_chat.ChatCompletionRequest(**_body()),
        lambda: ("The answer.", False),
        user_id="alice",
        turn_ids=ids,
        project_id=None,
    )
    assert response.media_type == "text/event-stream"  # never read
    (fin,) = no_model["finish"]
    assert (fin["status"], fin["content"], fin["steps"]) == ("complete", "The answer.", None)


def test_a_model_that_is_not_enabled_leaves_the_chat_on_auto(client, no_model, monkeypatch):
    monkeypatch.setattr(v1_chat.config, "is_model_enabled", lambda *_a, **_kw: False)
    client.post("/api/v1/chat/completions", json=_saved())
    assert no_model["begin"][0]["conversation_model"] == "auto"


@pytest.mark.parametrize("extra", [{"stream": False}, {"attachment_ids": [str(uuid.uuid4())]}])
def test_without_streaming_or_with_a_file_it_is_an_ordinary_message(
    client, chat_env, monkeypatch, extra
):
    def forbidden(*_a, **_kw):
        raise AssertionError("must not be called")

    monkeypatch.setattr(v1_chat.reminder_chat, "answer", forbidden)
    monkeypatch.setattr(v1_chat, "ask", lambda *a, **kw: "an answer")
    client.post("/api/v1/chat/completions", json=_saved(**extra))


def test_a_broken_reader_leaves_the_message_to_the_model(client, chat_env, monkeypatch):
    def boom(*_a, **_kw):
        raise ValueError("x")

    monkeypatch.setattr(reminder_chat.reminder_text, "read", boom)
    resp = client.post("/api/v1/chat/completions", json=_saved())
    assert _text(_sse(resp)) == "Hello"
    assert chat_env["ask_stream"] == 1


# ── the model is told it cannot set reminders ────────────────────────────────


@pytest.mark.parametrize(
    "question",
    [
        "I keep forgetting the bins, could a reminder help?",
        "Give me a nudge some day",
        "Kannst du mich erinnern, wann der Elternabend ist?",
        "Wir dürfen die Milch nicht vergessen",
        "Don't let me forget what we said",
    ],
)
def test_a_message_that_speaks_of_reminding_gets_the_note(question):
    assert reminder_chat.system_note(question) == reminder_chat.MODEL_NOTE


@pytest.mark.parametrize("question", ["What is on the freezer list?", "Wie spät ist es?"])
def test_an_ordinary_question_gets_no_note(question):
    assert reminder_chat.system_note(question) is None


@pytest.mark.parametrize("stream", [False, True])
def test_the_note_reaches_the_model_and_is_counted(client, captured, monkeypatch, stream):
    seen: list[int] = []
    real = v1_chat._gather

    def spy(*a, **kw):
        seen.append(kw["member_tokens"])
        return real(*a, **kw)

    monkeypatch.setattr(v1_chat, "_gather", spy)
    for question in ("What is on the list?", "Did you remind Sam?"):
        body = {"model": "m", "stream": stream, "messages": [{"role": "user", "content": question}]}
        assert client.post("/api/v1/chat/completions", json=body).status_code == 200

    plain, asked = (call["system_note"] or "" for call in captured)
    assert reminder_chat.MODEL_NOTE not in plain and reminder_chat.MODEL_NOTE in asked
    assert seen[1] - seen[0] == context_budget.estimate_tokens(reminder_chat.MODEL_NOTE) > 0


# ── reminders are looked at before list commands (LUM-1198) ──────────────────


def test_a_reminder_that_names_a_list_is_a_reminder(client, no_model, monkeypatch):
    def forbidden(*_a, **_kw):
        raise AssertionError("must not be called")

    monkeypatch.setattr(v1_chat, "_list_command", forbidden)
    ask = "Remind me tomorrow to put milk on the shopping list"
    resp = client.post(
        "/api/v1/chat/completions", json=_body(messages=[{"role": "user", "content": ask}])
    )
    assert _sse(resp)[0]["lumogis"]["reminder"]["kind"] == "draft"


def test_putting_something_on_a_list_is_still_a_list_command():
    message = "put milk on the shopping list"
    assert reminder_chat.answer("alice", message) is None
    command = list_commands.parse(message)
    assert command is not None and command.list_name == "shopping"


def _said(*turns):
    return [{"role": role, "content": content} for role, content in turns]


def test_the_note_stays_for_the_two_messages_after_one_about_reminding():
    asked = ("user", "Can a reminder ring on my phone?")
    answered = ("assistant", "Yes.")
    one = _said(asked, answered)
    two = _said(asked, answered, ("user", "Good"), answered)
    three = _said(asked, answered, ("user", "Good"), answered, ("user", "Fine"), answered)
    assert reminder_chat.system_note("Friday at 9 then", one) == reminder_chat.MODEL_NOTE
    assert reminder_chat.system_note("Friday at 9 then", two) == reminder_chat.MODEL_NOTE
    assert reminder_chat.system_note("Friday at 9 then", three) is None
    # What the model said does not count.
    assert reminder_chat.system_note("Thanks", _said(("assistant", "A reminder?"))) is None


def test_the_note_points_to_the_menu_first_and_names_the_attached_file():
    note = reminder_chat.MODEL_NOTE
    assert note.index("Reminders in the menu") < note.index("without a file attached")


@pytest.mark.parametrize(
    "message, settled",
    [
        ("remind me to call Bill", True),
        ("remind me to take the pill before bed", True),
        ("remind me to stretch before work", True),
        ("remind me to ring before dinner", True),
        ("remind me to pack before school", True),
        ("remind me to eat before lunch", True),
        ("remind me to pay the bill", False),
        ("remind me before the trip", False),
        ("remind me to pack before school, please", True),
        ("remind me before work to take the pill", True),
        ("remind me to ring before school starts", False),
        ("remind me to pack before the dinner dance", False),
        ("remind me to tidy after work drinks", False),
    ],
)
def test_what_may_hand_over_to_a_text(message, settled):
    assert _answer(message).settled is settled
