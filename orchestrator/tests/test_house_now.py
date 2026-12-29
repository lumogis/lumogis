# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-908: how the house is now is read for every question, never answered from memory."""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import loop
import pytest
from models.llm import LLMEvent
from models.llm import LLMResponse
from services.house import connection
from services.house import now as house_now
from services.house import registry
from services.house import service
from tests._house_fakes import state

import config
from services import conversations as conv
from services import memory
from services import tools as tools_mod
from tests import _house_fakes as fakes

OLD = "Most windows are closed, but the shed door has been open since 08:15."
CLOSED = "All windows that Home Assistant knows are closed"
QUESTION = "Are all the windows closed?"
HOUSE = [
    state("binary_sensor.study_window", "off", "Study Window", dc="window"),
    state("binary_sensor.attic_window", "off", "Attic Window", dc="window"),
    state("binary_sensor.shed_door", "off", "Shed Door", dc="door"),
    state("lock.porch", "locked", "Porch Lock"),
]


# --- which questions -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "question, kinds",
    [
        (QUESTION, ["windows"]),
        ("are all the windows closed", ["windows"]),
        ("any windows open", ["windows"]),
        ("windows closed", ["windows"]),
        ("Is the front door locked?", ["doors"]),
        ("I'm in bed. Are the doors locked and the windows shut?", ["windows", "doors"]),
        ("Can you check if the back door is locked?", ["doors"]),
        ("Have I locked the back door?", ["doors"]),
        ("has the door been open since yesterday?", ["doors"]),
        ("How long has the garage door been open?", ["garage"]),
        ("Did I leave the garage open?", ["garage"]),
        ("Is the alarm on?", ["alarm"]),
        ("Is the smart lock locked?", ["locks"]),
        ("Did I lock up?", []),
        ("What’s open right now?", []),
        ("Is everything closed?", []),
        ("Is the house locked up", []),
        ("Ist die Haustür zu?", ["doors"]),
        ("Sind alle Fenster geschlossen?", ["windows"]),
        ("Ist das Garagentor offen", ["garage"]),
        ("Habe ich abgeschlossen?", []),
        ("Ist alles zu?", []),
        ("Ist noch was offen?", []),
        ("Was ist offen?", []),
        ("Steht irgendwo was offen?", []),
        ("Ist oben was offen?", []),
        ("Weißt du, ob die Haustür zu ist?", ["doors"]),
        ("Is the garage up?", ["garage"]),
        ("Anything left open?", []),
        ("Front door?", ["doors"]),
        ("Can you check the doors?", ["doors"]),
        ("Would you check whether the gate is closed", ["gate"]),
        ("Is the alarm on now?", ["alarm"]),
        ("Is everything locked up?", []),
        ("Is everything locked for the night?", []),
        ("Did we close everything?", []),
        ("Ist oben alles zu?", []),
        ("Is the shed unlocked?", []),
        ("Is everything closed and locked?", []),
        ("Is everything locked and closed for the night?", []),
        ("Hey Lumogis, is it all shut?", []),
        ("Ist alles zu und abgeschlossen?", []),
        ("Are any windows tilted?", ["windows"]),
        ("Is the bathroom window tilted?", ["windows"]),
        ("Sind alle Fenster gekippt?", ["windows"]),
    ],
)
def test_a_question_about_now_is_recognised(question, kinds):
    assert house_now.to_look_up(question) == kinds


@pytest.mark.parametrize(
    "question",
    [
        "Hello",
        "How do I fix a door that won't close?",
        "When was the front door opened?",
        "Was the front door open last night?",
        "What happened last night?",
        "The front door is locked.",
        "Open the document about the house",
        "Is the motor on?",
        # Commands: a look first would make them wait for a yes on a phone.
        "Open the garage",
        "Can you open the garage door?",
        "please lock the front door",
        "Can you turn off the light by the open window?",
        "Remind me to close the windows",
        "Kannst du das Garagentor schließen?",
        "Mach das Fenster zu",
        "Open garage door",
        "Now open the blinds",
        "Blinds closed",
        "I want the windows closed",
        "Fahr die Rollos zu",
        "Garage lights on",
        "Lights off, doors locked",
        "Licht in der Garage an",
        # The program, not the thing in the wall.
        "Does Windows 11 have secure boot?",
        "Are Windows updates on?",
        "What is open source?",
        # Nothing of the house is named: its doors are not read, let alone sent to an online model.
        "Is my account locked?",
        "Is my phone unlocked?",
        "Is it locked?",
        "Was it locked?",
        "Are all my tasks closed?",
        "Is anything open on GitHub?",
        "Is everything in my task list closed?",
        "Are all shops closed today?",
        "What is open today?",
        "Are you all open tonight?",
        "Is my home network secured?",
        "Is the Home Depot open?",
        "Is the alarm clock set?",
        "Is the fridge door closed?",
        "Is the front door locked? " + "A pasted text. " * 80,
    ],
)
def test_other_sentences_are_left_alone(question):
    assert house_now.to_look_up(question) is None


