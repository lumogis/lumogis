# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Archiving a chat: off every chat list and nothing else (real Postgres scratch database).

The routes are proved in ``test_api_v1_conversation_tools.py``.
"""

from __future__ import annotations

import uuid

import pytest
from auth import UserContext
from tests._chat_attachments_db import prepare_env
from tests._chat_attachments_db import scratch_attachments_db

from services import chat_search
from services import conversations as conv


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def db(monkeypatch, tmp_path, store):
    prepare_env(monkeypatch, tmp_path, store)
    store.execute("TRUNCATE sessions, purged_conversations, projects CASCADE")
    store.execute("TRUNCATE web_conversations CASCADE")
    store.execute("TRUNCATE users")
    store.execute("INSERT INTO users (id) VALUES ('alice'), ('bob')")
    monkeypatch.setattr(conv, "_LIVE_ANSWERS", set())
    monkeypatch.setattr(chat_search, "_index_present", True)
    chat_search._member_gates.clear()
    return store


def user(uid: str = "alice") -> UserContext:
    return UserContext(user_id=uid)


def begin(chat, q="q", *, after=None, replaces=None):
    return conv.begin_turn(
        user_id="alice",
        conversation_id=chat,
        user_message_id=str(uuid.uuid4()),
        after_message_id=after,
        question=q,
        seed=[],
        model="llama",
        replaces_message_id=replaces,
    )


def finish(chat, ids, a="ans"):
    conv.finish_turn(
        user_id="alice",
        conversation_id=chat,
        assistant_message_id=ids.assistant_message_id,
        content=a,
        status="complete",
    )


def saved_chat(q="hello", *, chat=None):
    chat = chat or str(uuid.uuid4())
    finish(chat, begin(chat, q))
    return chat


def header(db, chat):
    return db.fetch_one("SELECT * FROM web_conversations WHERE conversation_id = %s::uuid", (chat,))


def archived_at(db, chat):
    return header(db, chat)["archived_at"]


def listed(uid="alice", **kwargs):
    rows, _ = conv.list_conversations(user(uid), **kwargs)
    return [r.conversation_id for r in rows]


def add_project(db):
    pid = str(uuid.uuid4())
    db.execute(
        "INSERT INTO projects (project_id, user_id, name) VALUES (%s::uuid, 'alice', 'Roof')",
        (pid,),
    )
    return pid


def add_summary(db, chat, *, shared_copy=False):
    db.execute(
        "INSERT INTO sessions (session_id, user_id, summary) VALUES (%s::uuid, 'alice', 'Tiles')",
        (chat,),
    )
    if shared_copy:
        db.execute(
            "INSERT INTO sessions (session_id, user_id, scope, published_from, summary) "
            "VALUES (%s::uuid, 'alice', 'shared', %s::uuid, 'For the house')",
            (str(uuid.uuid4()), chat),
        )


def summaries(db):
    return db.fetch_all("SELECT * FROM sessions ORDER BY session_id")


def test_archived_chat_leaves_every_list(db):
    project = add_project(db)
    chat, other = saved_chat("old"), saved_chat("new")
    conv.update_web_conversation(user_id="alice", conversation_id=chat, project_id=project)
    conv.set_pinned("alice", other, True)
    assert conv.has_archived_conversations(user()) is False

    conv.set_archived("alice", chat, True)

    for scope in (None, "personal"):
        assert chat not in listed(scope_filter=scope)
    assert listed(project_id=project) == []
    assert [c.conversation_id for c in conv.list_pinned_conversations(user())] == [other]
    rows, _ = conv.list_conversations(user(), archived=True)
    assert [(r.conversation_id, r.archived) for r in rows] == [(chat, True)]
    assert listed(archived=True, project_id=project) == [chat]
    assert conv.has_archived_conversations(user()) is True
    assert conv.get_conversation(user(), chat).archived is True


def test_archiving_clears_the_pin_and_bringing_back_leaves_it_off(db):
    chat = saved_chat()
    conv.set_pinned("alice", chat, True)
    conv.set_archived("alice", chat, True)
    assert conv.list_pinned_conversations(user()) == []
    assert header(db, chat)["pinned_at"] is None
    assert listed(archived=True) == [chat]

    conv.set_archived("alice", chat, False)
    assert header(db, chat)["pinned_at"] is None and listed() == [chat]


def test_pinning_an_archived_chat_brings_it_back(db):
    chat = saved_chat()
    conv.set_archived("alice", chat, True)
    conv.set_pinned("alice", chat, True)
    assert archived_at(db, chat) is None
    assert [c.conversation_id for c in conv.list_pinned_conversations(user())] == [chat]


def test_archiving_twice_keeps_the_date(db):
    chat = saved_chat()
    conv.set_archived("alice", chat, True)
    first = archived_at(db, chat)
    conv.set_archived("alice", chat, True)
    assert archived_at(db, chat) == first


@pytest.mark.parametrize("replace", [False, True])
def test_a_new_question_brings_the_chat_back(db, replace):
    chat = saved_chat()
    q1, a1 = [
        str(r["message_id"])
        for r in db.fetch_all(
            "SELECT message_id FROM web_messages WHERE conversation_id = %s::uuid ORDER BY seq",
            (chat,),
        )
    ]
    conv.set_archived("alice", chat, True)
    begin(chat, "again", after=a1, replaces=q1 if replace else None)
    assert archived_at(db, chat) is None


def test_archiving_while_the_answer_is_written_keeps_it_archived(db):
    chat = str(uuid.uuid4())
    ids = begin(chat)
    conv.set_archived("alice", chat, True)
    finish(chat, ids)
    assert archived_at(db, chat) is not None


def test_an_appended_message_brings_the_chat_back_and_a_repeat_does_not(db):
    chat, mid = saved_chat(), str(uuid.uuid4())
    append = dict(
        user_id="alice", conversation_id=chat, message_id=mid, role="user", content="more"
    )
    conv.set_archived("alice", chat, True)
    conv.append_web_message(**append)
    assert archived_at(db, chat) is None

    conv.set_archived("alice", chat, True)
    conv.append_web_message(**append)
    assert archived_at(db, chat) is not None


def test_other_changes_leave_it_archived(db):
    project = add_project(db)
    chat = saved_chat()
    q1, a1 = [
        str(r["message_id"])
        for r in db.fetch_all(
            "SELECT message_id FROM web_messages WHERE conversation_id = %s::uuid ORDER BY seq",
            (chat,),
        )
    ]
    finish(chat, begin(chat, "hello v2", after=a1, replaces=q1))
    conv.set_archived("alice", chat, True)
    when = archived_at(db, chat)

    renamed = conv.update_web_conversation(user_id="alice", conversation_id=chat, title="Roof")
    assert renamed.archived is True
    conv.update_web_conversation(user_id="alice", conversation_id=chat, model="other")
    conv.update_web_conversation(user_id="alice", conversation_id=chat, project_id=project)
    assert conv.switch_branch(user(), chat, q1).archived is True
    assert archived_at(db, chat) == when


def test_a_fork_of_an_archived_chat_is_in_the_list(db):
    chat = saved_chat()
    answer = str(header(db, chat)["current_leaf_id"])
    conv.set_archived("alice", chat, True)
    fork = conv.fork_conversation(user(), chat, answer)
    assert fork.archived is False and listed() == [fork.conversation_id]


def test_it_does_not_come_back_through_its_summary_and_summaries_stay(db):
    chat = saved_chat()
    add_summary(db, chat, shared_copy=True)
    before = summaries(db)
    bob_before = listed("bob")
    assert bob_before

    conv.set_archived("alice", chat, True)

    for scope in (None, "personal"):
        assert listed(scope_filter=scope) == []
    assert summaries(db) == before
    assert listed("bob") == bob_before


def test_another_member_can_neither_archive_nor_see_it(db):
    chat = saved_chat()
    with pytest.raises(conv.ConversationNotFoundError):
        conv.set_archived("bob", chat, True)
    assert archived_at(db, chat) is None
    conv.set_archived("alice", chat, True)
    with pytest.raises(conv.ConversationNotFoundError):
        conv.set_archived("bob", chat, False)
    assert archived_at(db, chat) is not None
    assert listed("bob", archived=True) == []
    assert conv.has_archived_conversations(user("bob")) is False


def test_paging_through_archived_chats(db):
    chats = [saved_chat(f"c{i}") for i in range(3)]
    for chat in (chats[1], chats[0], chats[2]):  # archive order is not list order
        conv.set_archived("alice", chat, True)
    seen, cursor = [], None
    while True:
        rows, cursor = conv.list_conversations(user(), archived=True, limit=1, cursor=cursor)
        seen += [r.conversation_id for r in rows]
        if cursor is None:
            break
    assert seen == chats[::-1]


def test_search_finds_an_archived_chat_by_title_and_message(db):
    chat = saved_chat("gutters and downpipes")
    conv.update_web_conversation(user_id="alice", conversation_id=chat, title="Roof")
    conv.set_archived("alice", chat, True)
    for words, field in (("Roof", "title"), ("downpipes", "message")):
        hits, _ = chat_search.search_chats(user(), words)
        assert [(h.conversation_id, h.archived, h.match.field) for h in hits] == [
            (chat, True, field)
        ]


def test_only_a_saved_chat_can_be_archived(db):
    empty = str(uuid.uuid4())
    conv.upsert_web_conversation(user_id="alice", conversation_id=empty)
    unknown = str(uuid.uuid4())
    deleted = saved_chat()
    db.execute(
        "INSERT INTO purged_conversations (user_id, conversation_id) VALUES ('alice', %s::uuid)",
        (deleted,),
    )
    for chat in (empty, unknown, deleted):
        with pytest.raises(conv.ConversationNotFoundError):
            conv.set_archived("alice", chat, True)
    with pytest.raises(conv.ConversationNotFoundError):
        conv.update_web_conversation(
            user_id="alice", conversation_id=unknown, title="x", archived=True
        )
    assert header(db, unknown) is None
    assert archived_at(db, empty) is None and archived_at(db, deleted) is None


def test_the_migration_applies_twice(db):
    from tests._chat_attachments_db import _MIGRATIONS

    sql = (_MIGRATIONS / "138-chat-archive.sql").read_text()
    db.execute(sql)
    db.execute(sql)


def test_has_archived_answers_false_when_the_database_fails(monkeypatch, caplog):
    class Down:
        def fetch_one(self, *_a, **_k):
            raise ConnectionError("down")

    monkeypatch.setattr(conv.config, "get_metadata_store", lambda: Down())
    assert conv.has_archived_conversations(user()) is False
    assert "has_archived_conversations_failed exc=ConnectionError" in caplog.text
