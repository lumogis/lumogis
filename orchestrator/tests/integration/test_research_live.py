# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Deep research's answer on real Postgres (LUM-48): from the chat message to the report in
the chat, a restart and a deleted chat. Skips when no Postgres is reachable."""

from __future__ import annotations

import os
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from tests.integration._pgguard import require_postgres

import config
from services import conversations as conv
from services import research
from services import research_runs as runs

SAID = "Which heat pump suits our house?"


@pytest.fixture
def ms(monkeypatch):
    try:
        from adapters.postgres_store import PostgresStore

        store = PostgresStore(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ.get("POSTGRES_USER", "lumogis"),
            password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
            dbname=os.environ.get("POSTGRES_DB", "lumogis"),
        )
        store.fetch_one("SELECT message_id FROM web_messages LIMIT 1")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres")
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(runs, "_runs", {})
    monkeypatch.setattr(runs.web_search, "availability", lambda _: "on")
    monkeypatch.setattr(runs, "model_ready", lambda _: True)
    return store


@pytest.fixture
def work(monkeypatch):
    """``research.run`` waiting for ``release``."""
    release, started, seen = threading.Event(), threading.Event(), []

    def run(question, *, user_id, go_on, progress):
        progress("reading", 2, 6)
        started.set()
        assert release.wait(10)
        seen.append(go_on())
        if not seen[-1]:
            raise research.Stopped
        return "The report [1](https://a.example/x)."

    monkeypatch.setattr(research, "run", run)
    yield release, started, seen
    release.set()
    _settle()


def _settle():
    until = time.monotonic() + 10
    while (runs._runs or runs._working.locked()) and time.monotonic() < until:
        time.sleep(0.02)


def _ask(client, cid):
    turn = client.post(
        "/api/v1/chat/completions",
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": SAID}],
            "stream": False,
            "research": True,
            "conversation_id": cid,
            "user_message_id": str(uuid.uuid4()),
        },
    )
    assert turn.status_code == 200, turn.text
    assert turn.json()["message"]["content"] == runs.STARTED
    return turn.json()["lumogis"]["conversation"]["assistant_message_id"]


def _content(ms, answer_id):
    row = ms.fetch_one("SELECT content FROM web_messages WHERE message_id = %s::uuid", (answer_id,))
    return None if row is None else row["content"]


def test_the_report_replaces_the_answer_in_the_chat(ms, work, monkeypatch):
    import main

    monkeypatch.setattr("services.memory.session_summary_model", lambda _: "gemma-standard")
    release, started, _ = work
    cid = str(uuid.uuid4())
    with TestClient(main.app) as client:
        answer_id = _ask(client, cid)

        def last():
            return client.get(f"/api/v1/conversations/{cid}").json()["messages"][-1]

        assert started.wait(10)
        assert last()["research"] == {"id": answer_id, "step": "reading", "done": 2, "total": 6}
        (step,) = last()["steps"]
        assert (step["label"], step["ran"]) == ("Deep research", True)
        assert conv.queue_chat_summary("default", cid, respect_retry_backoff=False) == "pending"
        release.set()
        _settle()
        assert last()["research"] is None
        assert last()["content"] == "The report [1](https://a.example/x)."


def test_a_queued_summary_stops_before_the_answer_of_a_run(ms, work, monkeypatch):
    import main

    monkeypatch.setattr("services.memory.session_summary_model", lambda _: "gemma-standard")
    release, *_ = work
    cid = str(uuid.uuid4())
    ids = conv.begin_turn(
        user_id="default",
        conversation_id=cid,
        user_message_id=str(uuid.uuid4()),
        after_message_id=None,
        question="hello",
        seed=[],
        model="Lumogis",
    )
    conv.finish_turn(
        user_id="default",
        conversation_id=cid,
        assistant_message_id=ids.assistant_message_id,
        content="hi",
        status="complete",
    )
    assert conv.queue_chat_summary("default", cid, respect_retry_backoff=False) == "queued"
    with TestClient(main.app) as client:
        _ask(client, cid)
        t = conv.load_transcript_for_summary("default", cid)  # what the queued job reads
        assert [m["content"] for m in t.messages] == ["hello", "hi", SAID]
        release.set()
        _settle()
        t = conv.load_transcript_for_summary("default", cid)
        assert t.messages[-1]["content"] == "The report [1](https://a.example/x)."


def test_a_restart_marks_an_answer_that_still_waits(ms):
    user = f"it-{uuid.uuid4().hex[:10]}"

    def saved(content):
        ids = conv.begin_turn(
            user_id=user,
            conversation_id=str(uuid.uuid4()),
            user_message_id=str(uuid.uuid4()),
            after_message_id=None,
            question=SAID,
            seed=[],
            model="Lumogis",
        )
        chat = conv.core_answer_chat(ms, user_id=user, message_id=ids.assistant_message_id)
        conv.finish_turn(
            user_id=user,
            conversation_id=chat,
            assistant_message_id=ids.assistant_message_id,
            content=content,
            status="complete",
        )
        return ids.assistant_message_id

    waiting, other = saved(runs.STARTED), saved(runs.STARTED + " And more.")
    conv.end_left_over(runs.STARTED, runs.RESTARTED)
    assert _content(ms, waiting) == runs.RESTARTED
    assert _content(ms, other) == runs.STARTED + " And more."
    assert conv.core_answer_chat(ms, user_id="someone-else", message_id=waiting) is None


def test_deleting_the_chat_ends_the_run(ms, work):
    import main

    release, _, seen = work
    cid = str(uuid.uuid4())
    with TestClient(main.app) as client:
        answer_id = _ask(client, cid)
        conv.delete_conversation("default", cid)
        release.set()
        _settle()
        assert seen == [False]
        assert runs._runs == {}
        assert _content(ms, answer_id) is None