@pytest.mark.parametrize(
    "question, earlier, kinds",
    [
        ("And now?", [QUESTION], ["windows"]),
        ("still?", [QUESTION, "and now?"], ["windows"]),
        ("are you sure?", [QUESTION], ["windows"]),
        ("since when?", [QUESTION], ["windows"]),
        ("is it locked?", ["Is the front door closed?"], ["doors"]),
        ("and the garage?", [QUESTION], ["garage"]),
        ("thanks", [QUESTION], None),
        ("what about pancakes?", [QUESTION], None),
        ("and now?", ["Give me a recipe for pancakes"], None),
        ("and now?", [QUESTION, "Give me a long recipe for pancakes with berries"], None),
        ("and now?", [], None),
    ],
)
def test_a_follow_up_asks_the_same_again(question, earlier, kinds):
    assert house_now.to_look_up(question, earlier) == kinds


# --- old states in remembered text -----------------------------------------------------------


@pytest.mark.parametrize(
    "text, kept",
    [
        (f"They like tea. {OLD} They cook.", "They like tea. They cook."),
        ("The front door has been locked since 08:15.", ""),
        ("- Study Window (window): closed\n- Milk\n- Porch Lock: locked", "- Milk"),
        ("The study sensor is open.", ""),
        ("The hall light is on. Tea is ready.", "Tea is ready."),
        ("Anna is at home.", ""),
        ("The sensor in the study shows 24 °C.", ""),
        ("Die Haustür ist abgeschlossen. Wir planen Urlaub.", "Wir planen Urlaub."),
        ("Bake at 180 degrees for 20 minutes.", "Bake at 180 degrees for 20 minutes."),
        ("Anna works from home on Fridays.", "Anna works from home on Fridays."),
        ("The garage was left up. The alarm is in away mode.", ""),
        ("The home was locked. They were all locked.", ""),
        ("All doors and windows are closed. The user left the garage open.", ""),
        ("The user should know that the front door is unlocked since 9.", ""),
        ("Yes, it's locked.", ""),
        ("The garage door has been open for two hours.", ""),
        ("The front door is locked for the night.", ""),
        ("The front door was locked at 22:05.", ""),
        ("The front door is unlocked, so you should lock it.", ""),
        ("The front door is unlocked, so the user should lock it.", ""),
        ("The front door was checked. It was locked.", "The front door was checked."),
        ("Die Haustür ist seit gestern offen, die Kinder sollen sie schließen.", ""),
        ("Die Fenster waren zu. Das Fenster steht auf Kipp.", ""),
        ("The user bought a lamp for an office.", "The user bought a lamp for an office."),
        ("The user planned a house renovation.", "The user planned a house renovation."),
        ("We closed the deal on our new home.", "We closed the deal on our new home."),
        ("The home network is secured.", "The home network is secured."),
        ("They compared window suppliers.", "They compared window suppliers."),
        ("", ""),
    ],
)
def test_old_states_leave_remembered_text(text, kept):
    assert house_now.without_states(text) == kept


def test_a_very_long_line_is_read_quickly():
    started = time.monotonic()
    for word in ("lamp ", "door ", "open ", "kannst du ", "hab ich "):
        house_now.without_states(word * 10_000)
        house_now.to_look_up(word * 90)
    assert time.monotonic() - started < 10


