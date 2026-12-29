# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Chat price checks on real Postgres (LUM-1211): the table, the SQL and the whole way from
a chat message to the saved answer. Skips when no Postgres is reachable."""

from __future__ import annotations

import os
import threading
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
from auth import UserContext
from fastapi.testclient import TestClient
from models.privacy_mode import InstancePrivacyMode
from tests.integration._pgguard import require_postgres

import config
from services import conversations as conv
from services import market_chat
from services import market_searches as m

SAID = "check prices for a drone on eBay"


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
        store.fetch_one("SELECT id FROM browser_searches LIMIT 1")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres (migration 139 applied)")
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    # A level that allows lookups, without writing to the shared settings table.
    monkeypatch.setattr(
        "services.privacy_mode._load_instance_mode",
        lambda _: InstancePrivacyMode.ALLOW_LOOKUPS,
    )
    monkeypatch.setattr(m, "_asked", {})
    monkeypatch.setattr(m, "_offered", {})
    return store


def _id() -> str:
    return str(uuid.uuid4())


def _uid() -> str:
    return f"it-{uuid.uuid4().hex[:10]}"


def _answer(user_id, cid=None, content="working on it") -> tuple[str, str]:
    """A saved turn whose answer Core wrote; returns (chat id, answer id)."""
    cid = cid or _id()
    ids = conv.begin_turn(
        user_id=user_id,
        conversation_id=cid,
        user_message_id=_id(),
        after_message_id=None,
        question=SAID,
        seed=[],
        model="Lumogis",
    )
    conv.finish_turn(
        user_id=user_id,
        conversation_id=cid,
        assistant_message_id=ids.assistant_message_id,
        content=content,
        status="complete",
    )
    return cid, ids.assistant_message_id


def _content(ms, answer_id) -> str:
    row = ms.fetch_one("SELECT content FROM web_messages WHERE message_id = %s::uuid", (answer_id,))
    return row["content"]


def test_from_the_chat_message_to_the_saved_answer(ms):
    import main

    cid = _id()
    with TestClient(main.app) as client:
        assert client.post("/api/v1/browser/searches/take", json={"sites": ["ebay"]}).json() == {
            "search": None
        }
        turn = client.post(
            "/api/v1/chat/completions",
            json={
                "model": "auto",
                "messages": [{"role": "user", "content": SAID}],
                "stream": False,
                "conversation_id": cid,
                "user_message_id": _id(),
            },
        )
        assert turn.status_code == 200, turn.text
        asked = market_chat.asking(market_chat.Request("ebay", "drone"))
        assert turn.json()["message"]["content"] == asked

        def detail():
            return client.get(f"/api/v1/conversations/{cid}").json()["messages"][-1]

        assert detail()["content"] == asked
        assert detail()["search"]["state"] == "waiting"

        found = client.post("/api/v1/browser/searches/take", json={"sites": ["ebay"]}).json()
        search_id = found["search"]["id"]
        url = f"/api/v1/browser/searches/{search_id}"
        assert client.post(f"{url}/alive", json={"done": 1, "total": 3}).json() == {"go_on": True}
        assert detail()["search"] == {
            "id": search_id,
            "state": "running",
            "site": "ebay",
            "done": 1,
            "total": 3,
        }
        offer = {
            "title": "Drone\x00 one",
            "price_text": "AU $90",
            "price": 90,
            "links": ["https://www.ebay.com.au/itm/5"],
            "warnings": [],
        }
        result = {"ending": "done", "offers": [offer], "left_out": {}}
        assert client.post(f"{url}/result", json=result).status_code == 204
        last = detail()
        assert last["search"] is None
        assert "1. AU $90 · " in last["content"]
        assert "[Open offer](https://www.ebay.com.au/itm/5)" in last["content"]
        assert client.post(f"{url}/result", json=result).status_code == 404

        cleaned = client.post("/api/v1/chat/cleaned", json={"model": "x", "question": SAID})
        assert cleaned.json()["state"] == "core_command", cleaned.text


def test_the_owner_alone_sees_the_search_and_settle_ends_it(ms):
    owner = _uid()
    cid, answer_id = _answer(owner)
    assert m.create(owner, answer_id, "gumtree", "bike", 100)
    assert m.active_in_chat(_uid(), cid) == {}
    ms.execute(
        "UPDATE browser_searches SET created_at = %s WHERE user_id = %s",
        (datetime.now(timezone.utc) - timedelta(minutes=11), owner),
    )
    detail = conv.get_conversation(UserContext(user_id=owner), cid)
    assert detail.messages[-1].search is None
    assert detail.messages[-1].content == market_chat.never_started("gumtree")


def test_one_active_search_per_member_and_move(ms):
    u, other = _uid(), _uid()
    _, first = _answer(u)
    cid2, second = _answer(u)
    assert m.create(u, first, "ebay", "drone", 99.5)
    assert not m.create(u, second, "ebay", "kayak", None)
    assert not m.create(other, second, "ebay", "drone", None)  # not their answer
    found = m.active(u, second)
    assert found["same_chat"] is False and float(found["max_price"]) == 99.5
    assert not m.move(other, str(found["id"]), first, second, market_chat.MOVED)
    assert m.move(u, str(found["id"]), first, second, market_chat.MOVED)
    assert _content(ms, first) == market_chat.MOVED
    assert m.active_in_chat(u, cid2)[second]["state"] == "waiting"


def test_another_member_cannot_touch_a_search(ms):
    u, other = _uid(), _uid()
    _, answer_id = _answer(u)
    assert m.create(u, answer_id, "ebay", "drone", None)
    assert m.take(other, ["ebay"]) is None
    search_id = m.take(u, ["ebay"])["id"]
    assert m.heartbeat(other, search_id, 1, 1) is False
    assert m.running(other, search_id) is None
    assert m.finish(other, search_id, "theirs", home_model=True) is False
    assert m.stop(other, search_id) is False
    assert _content(ms, answer_id) == "working on it"
    assert m.heartbeat(u, search_id, 1, 1) is True


def test_two_takes_at_once_give_the_search_once(ms):
    u = _uid()
    _, answer_id = _answer(u)
    assert m.create(u, answer_id, "ebay", "drone", None)
    start, got = threading.Barrier(2), []

    def take():
        start.wait()
        got.append(m.take(u, ["ebay"]))

    threads = [threading.Thread(target=take) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(g is None for g in got) == [False, True]


def test_the_answer_and_the_end_are_one_write(ms, monkeypatch):
    u = _uid()
    _, answer_id = _answer(u)
    assert m.create(u, answer_id, "ebay", "drone", None)
    search_id = m.take(u, ["ebay"])["id"]

    def boom(*_, **__):
        raise RuntimeError("no write")

    monkeypatch.setattr(conv, "replace_core_answer", boom)
    with pytest.raises(RuntimeError):
        m.finish(u, search_id, "prices", home_model=True)
    assert m.running(u, search_id) is not None


def test_only_a_finished_answer_of_core_is_replaced(ms):
    u = _uid()
    cid, answer_id = _answer(u)
    assert (
        conv.replace_core_answer(
            ms, user_id=_uid(), message_id=answer_id, content="x", home_model=False
        )
        is False
    )
    ms.execute(
        "UPDATE web_messages SET model = 'gemma-standard' WHERE message_id = %s::uuid", (answer_id,)
    )
    assert (
        conv.replace_core_answer(ms, user_id=u, message_id=answer_id, content="x", home_model=False)
        is False
    )
    assert _content(ms, answer_id) == "working on it"


def test_deleting_the_chat_deletes_the_search(ms):
    u = _uid()
    cid, answer_id = _answer(u)
    assert m.create(u, answer_id, "ebay", "drone", None)
    conv.delete_conversation(u, cid)
    assert ms.fetch_all("SELECT id FROM browser_searches WHERE user_id = %s", (u,)) == []


def test_an_ended_search_writes_nothing_more(ms):
    """A result and ``settle`` at the same moment: only ``running`` rows take one."""
    u = _uid()
    _, answer_id = _answer(u)
    assert m.create(u, answer_id, "ebay", "drone", None)
    search_id = str(m.active(u, answer_id)["id"])
    assert m.finish(u, search_id, "not taken yet", home_model=True) is False
    assert m.take(u, ["ebay"])
    assert m.finish(u, search_id, "prices", home_model=True) is True
    assert m.finish(u, search_id, "late", home_model=True) is False
    assert _content(ms, answer_id) == "prices"


def test_a_result_waits_for_an_answer_that_is_still_streaming(ms):
    u, cid = _uid(), _id()
    ids = conv.begin_turn(
        user_id=u,
        conversation_id=cid,
        user_message_id=_id(),
        after_message_id=None,
        question=SAID,
        seed=[],
        model="Lumogis",
    )
    answer_id = ids.assistant_message_id
    assert m.create(u, answer_id, "ebay", "drone", None)
    search_id = m.take(u, ["ebay"])["id"]
    with pytest.raises(m.AnswerStillBeingWritten):
        m.finish(u, search_id, "prices", home_model=True)
    assert m.running(u, search_id) is not None
    conv.finish_turn(
        user_id=u,
        conversation_id=cid,
        assistant_message_id=answer_id,
        content="working on it",
        status="complete",
    )
    assert m.finish(u, search_id, "prices", home_model=True) is True
    assert _content(ms, answer_id) == "prices"


def test_an_edited_question_is_off_the_shown_path(ms):
    u = _uid()
    cid, first = _answer(u)
    assert m.create(u, first, "ebay", "drone", None)
    question = ms.fetch_one(
        "SELECT parent_message_id AS id FROM web_messages WHERE message_id = %s::uuid", (first,)
    )
    edited = conv.begin_turn(
        user_id=u,
        conversation_id=cid,
        user_message_id=_id(),
        after_message_id=first,
        replaces_message_id=str(question["id"]),
        question="check prices for a kayak on eBay",
        seed=[],
        model="Lumogis",
    )
    search = m.active(u, edited.assistant_message_id)
    assert search["same_chat"] and not search["stop_wanted"]
    assert not m.on_shown_path(u, search, edited.assistant_message_id)
    assert m.on_shown_path(u, search, first)


def test_stop_while_streaming_is_noted_and_the_search_is_not_handed_out(ms):
    u, cid = _uid(), _id()
    ids = conv.begin_turn(
        user_id=u,
        conversation_id=cid,
        user_message_id=_id(),
        after_message_id=None,
        question=SAID,
        seed=[],
        model="Lumogis",
    )
    answer_id = ids.assistant_message_id
    assert m.create(u, answer_id, "ebay", "drone", None)
    search_id = str(m.active(u, answer_id)["id"])
    assert m.stop(u, search_id) is True
    assert m.take(u, ["ebay"]) is None
    conv.finish_turn(
        user_id=u,
        conversation_id=cid,
        assistant_message_id=answer_id,
        content="working on it",
        status="complete",
    )
    m.settle(u)
    assert m.active(u, answer_id) is None
    assert _content(ms, answer_id) == market_chat.STOPPED_BEFORE


def test_replacing_the_question_ends_its_search(ms):
    from routes.api_v1.chat import TurnIdsIn
    from routes.api_v1.chat import _begin_turn_or_http

    u = _uid()
    cid, first = _answer(u)
    assert m.create(u, first, "ebay", "drone", None)
    question = ms.fetch_one(
        "SELECT parent_message_id AS id FROM web_messages WHERE message_id = %s::uuid", (first,)
    )
    _begin_turn_or_http(
        user_id=u,
        ids=TurnIdsIn(cid, _id(), first, str(question["id"])),
        question="how do drones fly?",
        seed=[],
        model="Lumogis",
    )
    assert m.active_in_chat(u, cid) == {}
    assert _content(ms, first) == market_chat.STOPPED_BEFORE


def test_the_summary_waits_for_the_search(ms, monkeypatch):
    monkeypatch.setattr("services.memory.session_summary_model", lambda _: "gemma-standard")
    u = _uid()
    cid, answer_id = _answer(u)
    assert m.create(u, answer_id, "ebay", "drone", None)
    assert conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "pending"
    search_id = m.take(u, ["ebay"])["id"]
    assert m.finish(u, search_id, "prices", home_model=True) is True
    assert conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "queued"


def test_a_queued_summary_stops_before_the_answer_of_a_search(ms, monkeypatch):
    monkeypatch.setattr("services.memory.session_summary_model", lambda _: "gemma-standard")
    u = _uid()
    cid, first = _answer(u, content="hello")
    assert conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "queued"
    _, answer_id = _answer(u, cid)
    assert m.create(u, answer_id, "ebay", "drone", None)

    t = conv.load_transcript_for_summary(u, cid)  # what the queued job reads
    assert "working on it" not in [x["content"] for x in t.messages]
    assert t.settled_count == 3

    assert m.finish(u, m.take(u, ["ebay"])["id"], "prices", home_model=True) is True
    t = conv.load_transcript_for_summary(u, cid)
    assert t.messages[-1]["content"] == "prices" and t.settled_count == 4


def test_a_lookup_that_fails_does_not_fail_the_summary(ms, monkeypatch):
    def fail(*_):
        raise RuntimeError("no")

    monkeypatch.setattr(m, "active_in_chat", fail)
    u = _uid()
    cid, _first = _answer(u, content="hello")
    assert conv.load_transcript_for_summary(u, cid).settled_count == 2
