# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Starting, stopping and ending research runs (LUM-48)."""

from __future__ import annotations

import logging
import threading
import time
import uuid

import pytest

from services import conversations
from services import research
from services import research_runs as runs


class Chats:
    """The answer rows as the run sees them."""

    def __init__(self) -> None:
        #: answer id -> {user, chat, content, streaming}
        self.answers: dict[str, dict] = {}
        #: answer ids that are not on the shown path
        self.off_path: set[str] = set()
        self.log: list[str] = []

    def add(self, user="anna", chat=None, streaming=False) -> str:
        answer_id = str(uuid.uuid4())
        chat = chat or str(uuid.uuid4())
        self.answers[answer_id] = {
            "user": user,
            "chat": chat,
            "content": runs.STARTED,
            "streaming": streaming,
        }
        return answer_id

    def chat_of(self, answer_id):
        return self.answers[answer_id]["chat"]

    def _own(self, user_id, message_id):
        row = self.answers.get(message_id)
        return row if row and row["user"] == user_id else None

    def core_answer_chat(self, ms, *, user_id, message_id):
        row = self._own(user_id, message_id)
        return row and row["chat"]

    def answer_is_streaming(self, ms, *, user_id, message_id):
        self.log.append("streaming?")
        row = self._own(user_id, message_id)
        return bool(row and row["streaming"])

    def replace_core_answer(self, ms, *, user_id, message_id, content, home_model):
        row = self._own(user_id, message_id)
        if row is None or row["streaming"]:
            return False
        self.log.append(f"write while registered={bool(runs._runs.get(user_id))}")
        row["content"] = content
        row["home_model"] = home_model
        return True

    def is_on_path(self, ms, *, user_id, conversation_id, leaf_id, message_id):
        return message_id not in self.off_path


class Research:
    """``research.run`` that waits until the test lets it go on, per question."""

    def __init__(self) -> None:
        self.started: dict[str, threading.Event] = {}
        self.release: dict[str, threading.Event] = {}
        self.outcome: dict[str, object] = {}
        self.went_on: dict[str, bool] = {}
        self.over = False  # the test is done: whatever still starts goes straight through

    def event(self, table, question):
        return table.setdefault(question, threading.Event())

    def run(self, question, *, user_id, go_on, progress):
        progress("reading", 1, 3)
        self.event(self.started, question).set()
        release = self.event(self.release, question)
        assert self.over or release.wait(5)
        self.went_on[question] = go_on()
        outcome = self.outcome.get(question, f"report on {question}")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def finish(self, question):
        self.event(self.release, question).set()

    def wait_start(self, question):
        assert self.event(self.started, question).wait(5)


def _settle():
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if not runs._runs and not runs._working.locked():
            return
        time.sleep(0.01)
    raise AssertionError("runs did not end")


@pytest.fixture
def world(monkeypatch):
    chats, work = Chats(), Research()
    monkeypatch.setattr(runs, "_runs", {})
    monkeypatch.setattr(runs, "_working", threading.Lock())
    monkeypatch.setattr(runs, "STREAM_PAUSE_S", 0.01)
    monkeypatch.setattr(runs, "WRITE_PAUSE_S", 0.01)
    monkeypatch.setattr(runs.config, "get_metadata_store", lambda: None)
    for name in ("core_answer_chat", "answer_is_streaming", "replace_core_answer", "is_on_path"):
        monkeypatch.setattr(conversations, name, getattr(chats, name))
    monkeypatch.setattr(research, "run", work.run)
    yield chats, work
    work.over = True
    for event in list(work.release.values()):
        event.set()
    _settle()


def _begin(user, question, answer_id):
    reply = runs.Reply(user, question=question)
    return reply.begin(answer_id), reply.started


def test_a_run_writes_its_report_before_it_leaves_the_registry(world):
    chats, work = world
    answer_id = chats.add()
    assert _begin("anna", "q", answer_id) == (runs.STARTED, True)
    work.wait_start("q")
    assert runs.active_in_chat("anna", chats.chat_of(answer_id)) == {
        answer_id: {"id": answer_id, "step": "reading", "done": 1, "total": 3}
    }
    assert runs.active_in_chat("ben", chats.chat_of(answer_id)) == {}
    work.finish("q")
    _settle()
    assert chats.answers[answer_id]["content"] == "report on q"
    assert chats.answers[answer_id]["home_model"] is True
    assert chats.log == ["streaming?", "write while registered=True"]