@pytest.mark.parametrize(
    "told",
    [
        "The user opened a bank account and got a door key.",
        "The concert is on Friday, doors open at 7 pm.",
        "The user's secure contact is Dr Hale.",
        "The mortgage rate is currently 4%.",
        "The spare key is in the garage.",
        "The gate code is 4711.",
        "They left the spare house key with the neighbour.",
        "Someone left the key under the door mat.",
        "The bikes are locked up in the shed.",
        "The lights in the hall are on a timer.",
        "The alarm is set to go off at 7 am.",
        "The user wants the shed door kept closed because of the cat.",
        "The user always locks the back door at ten.",
        "The user likes sleeping with the window open.",
        "The front door sticks when it rains.",
        "The garage door opener was replaced in May.",
        "The battery of the window sensor is a CR2032.",
        "The museum's doors are closed on Mondays.",
        "The account was locked after three tries.",
        "The shed door is open for visitors during the day.",
        "The front gate is closed for deliveries.",
        "The back gate is locked, and the children must use the front.",
        "The cellar door is locked, we never go down there.",
        "The shed is locked so the kids must ask first.",
        "The gate is shut, so please always use the side door.",
        "Das Fenster ist gekippt, deshalb soll die Heizung aus bleiben.",
        "The gates were closed to visitors after the war.",
        "The city gates were closed on Sundays when grandpa was young.",
        "The garage door was locked with a padlock that takes the small key.",
        "The house rule is that the door is locked for the night.",
        "Tom sleeps with the bedroom window tilted for the night.",
        "The nursery window is open for a while after each bath.",
        "Anna's café has blue windows. It is open late.",
        "If the study window is open, the heating should be off.",
        "The user likes the attic window open, but closed when it rains.",
        "Der Nutzer möchte, dass das Fenster offen bleiben soll.",
        "Der Ersatzschlüssel liegt in der Garage.",
        "Die Haustür klemmt bei Regen.",
    ],
)
def test_what_a_member_told_stays(told):
    assert house_now.without_states(told) == told


class _Vectors:
    def __init__(self, *payloads):
        self.payloads = payloads

    def search(self, **kwargs):
        return [{"id": str(i), "score": 0.7, "payload": p} for i, p in enumerate(self.payloads)]


@pytest.mark.parametrize("home_assistant", [True, False])
def test_recall_leaves_old_states_out_and_a_persons_own_words_in(monkeypatch, home_assistant):
    """Also in a store that was filled before this rule."""
    point = {"user_id": "u1", "scope": "personal"}
    vectors = _Vectors(
        {**point, "session_id": "a", "summary": OLD},
        {**point, "session_id": "b", "summary": f"{OLD} They like tea."},
        {**point, "session_id": "n", "note_id": "n", "summary": "The shed door is locked, key 4."},
    )
    monkeypatch.setattr(config, "get_vector_store", lambda: vectors)
    monkeypatch.setattr(connection, "house_set_up", lambda: home_assistant)
    hits = memory.retrieve_context("q", user_id="u1", query_vector=[0.0])
    note = "The shed door is locked, key 4."
    if home_assistant:
        assert [h.summary for h in hits] == ["They like tea.", note]
    else:
        assert [h.summary for h in hits] == [OLD, f"{OLD} They like tea.", note]


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetch_one(self, sql, params=None):
        return {"current_leaf_id": self.rows[-1]["message_id"], "summarised_through_seq": 0}

    def fetch_all(self, sql, params=None):
        asked = sql.split("FROM")[0]  # only the columns the query names
        return [{k: v for k, v in row.items() if k in asked} for row in self.rows]


def _step(tool, ran=True):
    return {"kind": "tool", "tool": tool, "label": "x", "write": False, "ran": ran}


@pytest.mark.parametrize(
    "steps, answer",
    [
        ([_step("house_state")], conv.HOUSE_ANSWER_NOTE),
        ([_step("house_timeline")], conv.HOUSE_ANSWER_NOTE),
        ([_step("house_state", ran=False)], "Alles gut."),
        ([_step("search_files")], "Alles gut."),
        (None, "Alles gut."),
    ],
)
def test_a_summary_is_not_made_from_answers_about_the_house(monkeypatch, steps, answer):
    assert _transcript(monkeypatch, "Alles gut.", steps) == answer


