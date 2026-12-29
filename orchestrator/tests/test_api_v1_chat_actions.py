# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# ruff: noqa: F811 - fixtures are imported from the modules that define them
"""A prepared reminder, list or note through the real chat route.

The home model is faked at ``chat_actions._read`` and the sources at ``chat_actions.find``;
the model, the context builder and the saved-turn store as in ``test_chat_list_command``.
"""

from __future__ import annotations

import time

import pytest
from models.structured_tasks import ActionListReply
from models.structured_tasks import ActionNoteReply
from routes.api_v1 import chat as v1_chat
from services.house import lists as house_lists
from tests.test_chat_actions import LETTER
from tests.test_chat_actions import asked
from tests.test_chat_actions import found_date
from tests.test_chat_list_command import body
from tests.test_chat_list_command import client  # noqa: F401 - fixture
from tests.test_chat_list_command import env  # noqa: F401 - fixture
from tests.test_chat_list_command import sse
from tests.test_house_lists import admin_list  # noqa: F401 - fixture
from tests.test_house_lists import ha  # noqa: F401 - fixture
from tests.test_house_lists import posted

from services import chat_actions
from services import reminder_chat

TRIP = "look at the school letter and remind me two days before the trip"
HELD = "remind me at 6pm the day before the trip"
NOTE = "make a note of the trip from the school letter"
DOC = chat_actions.Source("document", "School letter.pdf", LETTER, 7, path="/anna/letter.pdf")


@pytest.fixture
def home(env, monkeypatch):
    """The home model is there and loaded. ``home.ask`` / ``home.reply`` are its answers,
    ``home.sources`` what is found, ``home.questions`` what it was asked."""

    class Home:
        ask = asked()
        reply = found_date()
        sources = [DOC]
        questions: list = []
        warmed: list = []
        loaded = True

    Home.questions, Home.warmed = [], []

    def read(user_id, schema_name, schema, system, content, max_tokens):
        Home.questions.append(schema_name)
        answer = Home.ask if schema_name == "chat_action_ask" else Home.reply
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def find(*a):
        if isinstance(Home.sources, BaseException):
            raise Home.sources
        return Home.sources

    monkeypatch.setattr(chat_actions, "home_model", lambda user_id: "house")
    monkeypatch.setattr(chat_actions, "is_loaded", lambda model: Home.loaded)
    monkeypatch.setattr(chat_actions, "warm_up", lambda model: Home.warmed.append(model))
    monkeypatch.setattr(chat_actions, "_read", read)
    monkeypatch.setattr(chat_actions, "find", find)
    from zoneinfo import ZoneInfo

    zone = (ZoneInfo("Australia/Brisbane"), "saved")
    monkeypatch.setattr(v1_chat, "member_timezone", lambda user_id, tz: zone)
    monkeypatch.setattr(reminder_chat, "member_timezone", lambda user_id, tz: zone)
    monkeypatch.setattr(v1_chat.routing, "classify_paths", lambda paths, *, user_id: {})
    return Home


def send(client, message=TRIP, **kw):
    r = client.post("/api/v1/chat/completions", json=body(message, stream=True, **kw))
    assert r.status_code == 200, r.text
    return sse(r)


def keys(chunks):
    """What each chunk after the first carries."""
    out = []
    for c in chunks[1:]:
        extra = c.get("lumogis") or {}
        content = c["choices"][0]["delta"].get("content")
        out += [k for k in extra if k != "error"] or (["text"] if content else [])
    return out


def text(chunks):
    return "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks)


def carried(chunks, key):
    return next((c["lumogis"][key] for c in chunks if key in (c.get("lumogis") or {})), None)


def test_step_then_card_then_text_and_all_saved(client, env, home):
    chunks = send(client)

    assert keys(chunks) == ["step", "proposal", "text"]
    card = carried(chunks, "proposal")
    assert card["kind"] == "reminder" and card["source"]["document_id"] == 7
    (finish,) = env.finish
    assert finish["status"] == "complete" and finish["proposal"] == card
    assert finish["steps"] == [
        {"kind": "documents", "label": "Read a document for this", "count": 1}
    ]
    assert [r["document_id"] for r in finish["source_refs"]] == [7]
    assert finish["kept_local_seen"] is False and finish["home_model"] is True
    assert env.begin[0]["model"] == "Lumogis" and env.model == []
    assert home.questions == ["chat_action_ask", "chat_action_reminder"]


def test_an_online_model_picked_still_asks_at_home(client, env, home):
    send(client, model="claude")
    assert env.model == [] and len(home.questions) == 2


def test_a_temporary_chat_gets_the_card_and_nothing_is_saved(client, env, home):
    chunks = send(client, saved=False)
    assert carried(chunks, "proposal") and env.begin == [] and env.finish == []


def test_a_note_is_kept_at_home(client, env, home):
    home.ask = asked(wants="note")
    home.reply = ActionNoteReply(title="Trip", lines=["18 March"])
    home.sources = [DOC._replace(kind="note", path=None, document_id=None, capture_id="c1")]
    chunks = send(client, NOTE)
    assert carried(chunks, "proposal")["kind"] == "note"
    assert env.finish[0]["kept_local_seen"] is True and env.finish[0]["source_refs"] is None