@pytest.mark.parametrize(
    ("outcome", "text"),
    [(research.NoReport(kind), text) for kind, text in runs.NO_REPORT.items()]
    + [(research.Stopped(), runs.STOPPED), (KeyError("secret words"), runs.NOT_STARTED)],
)
def test_every_ending_has_its_sentence(world, caplog, outcome, text):
    chats, work = world
    answer_id = chats.add()
    work.outcome["q"] = outcome
    with caplog.at_level(logging.DEBUG):
        _begin("anna", "q", answer_id)
        work.finish("q")
        _settle()
    assert chats.answers[answer_id]["content"] == text
    assert chats.answers[answer_id]["home_model"] is False  # nobody's model wrote it
    assert "secret words" not in caplog.text


def test_one_run_per_member_and_two_members_take_turns(world):
    chats, work = world
    first, again, other = chats.add(), chats.add(), chats.add("ben")
    _begin("anna", "a", first)
    work.wait_start("a")
    assert _begin("anna", "a2", again) == (runs.STILL_RESEARCHING, False)
    assert _begin("ben", "b", other) == (runs.STARTED, True)
    assert not work.event(work.started, "b").wait(0.3)
    assert runs._runs["ben"].step == "waiting"
    work.finish("a")
    work.wait_start("b")
    work.finish("b")
    _settle()
    assert chats.answers[first]["content"] == "report on a"
    assert chats.answers[other]["content"] == "report on b"


def test_stop_while_waiting(world):
    chats, work = world
    first, other = chats.add(), chats.add("ben")
    _begin("anna", "a", first)
    work.wait_start("a")
    _begin("ben", "b", other)
    assert runs.stop("ben", other) is True
    assert chats.answers[other]["content"] == runs.STOPPED
    assert "ben" not in runs._runs
    work.finish("a")
    _settle()
    assert "b" not in work.started


def test_stop_while_a_model_call_still_blocks(world):
    chats, work = world
    first, second = chats.add(), chats.add()
    _begin("anna", "a", first)
    work.wait_start("a")
    assert runs.stop("ben", first) is False
    assert runs.stop("anna", second) is False
    assert runs.stop("anna", first) is True
    assert chats.answers[first]["content"] == runs.STOPPED
    assert runs.stop("anna", first) is False

    assert _begin("anna", "b", second) == (runs.STARTED, True)
    assert not work.event(work.started, "b").wait(0.3)  # the old thread still works
    work.finish("a")
    work.wait_start("b")
    assert work.went_on["a"] is False
    assert chats.answers[first]["content"] == runs.STOPPED  # the late result is thrown away
    assert "anna" in runs._runs  # and the old thread does not free the new run's place
    work.finish("b")
    _settle()
    assert chats.answers[second]["content"] == "report on b"