def _transcript(monkeypatch, answer, steps) -> str:
    """The answer as a summary run gets it."""
    old = datetime.now(timezone.utc) - timedelta(hours=1)
    ids = [str(uuid.uuid4()) for _ in range(2)]
    rows = [
        {"message_id": ids[0], "seq": 1, "role": "user", "content": "q", "status": "complete"},
        {
            "message_id": ids[1],
            "seq": 2,
            "role": "assistant",
            "content": answer,
            "status": "complete",
            "steps": steps,
            "parent_message_id": ids[0],
        },
    ]
    for row in rows:
        row["created_at"] = old
    monkeypatch.setitem(config._instances, "metadata_store", _Rows(rows))
    got = conv.load_transcript_for_summary("u", str(uuid.uuid4()))
    assert got.messages == got.new_messages
    assert got.messages[0]["content"] == "q"
    return got.messages[1]["content"]


# --- Core looks before the model answers -------------------------------------------------------


class _Model:
    """Answers at once, as the real one did, and keeps what it was sent."""

    def __init__(self):
        self.sent: list[list[dict]] = []

    def chat(self, messages, **kwargs):
        self.sent.append([dict(m) for m in messages])
        return LLMResponse(text="ok", stop_reason="stop")

    def chat_stream(self, messages, **kwargs):
        self.sent.append([dict(m) for m in messages])
        yield LLMEvent(type="text", content="ok")
        yield LLMEvent(type="end", stop_reason="stop")


@pytest.fixture
def model(monkeypatch):
    m = _Model()
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **k: m)
    monkeypatch.setattr("services.privacy_mode.resolve_model_for_request", lambda x, u: (x, None))
    monkeypatch.setattr(service, "member_first_names", lambda: frozenset())
    _offer(monkeypatch, "house_state", "search_files")
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=HOUSE))
    return m


def _offer(monkeypatch, *names):
    offered = [s.definition for s in tools_mod.TOOL_SPECS if s.name in names]
    monkeypatch.setattr(loop, "prepare_llm_tools_for_request", lambda u: (offered, None))


def _ask(question=QUESTION, history=(), **kwargs):
    steps: list[dict] = []
    loop.ask(question, history=list(history), user_id="u1", on_step=steps.append, **kwargs)
    return steps


def _read(text: str) -> dict:
    return json.loads(text.split(loop.LOOKED_AT_THE_HOUSE)[1])


def test_core_reads_the_house_before_the_model_answers(model):
    steps = _ask()
    (sent,) = model.sent
    assert sent[-1]["content"].startswith(QUESTION)
    assert "Study Window (window): closed" in " ".join(_read(sent[-1]["content"])["things"])
    assert [(s["tool"], s["ran"]) for s in steps] == [("house_state", True)]


def test_a_streamed_answer_looks_too_and_shows_the_step(model):
    events = list(loop.ask_stream(QUESTION, history=[], user_id="u1"))
    assert _read(model.sent[0][-1]["content"])["things"]
    assert [e.data["tool"] for e in events if e.type == "step"] == ["house_state"]
    assert "".join(e.content for e in events if e.type == "text") == "ok"


def test_earlier_answers_in_the_chat_are_not_shown_again(model):
    history = [
        {"role": "user", "content": QUESTION},
        {"role": "assistant", "content": OLD},
        {"role": "user", "content": "A tip for tea?"},
        {"role": "assistant", "content": "Use fresh water."},
    ]
    _ask("Are the windows closed now?", history)
    sent = model.sent[0]
    assert "shed door" not in json.dumps(sent[:-1])
    assert [m["content"] for m in sent[:-1]] == [
        QUESTION,
        loop.EARLIER_HOUSE_ANSWER,
        "A tip for tea?",
        "Use fresh water.",
    ]
    assert history[1]["content"] == OLD  # only the model's copy


def test_an_earlier_answer_that_names_nothing_goes_too(model):
    history = [
        {"role": "user", "content": "Is the shed locked?"},
        {"role": "assistant", "content": "Alles bestens."},
    ]
    _ask("Is the shed locked?", history)
    assert model.sent[0][1]["content"] == loop.EARLIER_HOUSE_ANSWER


def test_a_long_mixed_answer_keeps_the_rest_in_the_summary(monkeypatch):
    long = "Knead the dough well. " * 40 + OLD
    got = _transcript(monkeypatch, long, [_step("house_state")])
    assert got.startswith(conv.HOUSE_ANSWER_NOTE) and "Knead" in got and "shed" not in got


def test_a_follow_up_skips_what_lumogis_put_in_the_chat(model):
    history = [
        {"role": "user", "content": QUESTION},
        {"role": "assistant", "content": OLD},
        {"role": "user", "content": "<lumogis_injected_context request_nonce='x'>\nhi\n"},
    ]
    assert _ask("and now?", history)
    assert "shed door" not in json.dumps(model.sent[0][:-1])


