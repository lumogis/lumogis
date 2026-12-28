# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""How an answer was made, on a real Postgres (LUM-1013, I1-I4).

I1 migration 093 and its two CHECKs, I2 the writer and reader round trip through the real
UPDATE, I3 export then import into a new member (``source_refs`` was silently lost here
before this change: a Python list is not adapted to jsonb), I4 deleting a chat takes its
answers, thinking included, with it (the ``ON DELETE CASCADE``). The in-memory fakes cannot
model a CHECK violation or a cascade, so these are the proof of both.

Skips when Postgres is unreachable on a laptop; **fails** where CI sets
``LUMOGIS_REQUIRE_INTEGRATION_DB=1``.
"""

# ruff: noqa: E501  (SQL literals)

from __future__ import annotations

import json
import os
import uuid
import zipfile
from pathlib import Path

import pytest
from auth import UserContext
from tests.integration._pgguard import require_postgres

import config
from services import conversations as conv
from services import user_export
from services import users as users_svc

PW = "verylongpassword12"
_MIG = (
    Path(__file__).resolve().parents[3]
    / "postgres"
    / "migrations"
    / "093-web-messages-thinking-steps.sql"
)
STEP = {
    "kind": "tool",
    "label": "Searched your files",
    "tool": "search_files",
    "write": False,
    "ran": True,
}
DOC_STEP = {"kind": "documents", "label": "Searched your documents", "count": 2}
REFS = [
    {
        "chunk_index": 0,
        "file_path": "/w/u/a.pdf",
        "score": 0.5,
        "score_kind": "rerank",
        "document_id": 7,
    }
]


@pytest.fixture(scope="module")
def pg_available():
    from adapters.postgres_store import PostgresStore

    try:
        store = PostgresStore(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ.get("POSTGRES_USER", "lumogis"),
            password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
            dbname=os.environ.get("POSTGRES_DB", "lumogis"),
        )
        if not store.ping():
            raise RuntimeError("postgres ping failed")
        store.fetch_one("SELECT thinking, steps FROM web_messages LIMIT 1")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres (migration 093 applied)")
    yield store
    store.close()


@pytest.fixture
def ms(pg_available, monkeypatch, tmp_path):
    monkeypatch.setitem(config._instances, "metadata_store", pg_available)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "chat-thinking-live-secret")
    monkeypatch.setattr(user_export, "_USER_EXPORT_DIR", tmp_path)
    return pg_available


def _id() -> str:
    return str(uuid.uuid4())


def _uid() -> str:
    return f"th-live-{uuid.uuid4().hex[:12]}"


def _turn(user_id: str, cid: str, *, finish: bool = True, **finish_kw):
    ids = conv.begin_turn(
        user_id=user_id,
        conversation_id=cid,
        user_message_id=_id(),
        after_message_id=None,
        question="What is 17*23?",
        seed=[],
        model="llama",
    )
    if finish:
        conv.finish_turn(
            user_id=user_id,
            conversation_id=cid,
            assistant_message_id=ids.assistant_message_id,
            content="391",
            status="complete",
            **finish_kw,
        )
    return ids


def _drop_chat(ms, cid: str) -> None:
    # SCOPE-EXEMPT: test teardown of rows this module created (cascade removes the messages).
    ms.execute("DELETE FROM web_conversations WHERE conversation_id = %s::uuid", (cid,))


def _answer(ms, user_id: str, cid: str | None = None):
    return ms.fetch_one(
        # SCOPE-EXEMPT: test read of the rows this module created.
        "SELECT content, status, model, thinking, steps, source_refs FROM web_messages "
        "WHERE user_id = %s AND role = 'assistant'"
        + (" AND conversation_id = %s::uuid" if cid else ""),
        (user_id, cid) if cid else (user_id,),
    )


def test_i1_columns_exist_and_the_checks_bite(ms):
    cols = {
        r["column_name"]: r["data_type"]
        for r in ms.fetch_all(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name = 'web_messages' AND column_name IN ('thinking', 'steps')"
        )
    }
    assert cols == {"thinking": "text", "steps": "jsonb"}
    names = {
        r["conname"]
        for r in ms.fetch_all(
            "SELECT conname FROM pg_constraint WHERE conname IN "
            "('web_messages_thinking_len', 'web_messages_steps_array')"
        )
    }
    assert names == {"web_messages_thinking_len", "web_messages_steps_array"}

    u, cid = _uid(), _id()
    try:
        ids = _turn(u, cid, finish=False)
        mid = ids.assistant_message_id

        def put(thinking=None, steps=None):
            ms.execute(
                "UPDATE web_messages SET thinking = %s, steps = %s::jsonb WHERE message_id = %s::uuid",
                (thinking, None if steps is None else json.dumps(steps), mid),
            )

        put("t" * 32_001)  # the 32,000 cap plus the ellipsis
        put(steps=[{"i": n} for n in range(20)])
        with pytest.raises(Exception) as exc:
            put("t" * 32_002)
        assert "web_messages_thinking_len" in str(exc.value)
        with pytest.raises(Exception) as exc:
            put(steps=[{"i": n} for n in range(21)])
        assert "web_messages_steps_array" in str(exc.value)
        with pytest.raises(Exception) as exc:
            put(steps={"not": "an array"})
        assert "web_messages_steps_array" in str(exc.value)
        # NULL means "nothing to show" and always passes
        put(None, None)
    finally:
        _drop_chat(ms, cid)


def test_i1_the_migration_is_idempotent(ms):
    sql = _MIG.read_text()
    ms.execute(sql)
    ms.execute(sql)  # a second run is a no-op, as the runner may re-apply it
    n = ms.fetch_one(
        "SELECT count(*) AS n FROM pg_constraint WHERE conname IN "
        "('web_messages_thinking_len', 'web_messages_steps_array')"
    )["n"]
    assert n == 2  # one of each, not two of each


def test_i2_finish_turn_saves_and_get_conversation_returns(ms):
    u, cid = _uid(), _id()
    try:
        _turn(u, cid, thinking="17*20 is 340, 17*3 is 51.", steps=[DOC_STEP, STEP], model="other")
        row = _answer(ms, u, cid)
        assert (row["content"], row["status"], row["model"]) == ("391", "complete", "other")
        assert row["thinking"] == "17*20 is 340, 17*3 is 51."
        assert [s["label"] for s in row["steps"]] == [
            "Searched your documents",
            "Searched your files",
        ]

        detail = conv.get_conversation(UserContext(user_id=u), cid)
        answer = detail.messages[-1]
        assert answer.role == "assistant" and answer.model == "other"
        assert answer.thinking == "17*20 is 340, 17*3 is 51."
        assert [(s.kind, s.label) for s in answer.steps] == [
            ("documents", "Searched your documents"),
            ("tool", "Searched your files"),
        ]
        assert answer.steps[0].count == 2 and answer.steps[1].tool == "search_files"
        # the question row has neither
        assert detail.messages[0].thinking is None and detail.messages[0].steps is None
    finally:
        _drop_chat(ms, cid)


def test_i2_a_plain_turn_keeps_the_begin_turn_model_and_has_no_display_data(ms):
    u, cid = _uid(), _id()
    try:
        _turn(u, cid)
        row = _answer(ms, u, cid)
        assert row["model"] == "llama" and row["thinking"] is None and row["steps"] is None
        answer = conv.get_conversation(UserContext(user_id=u), cid).messages[-1]
        assert answer.thinking is None and answer.steps is None
    finally:
        _drop_chat(ms, cid)


def test_i2_nul_in_thinking_and_a_bad_step_do_not_cost_the_answer(ms):
    """Postgres refuses ``\\x00`` in TEXT and jsonb; the writer strips it, so the answer saves."""
    u, cid = _uid(), _id()
    try:
        _turn(u, cid, thinking="a\x00b", steps=[{**STEP, "label": "x\x00y"}, {"kind": "nope"}])
        row = _answer(ms, u, cid)
        assert row["status"] == "complete" and row["content"] == "391"
        assert row["thinking"] == "ab"
        assert [s["label"] for s in row["steps"]] == ["xy"]
    finally:
        _drop_chat(ms, cid)


def test_i2_oversize_thinking_still_saves_the_answer(ms, monkeypatch):
    """If a value did reach the CHECK, the second attempt saves the answer without it."""
    u, cid = _uid(), _id()
    monkeypatch.setattr(conv, "_FINISH_RETRY_DELAY_S", 0)
    # Bypass the writer's own cleaning so the real CHECKs are what refuses the first attempt.
    monkeypatch.setattr(
        conv, "_clean_display", lambda thinking, steps: ("t" * 40_000, json.dumps([STEP] * 25))
    )
    try:
        _turn(u, cid, thinking="x", steps=[STEP], model="other")
        row = _answer(ms, u, cid)
        assert row["status"] == "complete" and row["content"] == "391"
        assert row["thinking"] is None and row["steps"] is None
        assert row["model"] == "other"
    finally:
        _drop_chat(ms, cid)


def test_i3_export_then_import_restores_source_refs_thinking_and_steps(ms):
    src = users_svc.create_user(f"{_uid()}@home.lan", PW, "user")
    new_id = None
    cid = _id()
    try:
        _turn(
            src.id,
            cid,
            source_refs=REFS,
            thinking="my reasoning",
            steps=[DOC_STEP, STEP],
            model="other",
        )
        data, name = user_export.export_user(src.id)
        archive = user_export._USER_EXPORT_DIR / name
        archive.write_bytes(data)
        with zipfile.ZipFile(archive) as zf:
            rows = json.loads(zf.read("postgres/web_messages.json"))
        exported = [r for r in rows if r["role"] == "assistant"]
        assert exported and exported[0]["thinking"] == "my reasoning"
        assert exported[0]["source_refs"] == REFS and len(exported[0]["steps"]) == 2

        # Ids are kept on import (primary keys), so import into "another instance": the
        # source's chat is gone first, as it is after a restore onto a fresh install.
        _drop_chat(ms, cid)
        receipt = user_export.import_user(archive, f"{_uid()}@home.lan", PW)
        new_id = receipt.new_user_id
        row = _answer(ms, new_id)
        assert row is not None, "the imported answer must exist (a skipped row is the old bug)"
        assert row["content"] == "391" and row["model"] == "other"
        assert row["thinking"] == "my reasoning"
        assert [s["label"] for s in row["steps"]] == [
            "Searched your documents",
            "Searched your files",
        ]
        # Library documents are not in this chat's export, so their numbers are dropped.
        assert row["source_refs"] == [
            {**r, "document_id": None} if r.get("document_id") else r for r in REFS
        ]
    finally:
        _drop_chat(ms, cid)
        users_svc.delete_user(src.id)
        if new_id:
            users_svc.delete_user(new_id)
            # SCOPE-EXEMPT: test teardown of the imported member's chats.
            ms.execute("DELETE FROM web_conversations WHERE user_id = %s", (new_id,))


def test_i4_deleting_a_chat_removes_its_answers_with_their_thinking(ms):
    u, cid = _uid(), _id()
    try:
        _turn(u, cid, thinking="private reasoning", steps=[STEP])
        n = ms.fetch_one(
            "SELECT count(*) AS n FROM web_messages WHERE conversation_id = %s::uuid", (cid,)
        )["n"]
        assert n == 2
        _drop_chat(ms, cid)  # the row delete the purge ends in; the FK cascades
        n = ms.fetch_one(
            "SELECT count(*) AS n FROM web_messages WHERE conversation_id = %s::uuid", (cid,)
        )["n"]
        assert n == 0
    finally:
        _drop_chat(ms, cid)
