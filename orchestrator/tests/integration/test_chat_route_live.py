# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Chat router on real Postgres (LUM-878): saved routes and the history's label.

The route, the router, ``begin_turn`` / ``finish_turn``, the conversation read and the
history lookup run against the real tables (migration 099 applied). Retrieval, the
search tool's index and the model provider are faked as in ``tests/test_chat_route_api.py``.
Each turn here goes through ``POST /api/v1/chat/completions`` with conversation ids, so
the answers the router labels are the ones the next turn reads.

Skips, like the rest of this lane, when no Postgres is reachable
(``LUMOGIS_REQUIRE_INTEGRATION_DB=1`` makes that fatal in CI).
"""

from __future__ import annotations

import json
import os
import uuid

import loop
import pytest
from fastapi.testclient import TestClient
from models.llm import LLMToolCall
from services.routing import DataClass
from tests._task_models_support import install
from tests._task_models_support import set_policy
from tests.integration._pgguard import require_postgres
from tests.test_chat_route_api import CLAUDE_T
from tests.test_chat_route_api import EMAIL
from tests.test_chat_route_api import GEMMA_T
from tests.test_chat_route_api import LIB
from tests.test_chat_route_api import Providers
from tests.test_chat_route_api import _doc
from tests.test_chat_route_api import _hit
from tests.test_chat_route_api import _sse

import config
from services import conversations as conv
from services import routing

LONG_TEXT = "x " * 12000  # far past llama's plain-turn history share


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
        if not store.ping():
            raise RuntimeError("postgres ping failed")
        store.fetch_one("SELECT route_kept_local_seen FROM web_messages LIMIT 1")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres (migration 099 applied)")
    monkeypatch.setitem(config._instances, "metadata_store", store)
    return store


class Live:
    def __init__(self, client, ms, providers):
        self.client, self.ms, self.providers = client, ms, providers
        self.docs: list = []
        self.search: list = []
        self.chats: list[str] = []

    def turn(self, question="What is my balance?", *, cid=None, history=(), after=None, **extra):
        cid = cid or str(uuid.uuid4())
        if cid not in self.chats:
            self.chats.append(cid)
        body = {
            "model": "auto",
            "stream": True,
            "messages": [*history, {"role": "user", "content": question}],
            "conversation_id": cid,
            "user_message_id": str(uuid.uuid4()),
            "after_message_id": after,
            **extra,
        }
        resp = self.client.post("/api/v1/chat/completions", json=body)
        assert resp.status_code == 200, resp.text
        first = _sse(resp)[0]["lumogis"]
        return cid, first["route"], first["conversation"]["assistant_message_id"]

    def answer_row(self, cid, mid):
        return self.ms.fetch_one(
            "SELECT model, route_path, route_auto, route_kept_local_sent, route_kept_local_seen "
            "FROM web_messages WHERE conversation_id = %s::uuid AND message_id = %s::uuid",
            (cid, mid),
        )

    def forget(self):
        for cid in self.chats:
            self.ms.execute("DELETE FROM web_messages WHERE conversation_id = %s::uuid", (cid,))
            self.ms.execute(
                "DELETE FROM web_conversations WHERE conversation_id = %s::uuid", (cid,)
            )


@pytest.fixture
def live(ms, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-present")
    monkeypatch.setattr(
        "services.llm_connector_map.key_tier",
        lambda uid, env, *, snapshot=None: "env" if os.environ.get(env) else "none",
    )
    install(monkeypatch, models={"gemma-standard": GEMMA_T, "claude": CLAUDE_T})
    # Start-up reads the real database, which names no standard model: keep Gemma chosen.
    monkeypatch.setattr("services.standard_model.load_or_decide", lambda: True)
    set_policy(monkeypatch, "allow_cloud")
    monkeypatch.setattr("services.default_model.get_setting", lambda key, store: None)
    monkeypatch.setattr(config, "get_graph_mode", lambda: "disabled")
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **k: [])
    monkeypatch.setattr("actions.audit.write_audit", lambda entry, *a, **k: None)
    providers = Providers()
    monkeypatch.setattr(config, "get_llm_provider", providers.get)
    monkeypatch.setattr(loop, "prepare_llm_tools_for_request", lambda uid: (loop.TOOLS, None))
    monkeypatch.setattr("services.tools._check_permission", lambda *a, **k: True)
    import main

    with TestClient(main.app) as client:
        lv = Live(client, ms, providers)
        monkeypatch.setattr(
            "services.auto_rag.retrieve_document_context", lambda *a, **k: list(lv.docs)
        )
        monkeypatch.setattr(
            "services.search.semantic_search", lambda q, limit, user_id, **_: list(lv.search)
        )
        try:
            yield lv
        finally:
            lv.forget()


def _history(question, answer="answer"):
    return [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]


def test_migration_099_columns_and_check(ms):
    cols = {
        r["column_name"]: r
        for r in ms.fetch_all(
            "SELECT column_name, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'web_messages' AND column_name LIKE 'route_%%'"
        )
    }
    assert set(cols) == {
        "route_path",
        "route_auto",
        "route_kept_local_sent",
        "route_kept_local_seen",
    }
    assert cols["route_path"]["is_nullable"] == "YES"
    for name in ("route_auto", "route_kept_local_sent", "route_kept_local_seen"):
        assert cols[name]["is_nullable"] == "NO" and "false" in cols[name]["column_default"]


def test_a_switch_saves_the_kept_local_flag(live):
    cid, route1, a1 = live.turn(LONG_TEXT)
    assert route1["path"] == "local"
    live.docs = [_doc(EMAIL), _doc(LIB)]
    _, route2, a2 = live.turn(cid=cid, history=_history(LONG_TEXT), after=a1)
    assert route2["path"] == "local"
    assert route2["reasons"] == ["too_long_for_local", "kept_local:email"]
    assert live.providers.sent[-1][0] == "gemma-standard"
    row = live.answer_row(cid, a2)
    assert row["route_path"] == "local" and row["route_auto"] is True
    assert row["route_kept_local_seen"] is True and row["route_kept_local_sent"] is False


def test_a_long_chat_without_kept_local_goes_online_and_reopens_on_auto(live):
    cid, _, a1 = live.turn(LONG_TEXT)
    live.docs = [_doc(LIB)]
    _, route2, a2 = live.turn(cid=cid, history=_history(LONG_TEXT), after=a1)
    assert route2["path"] == "cloud" and route2["model"] == "claude"
    detail = live.client.get(f"/api/v1/conversations/{cid}").json()
    assert detail["model"] == "auto"
    last = detail["messages"][-1]
    assert last["model"] == "claude"
    assert last["route"] == {
        "path": "cloud",
        "auto": True,
        "model": "claude",
        "reasons": [],
        "kept_local_sent": False,
        "hidden_items": 0,
    }


def test_an_earlier_filed_email_keeps_a_long_history_local(live):
    live.docs = [_doc(EMAIL)]
    cid, route1, a1 = live.turn(LONG_TEXT)
    assert route1["path"] == "local"
    assert live.answer_row(cid, a1)["route_kept_local_seen"] is True
    live.docs = []
    _, route2, _ = live.turn(cid=cid, history=_history(LONG_TEXT), after=a1)
    assert route2["path"] == "local"
    assert route2["reasons"] == ["local_first", "kept_local:history"]
    assert all(model == "gemma-standard" for model, _ in live.providers.sent)


def test_a_tool_in_a_local_turn_marks_the_answer(live):
    live.search = [_hit(EMAIL)]
    live.providers.script = [LLMToolCall("1", "search_files", {"query": "balance"})]
    cid, route1, a1 = live.turn(LONG_TEXT)
    assert route1["path"] == "local"
    row = live.answer_row(cid, a1)
    assert row["route_kept_local_seen"] is True  # set by finish_turn, after the answer
    _, route2, _ = live.turn(cid=cid, history=_history(LONG_TEXT), after=a1)
    assert route2["reasons"] == ["local_first", "kept_local:history"]


def test_an_answer_saved_before_routing_keeps_the_history_local(live):
    cid = str(uuid.uuid4())
    live.chats.append(cid)
    ids = conv.begin_turn(
        user_id="default",
        conversation_id=cid,
        user_message_id=str(uuid.uuid4()),
        after_message_id=None,
        question=LONG_TEXT,
        seed=[],
        model="gemma-standard",
    )
    conv.finish_turn(
        user_id="default",
        conversation_id=cid,
        assistant_message_id=ids.assistant_message_id,
        content="answer",
        status="complete",
    )
    assert live.answer_row(cid, ids.assistant_message_id)["route_path"] is None
    _, route, _ = live.turn(cid=cid, history=_history(LONG_TEXT), after=ids.assistant_message_id)
    assert route["path"] == "local"
    assert route["reasons"] == ["local_first", "kept_local:unlabelled"]


def test_a_client_history_the_server_did_not_save_is_unlabelled(live):
    cid, _, a1 = live.turn("hello")
    history = [*_history("an earlier question"), *_history(LONG_TEXT)]
    _, route, _ = live.turn(cid=cid, history=history, after=a1)
    assert route["path"] == "local"
    assert route["reasons"] == ["local_first", "kept_local:unlabelled"]


def test_history_label_reads_only_the_callers_rows(ms):
    cid = str(uuid.uuid4())
    alice, bob = f"it-route-a-{uuid.uuid4().hex[:8]}", f"it-route-b-{uuid.uuid4().hex[:8]}"
    try:
        ids = conv.begin_turn(
            user_id=alice,
            conversation_id=cid,
            user_message_id=str(uuid.uuid4()),
            after_message_id=None,
            question="q",
            seed=[],
            model="gemma-standard",
            route=routing.RouteDecision(
                requested="auto",
                auto=True,
                model="gemma-standard",
                path="local",
                reasons=("local_first",),
                member_choice=False,
            ),
        )
        conv.finish_turn(
            user_id=alice,
            conversation_id=cid,
            assistant_message_id=ids.assistant_message_id,
            content="a",
            status="complete",
            kept_local_seen=True,
        )
        history = _history("q", "a")
        assert routing.history_label(alice, cid, history) == DataClass.history_kept_local
        # Bob names Alice's conversation id: none of her rows is read.
        assert routing.history_label(bob, cid, history) == DataClass.unlabelled
    finally:
        ms.execute("DELETE FROM web_messages WHERE conversation_id = %s::uuid", (cid,))
        ms.execute("DELETE FROM web_conversations WHERE conversation_id = %s::uuid", (cid,))


def test_a_fork_keeps_each_answers_route(live):
    live.docs = [_doc(EMAIL)]
    cid, _, a1 = live.turn("hello")
    resp = live.client.post(f"/api/v1/conversations/{cid}/fork", json={"message_id": a1})
    assert resp.status_code in (200, 201), resp.text
    new_id = resp.json()["conversation_id"]
    live.chats.append(new_id)
    rows = live.ms.fetch_all(
        "SELECT route_path, route_kept_local_seen FROM web_messages "
        "WHERE conversation_id = %s::uuid AND role = 'assistant'",
        (new_id,),
    )
    assert rows == [{"route_path": "local", "route_kept_local_seen": True}]
    json.dumps(rows)


def test_a_named_cloud_answer_whose_tool_sent_a_filed_email_is_flagged(live):
    live.search = [_hit(EMAIL)]
    live.providers.script = [LLMToolCall("1", "search_files", {"query": "balance"})]
    cid, route, a1 = live.turn(model="claude")
    assert route["path"] == "cloud" and route["kept_local_sent"] is False  # context only
    row = live.answer_row(cid, a1)
    assert row["route_kept_local_seen"] is True
    assert row["route_kept_local_sent"] is True  # the warning icon after the answer
    # An Auto answer that went online withholds the hit instead: nothing sent, no flag.
    cid2, _, a2 = live.turn(LONG_TEXT)
    live.providers.script = [LLMToolCall("2", "search_files", {"query": "balance"})]
    _, route3, a3 = live.turn(cid=cid2, history=_history(LONG_TEXT), after=a2)
    assert route3["path"] == "cloud"
    row3 = live.answer_row(cid2, a3)
    assert row3["route_kept_local_seen"] is True and row3["route_kept_local_sent"] is False


@pytest.mark.parametrize("wrote", [True, False])
def test_answered_here_reads_the_mark_on_cores_own_answers(ms, wrote):
    """LUM-1224: a report or offers, not a fixed sentence; never "private content"."""
    uid, cid = f"it-{uuid.uuid4().hex[:10]}", str(uuid.uuid4())
    ids = conv.begin_turn(
        user_id=uid,
        conversation_id=cid,
        user_message_id=str(uuid.uuid4()),
        after_message_id=None,
        question="q",
        seed=[],
        model=routing.CORE_MODEL,
        route=routing.RouteDecision(
            requested="auto",
            auto=True,
            model=routing.CORE_MODEL,
            path="local",
            reasons=(),
            member_choice=False,
        ),
    )
    mid = ids.assistant_message_id
    conv.finish_turn(
        user_id=uid,
        conversation_id=cid,
        assistant_message_id=mid,
        content="x",
        status="complete",
    )
    assert routing.answered_here(uid, cid) is False
    assert conv.replace_core_answer(ms, user_id=uid, message_id=mid, content="y", home_model=wrote)
    assert routing.answered_here(uid, cid) is wrote
    history = [{"role": "assistant", "content": "y"}]
    assert routing.history_label(uid, cid, history) is DataClass.history
    ms.execute("DELETE FROM web_conversations WHERE conversation_id = %s::uuid", (cid,))


# ── "Answer at home" keeps the chat home (LUM-1229) ──────────────────────────────


def _no_online(live) -> None:
    assert "claude" not in live.providers.built
    assert {model for model, _ in live.providers.sent} == {"gemma-standard"}


def _from_home(live):
    """A long chat whose second question, with a document found, is answered at home."""
    cid, _, a1 = live.turn(LONG_TEXT)
    live.docs = [_doc(LIB)]
    question_id = str(uuid.uuid4())
    _, route, a2 = live.turn(
        cid=cid, history=_history(LONG_TEXT), after=a1, stay_home=True, user_message_id=question_id
    )
    assert route["path"] == "local"
    return cid, a1, question_id, a2


def test_answer_at_home_keeps_the_chat_home(live):
    cid, _, _, a2 = _from_home(live)
    row = live.answer_row(cid, a2)
    assert row["route_kept_local_seen"] is True and row["route_kept_local_sent"] is False
    history = [*_history(LONG_TEXT), *_history("What is my balance?")]
    _, route, _ = live.turn(cid=cid, history=history, after=a2)
    assert route["path"] == "local"
    assert route["reasons"] == ["local_first", "kept_local:history"]
    _no_online(live)


def test_regenerating_an_answer_from_home_stays_home(live):
    cid, _, question_id, a2 = _from_home(live)
    _, route, a3 = live.turn(
        cid=cid, history=_history(LONG_TEXT), after=a2, replaces_message_id=question_id
    )
    assert route["path"] == "local"
    assert live.answer_row(cid, a3)["route_kept_local_seen"] is True
    _no_online(live)


def test_a_retry_of_a_stopped_first_question_keeps_the_mark(live):
    question_id = str(uuid.uuid4())
    cid, _, a1 = live.turn(LONG_TEXT, stay_home=True, user_message_id=question_id)
    live.ms.execute(
        "UPDATE web_messages SET content = '', status = 'stopped' "
        "WHERE conversation_id = %s::uuid AND message_id = %s::uuid",
        (cid, a1),
    )
    _, _, a2 = live.turn(LONG_TEXT, cid=cid, after=a1, replaces_message_id=question_id)
    assert live.answer_row(cid, a1) is None  # the blank version is deleted
    assert live.answer_row(cid, a2)["route_kept_local_seen"] is True
    live.docs = [_doc(LIB)]
    _, route, _ = live.turn(cid=cid, history=_history(LONG_TEXT), after=a2)
    assert route["path"] == "local"
    _no_online(live)


def test_a_fork_of_a_regenerated_first_answer_stays_home(live):
    question_id = str(uuid.uuid4())
    cid, _, a1 = live.turn(LONG_TEXT, stay_home=True, user_message_id=question_id)
    _, _, a2 = live.turn(LONG_TEXT, cid=cid, after=a1, replaces_message_id=question_id)
    resp = live.client.post(f"/api/v1/conversations/{cid}/fork", json={"message_id": a2})
    assert resp.status_code in (200, 201), resp.text
    new_id = resp.json()["conversation_id"]
    live.chats.append(new_id)
    leaf = live.client.get(f"/api/v1/conversations/{new_id}").json()["messages"][-1]
    live.docs = [_doc(LIB)]
    _, route, _ = live.turn(cid=new_id, history=_history(LONG_TEXT), after=leaf["message_id"])
    assert route["path"] == "local"
    assert route["reasons"] == ["local_first", "kept_local:history"]
    _no_online(live)


def test_replacing_an_unmarked_answer_leaves_the_new_one_unmarked(live):
    question_id = str(uuid.uuid4())
    cid, _, a1 = live.turn("hello", user_message_id=question_id)
    _, _, a2 = live.turn("hello", cid=cid, after=a1, replaces_message_id=question_id)
    assert live.answer_row(cid, a2)["route_kept_local_seen"] is False


def test_ask_online_after_answer_at_home_is_the_members_choice(live):
    cid, _, _, a2 = _from_home(live)
    history = [*_history(LONG_TEXT), *_history("What is my balance?")]
    _, route, a3 = live.turn(cid=cid, history=history, after=a2, route_hint="cloud")
    assert route["path"] == "cloud" and route["reasons"] == ["ask_online"]
    assert live.answer_row(cid, a3)["route_kept_local_sent"] is True


def _no_local_model(monkeypatch, *, certain=True):
    """No local model to pick; ``certain`` is False while Ollama is away."""
    monkeypatch.setattr(routing, "resolve_chat_local", lambda user_id, *, cache: None)
    monkeypatch.setattr(routing, "local_ai_absent", lambda: certain)


def _blank_failed(live, cid, mid):
    live.ms.execute(
        "UPDATE web_messages SET content = '', status = 'error' "
        "WHERE conversation_id = %s::uuid AND message_id = %s::uuid",
        (cid, mid),
    )


def test_an_online_retry_without_a_local_model_drops_the_carried_mark(live, monkeypatch):
    """Nothing here could answer later, so a mark would refuse every Auto question."""
    _no_local_model(monkeypatch)
    live.docs = [_doc(EMAIL)]
    question_id = str(uuid.uuid4())
    cid, _, a1 = live.turn(model="claude", user_message_id=question_id)
    assert live.answer_row(cid, a1)["route_kept_local_seen"] is True
    _blank_failed(live, cid, a1)
    _, route, a2 = live.turn(cid=cid, after=a1, replaces_message_id=question_id)
    assert route["path"] == "cloud" and route["reasons"] == ["no_local_model"]
    assert live.answer_row(cid, a2)["route_kept_local_seen"] is False
    live.docs = []
    history = _history("What is my balance?")
    _, route, _ = live.turn("And now?", cid=cid, history=history, after=a2)
    assert route["path"] == "cloud"


def test_a_retry_from_home_is_refused_once_the_local_model_is_gone(live, monkeypatch):
    question_id = str(uuid.uuid4())
    cid, _, a1 = live.turn(LONG_TEXT, stay_home=True, user_message_id=question_id)
    _blank_failed(live, cid, a1)
    _no_local_model(monkeypatch)
    resp = live.client.post(
        "/api/v1/chat/completions",
        json={
            "model": "auto",
            "stream": True,
            "messages": [{"role": "user", "content": LONG_TEXT}],
            "conversation_id": cid,
            "user_message_id": str(uuid.uuid4()),
            "after_message_id": a1,
            "replaces_message_id": question_id,
        },
    )
    assert resp.status_code == 503, resp.text
    assert resp.json()["detail"] == {"error": "kept_local_needs_local_model"}
    _no_online(live)


@pytest.mark.parametrize(
    "found, certain, marked",
    [(True, False, True), (False, False, True), (False, True, False)],
    ids=["local_model", "ollama_away", "no_model"],
)
def test_a_core_answer_at_home_marks_the_chat(live, monkeypatch, found, certain, marked):
    """A reminder is answered by Core. Where there is certainly no model here the web app
    sends the flag on ordinary turns, so it marks nothing there."""
    if not found:
        _no_local_model(monkeypatch, certain=certain)
    cid, _, mid = live.turn("remind me tomorrow at 9am to call the plumber", stay_home=True)
    assert live.answer_row(cid, mid)["model"] == routing.CORE_MODEL
    assert live.answer_row(cid, mid)["route_kept_local_seen"] is marked
    assert live.providers.sent == []