def test_a_chat_that_goes_on_from_a_summary_loses_its_old_states(model):
    seed = f"{conv.CONTINUE_SUMMARY_PREFIX}\nSummary: {OLD}\nTopics: tea"
    _ask(history=[{"role": "user", "content": seed}])
    assert "shed door" not in model.sent[0][0]["content"]
    assert "Topics: tea" in model.sent[0][0]["content"]


def test_other_questions_reach_the_model_as_they_are(model):
    history = [{"role": "assistant", "content": OLD}]
    assert _ask("A tip for tea?", history) == []
    assert [m["content"] for m in model.sent[0]] == [OLD, "A tip for tea?"]


@pytest.mark.parametrize("why", ["not offered", "no tools", "unreachable"])
def test_without_a_look_the_model_is_told_to_say_so(model, monkeypatch, why):
    kwargs = {}
    if why == "not offered":
        _offer(monkeypatch, "search_files")
    elif why == "no tools":
        kwargs["use_tools"] = False
    else:
        fakes.connect(monkeypatch, ha=fakes.FakeHA(states=HOUSE, fail={"/api": 500}))
    _ask(history=[{"role": "assistant", "content": OLD}], **kwargs)
    sent = model.sent[0]
    assert sent[-1]["content"] == QUESTION + loop.NOT_LOOKED_AT_THE_HOUSE
    assert "shed door" not in json.dumps(sent[:-1])


def test_a_household_without_home_assistant_notices_nothing(model, monkeypatch):
    fakes.connect(monkeypatch, ha_off=True)
    _offer(monkeypatch, "search_files")
    history = [{"role": "assistant", "content": OLD}]
    assert _ask("Is the alarm set?", history) == []
    assert [m["content"] for m in model.sent[0]] == [OLD, "Is the alarm set?"]


def test_a_connection_that_is_switched_off_still_lets_no_old_answer_pass(model, monkeypatch):
    fakes.connect(monkeypatch, ha_off=True, set_up=True)
    _offer(monkeypatch, "search_files")
    _ask(history=[{"role": "assistant", "content": OLD}])
    sent = model.sent[0]
    assert sent[-1]["content"] == QUESTION + loop.NOT_LOOKED_AT_THE_HOUSE
    assert "shed door" not in json.dumps(sent[:-1])


def test_a_failed_second_look_is_no_look(model, monkeypatch):
    replies = iter(['{"things":[],"not_found":["garage"]}', '{"error":"house_read_failed"}'])
    monkeypatch.setattr(loop, "run_tool", lambda *a, **k: next(replies))
    _ask("Ist das Garagentor offen?")
    assert model.sent[0][-1]["content"].endswith(loop.NOT_LOOKED_AT_THE_HOUSE)


def test_auto_never_sends_the_house_online(model):
    from services.routing import ToolRouteGuard

    _ask(route_guard=ToolRouteGuard(withhold=True))
    sent = json.dumps(model.sent[0])
    assert "Study Window" not in sent
    assert model.sent[0][-1]["content"].endswith(loop.NOT_LOOKED_AT_THE_HOUSE)


def test_settings_that_cannot_be_read_do_not_let_old_answers_pass(monkeypatch):
    def fail(*args):
        raise RuntimeError

    connection.clear_cache()
    monkeypatch.setattr(connection.credential_tiers, "household_get_record", fail)
    assert connection.house_set_up() is True
    monkeypatch.setattr(connection.credential_tiers, "household_get_record", lambda *a: None)
    assert connection.house_set_up() is False


def test_a_name_nothing_has_is_looked_for_among_everything(model):
    _ask("Ist das Garagentor offen?")
    assert _read(model.sent[0][-1]["content"])["things"]


def test_a_photo_question_is_about_the_photo(model, monkeypatch):
    monkeypatch.setattr(loop, "_images_for_effective_model", lambda *a, **k: [object()])
    monkeypatch.setattr(loop, "_image_part", lambda i: {"mime_type": "image/png", "data_b64": ""})
    monkeypatch.setattr(loop, "_read_only_base_tools", lambda u: [])
    _ask("Is this window closed?", question_images=[object()])
    assert model.sent[0][-1]["content"] == "Is this window closed?"