def test_a_thread_that_cannot_start_frees_the_place(world, monkeypatch):
    chats, work = world

    def no_thread(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", no_thread)
    assert _begin("anna", "q", chats.add()) == (runs.NOT_STARTED, False)
    assert runs._runs == {}


def test_the_first_answer_still_streaming_at_the_end(world):
    chats, work = world
    answer_id = chats.add(streaming=True)
    _begin("anna", "q", answer_id)
    work.finish("q")
    deadline = time.monotonic() + 5
    while chats.log.count("streaming?") < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert chats.answers[answer_id]["content"] == runs.STARTED
    chats.answers[answer_id]["streaming"] = False
    _settle()
    assert chats.answers[answer_id]["content"] == "report on q"


def test_a_deleted_chat_ends_the_run_and_makes_room(world):
    chats, work = world
    first, second = chats.add(), chats.add()
    _begin("anna", "a", first)
    work.wait_start("a")
    del chats.answers[first]
    assert _begin("anna", "b", second) == (runs.STARTED, True)
    work.finish("a")
    work.wait_start("b")
    assert work.went_on["a"] is False
    work.finish("b")


def test_a_question_edited_away_is_stopped_and_the_new_one_starts(world):
    chats, work = world
    chat = str(uuid.uuid4())
    first, second = chats.add(chat=chat), chats.add(chat=chat)
    _begin("anna", "a", first)
    work.wait_start("a")
    runs.stop_replaced("anna", second)  # still on the path: it goes on
    assert not runs._runs["anna"].ended
    chats.off_path.add(first)
    assert _begin("anna", "b", second) == (runs.STARTED, True)
    assert chats.answers[first]["content"] == runs.STOPPED


def test_an_edit_in_another_chat_stops_nothing(world):
    chats, work = world
    first, elsewhere = chats.add(), chats.add()
    _begin("anna", "a", first)
    chats.off_path.add(first)
    runs.stop_replaced("anna", elsewhere)
    assert not runs._runs["anna"].ended


def test_the_registry_is_read_before_the_messages(monkeypatch):
    """A run that ends while the chat is read leaves the page asking again."""
    order = []
    monkeypatch.setattr(
        conversations, "_active_searches", lambda *_: order.append("searches") or {}
    )
    monkeypatch.setattr(
        conversations, "_active_research", lambda *_: order.append("research") or {}
    )
    monkeypatch.setattr(conversations, "_chat_rows", lambda *_: order.append("messages") or [])
    monkeypatch.setattr(conversations, "_recheck_source_documents", lambda *_: None)
    monkeypatch.setattr(conversations, "_fetch_shared_session_ids", lambda _: set())

    class Store:
        def fetch_one(self, query, params=()):
            return {
                "session_id": params[0],
                "summary": "",
                "topics": [],
                "entities": [],
                "scope": "personal",
                "updated_at": None,
                "user_id": "anna",
                "published_from": None,
            }

        def fetch_all(self, *_):
            return []

    monkeypatch.setattr(conversations.config, "get_metadata_store", Store)
    from auth import UserContext

    try:
        conversations.get_conversation(UserContext(user_id="anna"), str(uuid.uuid4()))
    except Exception:  # noqa: BLE001 - only the order of the reads counts here
        pass
    assert order[:3] == ["searches", "research", "messages"]


@pytest.mark.parametrize(
    ("level", "saved", "files", "ready", "question", "text"),
    [
        ("on", False, False, True, "q", runs.NEEDS_SAVED_CHAT),
        ("on", True, True, True, "q", runs.NO_FILES),
        ("off", True, False, True, "q", runs.SEARCH_OFF),
        ("privacy_level", True, False, True, "q", runs.LOCAL_ONLY),
        ("on", True, False, False, "q", runs.NO_MODEL),
        ("on", True, False, True, "q" * 2001, runs.TOO_LONG),
    ],
)
def test_what_is_refused_before_a_run(monkeypatch, level, saved, files, ready, question, text):
    monkeypatch.setattr(runs.web_search, "availability", lambda _: level)
    monkeypatch.setattr(runs, "model_ready", lambda _: ready)
    reply = runs.answer("anna", question, saved=saved, has_files=files)
    assert (reply.begin("x"), reply.started) == (text, False)


@pytest.mark.parametrize(
    ("refused", "tested", "ready"),
    [(None, True, True), (None, False, False), ("not_on_box", True, False)],
)
def test_the_model_must_be_at_home_and_tested(monkeypatch, refused, tested, ready):
    monkeypatch.setattr(runs, "resolve_task_model", lambda task, user_id: "m")
    monkeypatch.setattr(runs, "refusal", lambda _: refused)
    monkeypatch.setattr(runs.config, "is_research_tested", lambda _: tested)
    assert runs.model_ready("anna") is ready


def test_end_left_over_never_raises(monkeypatch, caplog):
    def broken():
        raise RuntimeError("no database")

    monkeypatch.setattr(conversations.config, "get_metadata_store", broken)
    conversations.end_left_over(runs.STARTED, runs.RESTARTED)
    assert "end_left_over: failed (RuntimeError)" in caplog.text