@pytest.mark.parametrize(
    "extra",
    [{"web_search": True}, {"stream": False}],
    ids=["web search", "not streamed"],
)
def test_other_requests_go_the_ordinary_way(client, env, home, extra, monkeypatch):
    monkeypatch.setattr(v1_chat.web_search_svc, "run", lambda *a, **kw: None)
    request = {**body(NOTE, stream=True), **extra}
    r = client.post("/api/v1/chat/completions", json=request)
    assert r.status_code == 200 and home.questions == []


def test_a_message_outside_the_gate_costs_no_question(client, env, home):
    send(client, "what is in the school letter")
    assert home.questions == [] and len(env.model) == 1


def test_no_home_model_is_an_ordinary_turn(client, env, home, monkeypatch):
    monkeypatch.setattr(chat_actions, "home_model", lambda user_id: None)
    send(client)
    assert home.questions == [] and len(env.model) == 1


@pytest.mark.parametrize(
    "answer", [asked(wants="no_action"), ValueError("unreadable")], ids=["no action", "failed"]
)
def test_no_request_or_a_failed_question_is_an_ordinary_turn(client, env, home, answer):
    home.ask = answer
    send(client)
    assert len(env.model) == 1 and env.finish[0].get("proposal") is None


def test_the_first_question_has_a_time_limit(client, env, home, monkeypatch):
    monkeypatch.setattr(v1_chat, "_ASK_LIMIT_S", 0.05)
    monkeypatch.setattr(chat_actions, "ask", lambda *a: time.sleep(0.5))
    send(client)
    assert len(env.model) == 1


def test_a_model_that_is_not_loaded_is_warmed_and_the_turn_is_told(client, env, home):
    home.loaded = False
    send(client)
    assert home.questions == [] and home.warmed == ["house"]
    assert "ask again in two minutes" in env.model[0]["system_note"]


@pytest.mark.parametrize(
    "sources, sentence",
    [
        ([], 'found nothing that fits "school letter"'),
        (RuntimeError("down"), chat_actions.CANNOT_LOOK),
    ],
    ids=["nothing", "search down"],
)
def test_a_lookup_without_a_source_says_so_and_stays_home(client, env, home, sources, sentence):
    home.sources = sources
    chunks = send(client)
    assert sentence in text(chunks) and env.model == []
    assert env.finish[0]["kept_local_seen"] is True and env.finish[0]["status"] == "complete"


def test_a_reading_that_fails_is_saved_as_an_error(client, env, home):
    home.reply = RuntimeError("gone")
    chunks = send(client)
    assert text(chunks) == chat_actions.FAILED
    assert env.finish[0]["status"] == "error" and env.finish[0].get("proposal") is None


def test_the_second_source_is_read_when_the_first_gives_no_date(client, env, home, monkeypatch):
    other = DOC._replace(title="Other.pdf", text="nothing", path="/anna/o.pdf", document_id=8)
    home.sources = [other, DOC]
    chunks = send(client)
    assert carried(chunks, "proposal")["source"]["document_id"] == 7
    assert [r["document_id"] for r in env.finish[0]["source_refs"]] == [7]
    assert home.questions.count("chat_action_reminder") == 2


def test_a_member_who_leaves_while_it_reads_gets_no_card_saved():
    from models.stream import StreamEvent

    saved = []
    events = [
        StreamEvent(type="proposal", content="", data={"kind": "note"}),
        StreamEvent(type="text", content="I read it."),
    ]
    recorder = v1_chat._TurnRecorder(iter(events), lambda **kw: saved.append(kw))
    stream = iter(recorder)
    next(stream)
    recorder.finalize()
    assert saved == [{"content": "", "status": "stopped", "cut_off": False}]


# -- a held reminder ---------------------------------------------------------------------------


def test_at_6pm_the_day_before_reaches_the_step_and_gives_the_card(client, env, home):
    home.ask = asked(time="18:00", how_many=1, unit="days", direction="before")
    chunks = send(client, HELD)
    draft = carried(chunks, "proposal")["draft"]
    assert (draft["date"], draft["time"]) == ("2027-03-17", "18:00")
    assert carried(chunks, "reminder") is None


@pytest.mark.parametrize(
    "change",
    [{"wants": "other_action"}, {"wants": "no_action"}],
    ids=["something else", "no request"],
)
def test_a_held_reminder_keeps_its_own_answer(client, env, home, change):
    home.ask = asked(**change)
    chunks = send(client, "remind me to call Mum after work")
    assert carried(chunks, "reminder")["text"] == "Call Mum after work"
    assert carried(chunks, "proposal") is None and env.model == []


@pytest.mark.parametrize("break_", ["sources", "reply", "date"])
def test_a_held_reminder_keeps_its_card_when_the_step_gives_none(client, env, home, break_):
    if break_ == "sources":
        home.sources = []
    else:
        home.reply = RuntimeError("x") if break_ == "reply" else found_date(found="no_date")
    chunks = send(client, HELD)
    card = carried(chunks, "reminder")
    assert card["unsure"] is True and card["time"] == "18:00"
    assert text(chunks).startswith("I can remind you")  # no word about what was read
    assert env.finish[0]["status"] == "complete"