@pytest.mark.parametrize(
    "question, earlier, whole_house",
    [
        ("Is the window open?", None, False),
        ("Are our windows closed tonight?", None, False),
        ("Ist das Fenster zu?", None, False),
        ("and now?", "Is the window open?", False),
        ("Are all the windows closed?", None, True),
        ("and now?", "Are all the windows closed?", True),
        ("Is the attic window open?", None, True),
        ("Is the window in the attic closed?", None, True),
        ("Ist das Dachfenster offen?", None, True),
        ("Are the doors and windows closed?", None, True),
    ],
)
def test_at_a_speaker_only_a_bare_question_means_its_own_room(
    model, monkeypatch, question, earlier, whole_house
):
    rooms = registry.Registry(
        "full",
        {"study": "Study", "attic": "Attic"},
        {"binary_sensor.study_window": "study", "binary_sensor.attic_window": "attic"},
        area_aliases={},
    )
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=HOUSE), rooms=rooms)
    monkeypatch.setattr("services.speaker.tools.current_area", lambda: "study")
    history = [{"role": "user", "content": earlier}] if earlier else []
    _ask(question, history)
    body = _read(model.sent[0][-1]["content"])
    assert ("Attic Window" in " ".join(body["things"])) is whole_house
    # Nothing is said of the other windows when only one room was read.
    assert (CLOSED in body.get("note", "")) is whole_house


def test_a_task_lumogis_wrote_itself_is_no_question_about_the_house(model):
    from models.session_state import initial_session_state

    params = loop.SessionParams(
        user_id="u1", system="", tools=[], use_tools=True, model="m", auto_rag_point_ids=None
    )
    state_ = initial_session_state(
        messages=[{"role": "user", "content": QUESTION}], chain_budget=None
    )
    loop.run_tool_loop(params, state_, provider=model)
    assert model.sent[0][-1]["content"] == QUESTION


def test_the_read_counts_as_outside_text(model):
    from services.turn_taint import TurnProvenance

    provenance = TurnProvenance.for_chat(question=QUESTION, history=[], outside_texts=())
    _ask(provenance=provenance)
    assert provenance.has_outside


# --- "all windows are closed" --------------------------------------------------------------------


def _note(monkeypatch, *more, asked=("windows",), excluded=()):
    fakes.connect(monkeypatch, ha=fakes.FakeHA(states=[*HOUSE, *more]), excluded=excluded)
    return " ".join(service.read_state(list(asked)).notes)


def test_an_open_door_is_not_counted_as_a_window(monkeypatch):
    garden = state("binary_sensor.garden_door", "on", "Garden Door", dc="door")
    assert CLOSED in _note(monkeypatch, garden)
    assert CLOSED not in _note(monkeypatch, garden, asked=("doors",))


@pytest.mark.parametrize(
    "thing",
    [
        state("binary_sensor.loft_window", "on", "Loft Window", dc="window"),
        state("binary_sensor.loft_window", "unavailable", "Loft Window", dc="window"),
        state("binary_sensor.loft_window", "unknown", "Loft Window"),
        state("binary_sensor.kuechenfenster", "on", "Küchenfenster", dc="opening"),
        state("cover.dachfenster", "open", "Dachfenster"),
        state("binary_sensor.velux", "on", "Velux"),
        state("binary_sensor.garage_fenster", "on", "Garage Fenster", dc="opening"),
        state("cover.garage_dachfenster", "open", "Garage Dachfenster"),
        state("sensor.bathroom_window_handle", "tilted", "Bathroom Window Handle"),
    ],
)
def test_all_closed_is_never_said_of_a_window_that_may_be_open(monkeypatch, thing):
    assert CLOSED not in _note(monkeypatch, thing)


def test_all_closed_is_never_said_when_a_window_is_hidden(monkeypatch):
    window = state("binary_sensor.yard_window", "on", "Yard Window", dc="window")
    assert CLOSED not in _note(monkeypatch, window, excluded=("yard",))


def test_a_home_without_a_known_window_is_not_told_that_all_are_closed(monkeypatch):
    fakes.connect(
        monkeypatch,
        ha=fakes.FakeHA(states=[state("binary_sensor.mailbox", "off", "Mailbox", dc="opening")]),
    )
    assert CLOSED not in " ".join(service.read_state(["windows"]).notes)