def test_without_a_home_model_a_held_reminder_is_today_s(client, env, home, monkeypatch):
    monkeypatch.setattr(chat_actions, "home_model", lambda user_id: None)
    assert carried(send(client, HELD), "reminder") and env.model == []


def test_i_cant_stays_when_the_model_sees_no_request(client, env, home):
    home.ask = asked(wants="no_action")
    assert text(send(client, "remind me when the invoice is due")) == reminder_chat.CANNOT


def test_a_held_reminder_never_writes_to_the_list(client, env, home, ha):
    message = "Kannst du mich vor dem Ausflug erinnern und Sonnencreme auf die Einkaufsliste setzen"
    for answer in (asked(), asked(wants="no_action"), ValueError("x")):
        home.ask = answer
        send(client, message)
    assert posted(ha) == []


# -- lists -------------------------------------------------------------------------------------

SOURCE_SENTENCES = [
    "put the pancake ingredients on the shopping list",
    "put the stuff for the ricotta pancakes on the shopping list",
    "put the things from the camp letter on the shopping list",
    "add the tasks in my renovation note to the to do list",
    "put the ricotta pancake recipe on the shopping list",
    "put the supplies from the school letter on the shopping list",
    "Setz die Sachen aus dem Schulbrief auf die Einkaufsliste",
]


@pytest.mark.parametrize("message", SOURCE_SENTENCES)
def test_a_source_is_never_added_as_an_item(client, env, home, ha, monkeypatch, message):
    calls = []
    monkeypatch.setattr(house_lists, "add_items", lambda *a: calls.append(a))
    home.ask = asked(wants="list_items", list_name="shopping")
    home.reply = ActionListReply(items=["hat"])
    chunks = send(client, message)
    assert calls == [] and posted(ha) == []
    assert carried(chunks, "proposal")["items"] == ["hat"]


@pytest.mark.parametrize("item", ["milk", "card for Nan", "write to the school"])
def test_a_thing_is_still_added_at_once(client, env, home, ha, item):
    send(client, f"put {item} on the shopping list")
    assert posted(ha) == [("add_item", item)] and home.questions == []


def test_a_list_with_nothing_to_read_and_no_source_is_ordinary(client, env, home, ha):
    home.ask = asked(wants="list_items", read_first="nothing", look_for="soup")
    home.sources = []
    send(client, "we need things for soup on the shopping list, you know")
    assert len(env.model) == 1


def test_a_list_request_without_home_assistant_is_ordinary(client, env, home, monkeypatch):
    home.ask = asked(wants="list_items")
    monkeypatch.setattr(v1_chat.house_connection, "house_available", lambda: False)
    send(client, "shopping list: whats in the soup recipe")
    assert len(env.model) == 1


def test_the_saved_source_is_the_one_the_text_names(client, env, home, monkeypatch):
    home.sources = [DOC, DOC._replace(title="Other.pdf", document_id=8, path="/anna/other.pdf")]
    home.reply = found_date(found="no_date")
    chunks = send(client)
    assert "*School letter.pdf*" in text(chunks)
    assert [r["document_id"] for r in env.finish[0]["source_refs"]] == [7]


# -- a held reminder and a source the message did not name -------------------------------------

VET = "remind me to call the vet after work at the clinic"


def test_a_source_that_only_shares_the_thing_to_do_leaves_the_held_reminder(client, env, home):
    home.ask = asked(read_first="nothing", about="call the vet", count_from="")
    home.sources = [DOC._replace(title="Vet.pdf", text="Call the vet. Visit on 18 March.")]
    chunks = send(client, VET)
    assert carried(chunks, "proposal") is None and home.questions == ["chat_action_ask"]
    assert carried(chunks, "reminder") and text(chunks).startswith("I can remind you")


def test_a_source_that_shares_the_date_to_count_from_replaces_it(client, env, home):
    home.ask = asked(read_first="nothing", time="18:00", how_many=1, unit="days",
                     direction="before")  # fmt: skip
    chunks = send(client, HELD)
    assert carried(chunks, "proposal") and carried(chunks, "reminder") is None


@pytest.mark.parametrize(
    "message, told",
    [(HELD, False), ("remind me at 6pm the day before the trip in the school letter", True)],
)
def test_a_held_reminder_says_what_was_read_only_when_a_source_is_named(
    client, env, home, message, told
):
    home.reply = found_date(found="no_date")
    chunks = send(client, message)
    assert carried(chunks, "reminder")
    assert ("I read" in text(chunks)) is told and "I can remind you" in text(chunks)


def test_a_document_not_found_leaves_a_step(client, env, home):
    """The step is what tells a temporary chat's page that a model here read the message."""
    home.sources = []
    chunks = send(client, saved=False)
    assert carried(chunks, "step")["tool"] == "documents"


def test_a_held_reminder_with_nothing_found_stays_a_plain_reminder(client, env, home):
    home.sources = []
    chunks = send(client, HELD)
    assert carried(chunks, "reminder") and carried(chunks, "step") is None
