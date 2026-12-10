# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1014 — chat messages form a tree: shown path, versions, branch switch, fork, pin.

Pure helpers first (no database); the rest runs on a real Postgres scratch database
(``scratch_attachments_db`` carries migrations 027…094) and skips — fails under
``LUMOGIS_REQUIRE_INTEGRATION_DB=1`` — when none is reachable. The services are called
directly: the routes have their own file (``test_api_v1_conversation_tools.py``).
"""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
from auth import UserContext
from models.api_v1 import ChatMessageDTO
from tests._chat_attachments_db import prepare_env
from tests._chat_attachments_db import scratch_attachments_db

from services import conversations as conv

# ── §1 pure helpers ──────────────────────────────────────────────────────────


def _r(mid, parent, seq, role="user"):
    return {"message_id": mid, "parent_message_id": parent, "seq": seq, "role": role}


def test_shown_path_linear_returns_all_in_seq_order():
    rows = [_r("a", None, 1), _r("b", "a", 2), _r("c", "b", 3)]
    assert [r["message_id"] for r in conv.shown_path(rows, "c")] == ["a", "b", "c"]


def test_shown_path_leaf_none_uses_latest_seq():
    rows = [_r("a", None, 1), _r("b", "a", 2), _r("c", "a", 3), _r("d", "c", 4)]
    assert [r["message_id"] for r in conv.shown_path(rows, None)] == ["a", "c", "d"]


def test_shown_path_unknown_leaf_falls_back_to_latest():
    rows = [_r("a", None, 1), _r("b", "a", 2), _r("c", "a", 3)]
    assert [r["message_id"] for r in conv.shown_path(rows, "zzz")] == ["a", "c"]


def test_shown_path_root_siblings():
    rows = [_r("r1", None, 1), _r("c1", "r1", 2), _r("r2", None, 3), _r("c2", "r2", 4)]
    assert [r["message_id"] for r in conv.shown_path(rows, "c1")] == ["r1", "c1"]


def test_shown_path_never_loops_on_a_missing_parent():
    rows = [_r("b", "ghost", 2), _r("c", "b", 3)]
    assert [r["message_id"] for r in conv.shown_path(rows, "c")] == ["b", "c"]
    cyc = [_r("a", "b", 1), _r("b", "a", 2)]  # corrupt: must still terminate
    assert len(conv.shown_path(cyc, "b")) <= 2


def test_sibling_info_marks_differ_only_when_text_differs():
    rows = [_r("a", None, 1), _r("b", "a", 2), _r("c", "a", 3), _r("d", "c", 4)]
    same = conv.sibling_info(rows, {"b": "x", "c": "x"})
    assert same["b"] == (["b", "c"], False) and "a" not in same and "d" not in same
    differ = conv.sibling_info(rows, {"b": "x", "c": "y"})
    assert differ["c"] == (["b", "c"], True)


def test_sibling_info_roots_are_siblings_of_each_other():
    rows = [_r("r1", None, 1), _r("r2", None, 3)]
    assert conv.sibling_info(rows, {"r1": "x", "r2": "y"})["r2"] == (["r1", "r2"], True)


def test_sibling_info_mixed_group_differs_for_every_member():
    rows = [_r("a", None, 1), _r("b", "a", 2), _r("c", "a", 3), _r("d", "a", 4)]
    info = conv.sibling_info(rows, {"b": "A", "c": "B", "d": "B"})
    assert all(info[i][1] is True for i in "bcd")


def test_newest_leaf_under_picks_max_seq_descendant():
    rows = [
        _r("a", None, 1),
        _r("b", "a", 2),
        _r("c", "b", 3),  # old version: a follow-up turn
        _r("d", "a", 4),
        _r("e", "d", 5),
    ]
    assert conv.newest_leaf_under(rows, "b") == "c"
    assert conv.newest_leaf_under(rows, "a") == "e"
    assert conv.newest_leaf_under(rows, "e") == "e"


def test_fork_title_is_cut_to_200():
    assert conv._fork_title("Roof quote") == "Roof quote (fork)"
    assert conv._fork_title("") == "Chat (fork)"
    long = conv._fork_title("x" * 500)
    assert len(long) == 200 and long.endswith("… (fork)")
    assert len(conv._fork_title("y" * 193)) == 200


def test_effective_status_uses_raw_status_when_finished_but_still_in_set(monkeypatch):
    """LUM-1050: raw status first, then membership, then age."""
    mid = str(uuid.uuid4())
    old = datetime.now(timezone.utc) - timedelta(minutes=16)
    row = {"message_id": mid, "role": "assistant", "status": "complete", "created_at": old}
    monkeypatch.setattr(conv, "_LIVE_ANSWERS", {mid})
    # saved, but finish_turn has not discarded the id yet: not live
    assert conv._effective_status(row) == "complete"
    assert conv._is_live_answer(row) is False
    streaming = {**row, "status": "streaming"}
    assert conv._effective_status(streaming) == "streaming"
    assert conv._is_live_answer(streaming) is True
    assert conv._effective_status({"status": "streaming", "created_at": old}) == "stopped"
    monkeypatch.setattr(conv, "_LIVE_ANSWERS", set())
    assert conv._effective_status(streaming) == "stopped"  # nobody is writing it
    assert conv._is_live_answer(streaming) is False


# ── fixtures and helpers (real Postgres) ─────────────────────────────────────


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def db(monkeypatch, tmp_path, store):
    prepare_env(monkeypatch, tmp_path, store)
    store.execute("TRUNCATE sessions, purged_conversations, user_batch_jobs CASCADE")
    store.execute("TRUNCATE users")
    store.execute("INSERT INTO users (id) VALUES ('alice'), ('bob')")
    from services import memory

    monkeypatch.setattr(memory, "session_summary_model", lambda uid: "llama")
    monkeypatch.setattr(conv, "_LIVE_ANSWERS", set())
    return store


def new_chat() -> str:
    return str(uuid.uuid4())


def user(uid: str = "alice") -> UserContext:
    return UserContext(user_id=uid)


def turn(
    chat,
    q="q",
    a="ans",
    *,
    uid="alice",
    after=None,
    replaces=None,
    status="complete",
    finish=True,
    seed=(),
    attachment_ids=(),
    steps=None,
):
    ids = conv.begin_turn(
        user_id=uid,
        conversation_id=chat,
        user_message_id=str(uuid.uuid4()),
        after_message_id=after,
        question=q,
        seed=list(seed),
        model="llama",
        replaces_message_id=replaces,
        attachment_ids=list(attachment_ids),
    )
    if finish:
        conv.finish_turn(
            user_id=uid,
            conversation_id=chat,
            assistant_message_id=ids.assistant_message_id,
            content=a,
            status=status,
            steps=steps,
        )
    return ids


def rows(db, chat):
    return db.fetch_all(
        "SELECT message_id::text AS id, parent_message_id::text AS parent, seq, role, content, "
        "status FROM web_messages WHERE conversation_id = %s::uuid ORDER BY seq",
        (chat,),
    )


def wc(db, chat):
    return db.fetch_one("SELECT * FROM web_conversations WHERE conversation_id = %s::uuid", (chat,))


def shown(chat, uid="alice"):
    return conv.get_conversation(user(uid), chat).messages


def texts(chat, uid="alice"):
    return [m.content for m in shown(chat, uid)]


def two_turns(chat):
    a = turn(chat, "first", "a1")
    b = turn(chat, "second", "a2", after=a.assistant_message_id)
    return a, b


def _backdate(db, message_id, minutes=16):
    db.execute(
        "UPDATE web_messages SET created_at = NOW() - (%s * INTERVAL '1 minute') "
        "WHERE message_id = %s::uuid",
        (minutes, message_id),
    )


def long_live_turn(db, chat):
    """A finished turn, then an answer this process has been writing for 16 minutes."""
    a = turn(chat, "q1", "a1")
    live = turn(chat, "q2", after=a.assistant_message_id, finish=False)
    _backdate(db, live.assistant_message_id, 16)
    assert live.assistant_message_id in conv._LIVE_ANSWERS
    return a, live


# ── §3 readers ───────────────────────────────────────────────────────────────


def test_get_conversation_returns_only_the_shown_path(db):
    chat = new_chat()
    a, b = two_turns(chat)
    turn(chat, "second v2", "a2 v2", after=b.assistant_message_id, replaces=b.user_message_id)
    assert texts(chat) == ["first", "a1", "second v2", "a2 v2"]
    assert len(rows(db, chat)) == 6


def test_get_conversation_marks_siblings_on_the_edited_question(db):
    chat = new_chat()
    a, b = two_turns(chat)
    n = turn(chat, "second v2", "x", after=b.assistant_message_id, replaces=b.user_message_id)
    msgs = {m.message_id: m for m in shown(chat)}
    q = msgs[n.user_message_id]
    assert q.siblings == [b.user_message_id, n.user_message_id] and q.siblings_differ is True
    assert msgs[n.assistant_message_id].siblings is None


def test_get_conversation_regenerate_siblings_same_text(db):
    chat = new_chat()
    a = turn(chat, "q", "a1")
    n = turn(chat, "q ", "a2", after=a.assistant_message_id, replaces=a.user_message_id)
    q = next(m for m in shown(chat) if m.message_id == n.user_message_id)
    assert q.siblings == [a.user_message_id, n.user_message_id]
    assert q.siblings_differ is False  # "q" and "q " are the same question (btrim)


def test_get_conversation_bob_sees_no_branches_of_alice(db):
    chat = new_chat()
    two_turns(chat)
    with pytest.raises(conv.ConversationNotFoundError):
        conv.get_conversation(user("bob"), chat)


def test_transcript_reads_shown_path_only(db):
    chat = new_chat()
    a, b = two_turns(chat)
    turn(chat, "second v2", "a2 v2", after=b.assistant_message_id, replaces=b.user_message_id)
    t = conv.load_transcript_for_summary("alice", chat)
    assert [m["content"] for m in t.messages] == ["first", "a1", "second v2", "a2 v2"]
    assert t.settled_count == 6 and t.settled_through_seq == 6


def test_transcript_new_messages_by_seq_not_count(db):
    chat = new_chat()
    a, b = two_turns(chat)
    t = conv.load_transcript_for_summary("alice", chat)
    conv.mark_summarised("alice", chat, t.settled_count, through_seq=t.settled_through_seq)
    # Switch to the first branch point, then ask something new there.
    n = turn(chat, "third", "a3", after=b.assistant_message_id)
    t2 = conv.load_transcript_for_summary("alice", chat)
    assert [m["content"] for m in t2.new_messages] == ["third", "a3"]
    assert n.user_message_id


def test_transcript_waits_for_a_long_live_answer(db):
    chat = new_chat()
    _a, live = long_live_turn(db, chat)

    def queue():
        return conv.queue_chat_summary("alice", chat, respect_retry_backoff=False)

    t = conv.load_transcript_for_summary("alice", chat)
    assert t.settled_count == 3
    assert [m["content"] for m in t.messages] == ["q1", "a1", "q2"]
    assert queue() == "pending"
    assert (
        db.fetch_all(
            "SELECT 1 FROM user_batch_jobs WHERE kind = 'chat_summary' "
            "AND payload->>'session_id' = %s",
            (chat,),
        )
        == []
    )
    conv._LIVE_ANSWERS.discard(live.assistant_message_id)  # now an orphan: settled, as before
    assert conv.load_transcript_for_summary("alice", chat).settled_count == 4
    assert queue() == "queued"


def test_branch_switch_alone_is_not_due(db):
    chat = new_chat()
    a, b = two_turns(chat)
    n = turn(chat, "second v2", "x", after=b.assistant_message_id, replaces=b.user_message_id)
    t = conv.load_transcript_for_summary("alice", chat)
    conv.mark_summarised("alice", chat, t.settled_count, through_seq=t.settled_through_seq)
    conv.switch_branch(user(), chat, b.user_message_id)
    assert conv.queue_chat_summary("alice", chat, respect_retry_backoff=False) == "up_to_date"
    assert n.user_message_id


def test_switch_back_then_turn_extracts_the_chosen_branch(db):
    chat = new_chat()
    a, b = two_turns(chat)  # q1 a1 q2 a2
    t = conv.load_transcript_for_summary("alice", chat)
    conv.mark_summarised("alice", chat, t.settled_count, through_seq=t.settled_through_seq)
    n = turn(chat, "q2b", "a2b", after=b.assistant_message_id, replaces=b.user_message_id)
    t = conv.load_transcript_for_summary("alice", chat)
    conv.mark_summarised("alice", chat, t.settled_count, through_seq=t.settled_through_seq)
    conv.switch_branch(user(), chat, b.user_message_id)  # back to q2
    turn(chat, "q3", "a3", after=b.assistant_message_id)
    t = conv.load_transcript_for_summary("alice", chat)
    got = [m["content"] for m in t.new_messages]
    assert got == ["second", "a2", "q3", "a3"]
    assert "q2b" not in got and n.user_message_id


def test_mark_summarised_sets_through_seq_and_never_moves_back(db):
    chat = new_chat()
    two_turns(chat)
    conv.mark_summarised("alice", chat, 4, through_seq=4)
    conv.mark_summarised("alice", chat, 2, through_seq=2)
    conv.mark_summarised("alice", chat, 1)  # positional callers keep working
    w = wc(db, chat)
    assert w["summarised_message_count"] == 4 and w["summarised_through_seq"] == 4


def test_append_web_message_appends_to_shown_leaf_and_marks_through_seq(db):
    chat = new_chat()
    a, b = two_turns(chat)
    n = turn(chat, "second v2", "x", after=b.assistant_message_id, replaces=b.user_message_id)
    conv.switch_branch(user(), chat, b.user_message_id)
    mid = str(uuid.uuid4())
    conv.append_web_message(
        user_id="alice", conversation_id=chat, message_id=mid, role="user", content="legacy"
    )
    r = {x["id"]: x for x in rows(db, chat)}
    assert r[mid]["parent"] == b.assistant_message_id  # the shown leaf, not the newest row
    assert wc(db, chat)["summarised_through_seq"] == max(x["seq"] for x in r.values())
    assert n.user_message_id


# ── §4 begin_turn ────────────────────────────────────────────────────────────


def test_replace_adds_sibling_and_keeps_old_version(db):
    chat = new_chat()
    a, b = two_turns(chat)
    n = turn(chat, "q2b", "a2b", after=b.assistant_message_id, replaces=b.user_message_id)
    r = {x["id"]: x for x in rows(db, chat)}
    assert len(r) == 6 and wc(db, chat)["message_count"] == 6
    assert r[n.user_message_id]["parent"] == a.assistant_message_id
    assert r[b.user_message_id]["content"] == "second" and r[b.assistant_message_id]["content"]
    assert str(wc(db, chat)["current_leaf_id"]) == n.assistant_message_id


def test_regenerate_same_text_is_a_sibling_question(db):
    chat = new_chat()
    a = turn(chat, "same", "one")
    n = turn(chat, "same", "two", after=a.assistant_message_id, replaces=a.user_message_id)
    r = {x["id"]: x for x in rows(db, chat)}
    assert r[n.user_message_id]["parent"] is None and r[a.user_message_id]["parent"] is None
    assert texts(chat) == ["same", "two"]


def test_replace_root_question_makes_a_root_sibling_and_retitles(db):
    chat = new_chat()
    a = turn(chat, "old title question", "x")
    turn(chat, "brand new question", "y", after=a.assistant_message_id, replaces=a.user_message_id)
    assert wc(db, chat)["title"] == "brand new question"
    db.execute(
        "UPDATE web_conversations SET title = 'Mine', title_set_by_user = TRUE "
        "WHERE conversation_id = %s::uuid",
        (chat,),
    )
    leaf = str(wc(db, chat)["current_leaf_id"])
    first = shown(chat)[0].message_id
    turn(chat, "third wording", "z", after=leaf, replaces=first)
    assert wc(db, chat)["title"] == "Mine"


def test_replace_after_seed_keeps_seed_parent(db):
    chat = new_chat()
    seed = [ChatMessageDTO(role="user", content="[Prior conversation context]\nx")]
    a = turn(chat, "first", "x", seed=seed)
    n = turn(chat, "first again", "y", after=a.assistant_message_id, replaces=a.user_message_id)
    r = {x["id"]: x for x in rows(db, chat)}
    seed_row = rows(db, chat)[0]
    assert r[n.user_message_id]["parent"] == seed_row["id"] == r[a.user_message_id]["parent"]
    assert texts(chat) == ["[Prior conversation context]\nx", "first again", "y"]


def test_retry_of_empty_error_answer_deletes_it(db):
    chat = new_chat()
    a = turn(chat, "q1", "a1")
    bad = turn(chat, "q2", "", after=a.assistant_message_id, status="error")
    n = turn(chat, "q2", "ok", after=bad.assistant_message_id, replaces=bad.user_message_id)
    r = {x["id"]: x for x in rows(db, chat)}
    assert bad.user_message_id not in r and bad.assistant_message_id not in r
    assert len(r) == 4 and r[n.user_message_id]["parent"] == a.assistant_message_id
    w = wc(db, chat)
    assert w["message_count"] == 4 and w["summarised_through_seq"] <= 4


def test_retry_of_the_real_empty_answer_placeholder_deletes_it(db):
    """The route saves a model that said nothing as ``error`` with this text, not as blank."""
    chat = new_chat()
    bad = turn(chat, "q", conv.EMPTY_ANSWER_TEXT, status="error")
    turn(chat, "q", "ok", after=bad.assistant_message_id, replaces=bad.user_message_id)
    assert len(rows(db, chat)) == 2 and texts(chat) == ["q", "ok"]


def test_retry_of_error_with_text_keeps_a_branch(db):
    chat = new_chat()
    bad = turn(chat, "q", "half an answer", status="error")
    turn(chat, "q", "ok", after=bad.assistant_message_id, replaces=bad.user_message_id)
    assert len(rows(db, chat)) == 4


def test_regenerate_of_stopped_blank_answer_deletes_it(db):
    chat = new_chat()
    stopped = turn(chat, "q", "", status="stopped")
    turn(chat, "q", "ok", after=stopped.assistant_message_id, replaces=stopped.user_message_id)
    assert len(rows(db, chat)) == 2 and texts(chat) == ["q", "ok"]


def test_stopped_answer_regenerate_keeps_partial_version(db):
    # Added at /verify-plan: plan §4 case (LUM-1015 Regenerate→Stop lost the partial answer).
    chat = new_chat()
    stopped = turn(chat, "q", "partial", status="stopped")
    turn(chat, "q", "ok", after=stopped.assistant_message_id, replaces=stopped.user_message_id)
    assert len(rows(db, chat)) == 4
    assert texts(chat) == ["q", "ok"]
    old = [r for r in rows(db, chat) if r["content"] == "partial"]
    assert len(old) == 1 and old[0]["status"] == "stopped"


def test_empty_error_answer_that_ran_a_write_is_kept(db):
    chat = new_chat()
    step = {
        "kind": "tool",
        "label": "sent an email",
        "tool": "email.send",
        "write": True,
        "ran": True,
    }
    bad = turn(chat, "q", "", status="error", steps=[step])
    turn(chat, "q", "ok", after=bad.assistant_message_id, replaces=bad.user_message_id)
    assert len(rows(db, chat)) == 4  # its record stays as a version


def test_empty_error_retry_when_the_question_has_siblings(db):
    chat = new_chat()
    a = turn(chat, "q1", "a1")
    q2 = turn(chat, "q2", "a2", after=a.assistant_message_id)
    bad = turn(chat, "q2b", "", after=q2.assistant_message_id, replaces=q2.user_message_id,
               status="error")  # fmt: skip
    n = turn(chat, "q2b", "ok", after=bad.assistant_message_id, replaces=bad.user_message_id)
    r = {x["id"]: x for x in rows(db, chat)}
    assert bad.user_message_id not in r and q2.user_message_id in r  # the sibling stays
    assert r[n.user_message_id]["parent"] == a.assistant_message_id
    assert str(wc(db, chat)["current_leaf_id"]) == n.assistant_message_id


def test_stale_check_uses_shown_leaf(db):
    chat = new_chat()
    a, b = two_turns(chat)
    turn(chat, "second v2", "x", after=b.assistant_message_id, replaces=b.user_message_id)
    conv.switch_branch(user(), chat, b.user_message_id)  # shown leaf is a2 again
    with pytest.raises(conv.StaleHistoryError):
        turn(chat, "t3", after=str(wc(db, chat)["current_leaf_id"]) and rows(db, chat)[-1]["id"])
    n = turn(chat, "t3", "ok", after=b.assistant_message_id)
    assert {x["id"]: x for x in rows(db, chat)}[n.user_message_id][
        "parent"
    ] == b.assistant_message_id


def test_replace_target_not_on_shown_path_404(db):
    chat = new_chat()
    a, b = two_turns(chat)
    n = turn(chat, "second v2", "x", after=b.assistant_message_id, replaces=b.user_message_id)
    before = len(rows(db, chat))
    with pytest.raises(conv.ReplaceTargetNotFoundError):  # the hidden version
        turn(chat, "z", after=n.assistant_message_id, replaces=b.user_message_id)
    assert len(rows(db, chat)) == before


def test_reused_seq_after_error_delete_is_counted_new(db):
    chat = new_chat()
    bad = turn(chat, "q", "", status="error")
    t = conv.load_transcript_for_summary("alice", chat)
    conv.mark_summarised("alice", chat, t.settled_count, through_seq=t.settled_through_seq)
    turn(chat, "q", "fresh", after=bad.assistant_message_id, replaces=bad.user_message_id)
    t = conv.load_transcript_for_summary("alice", chat)
    assert [m["content"] for m in t.new_messages] == ["q", "fresh"]


def test_trigger_parent_for_writer_without_parent_or_seq(db):
    chat = new_chat()
    a, b = two_turns(chat)
    mid = str(uuid.uuid4())
    db.execute(
        "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
        "VALUES (%s::uuid, %s::uuid, 'alice', 'user', 'old core')",
        (mid, chat),
    )
    r = {x["id"]: x for x in rows(db, chat)}
    assert r[mid]["parent"] == b.assistant_message_id and r[mid]["seq"] == 5
    assert str(wc(db, chat)["current_leaf_id"]) == mid


def test_old_core_style_delete_repairs_leaf(db):
    chat = new_chat()
    a, b = two_turns(chat)
    db.execute("DELETE FROM web_messages WHERE conversation_id = %s::uuid AND seq >= 3", (chat,))
    assert str(wc(db, chat)["current_leaf_id"]) == a.assistant_message_id
    db.execute("DELETE FROM web_messages WHERE conversation_id = %s::uuid", (chat,))
    assert wc(db, chat)["current_leaf_id"] is None


def test_seed_messages_chain_under_one_root(db):
    chat = new_chat()
    seed = [
        ChatMessageDTO(role="user", content="s1"),
        ChatMessageDTO(role="assistant", content="s2"),
    ]
    turn(chat, "q", "a", seed=seed)
    r = rows(db, chat)
    assert r[0]["parent"] is None and [x["parent"] for x in r[1:]] == [x["id"] for x in r[:-1]]


def test_shown_path_500_rows(db):
    chat = new_chat()
    last = None
    for i in range(250):
        last = turn(chat, f"q{i}", f"a{i}", after=last).assistant_message_id
    for k in range(10):  # ten versions of the last question
        target = shown(chat)[-2].message_id
        last = str(wc(db, chat)["current_leaf_id"])
        turn(chat, f"edit{k}", "e", after=last, replaces=target)
    path = shown(chat)
    assert len(path) == 500 and path[-1].content == "e"
    assert len(path[-2].siblings) == 11 and path[-2].siblings_differ
    assert len(rows(db, chat)) == 520


# ── §5 attachments with fork ─────────────────────────────────────────────────


def _attach(db, uid, chat, msg_id, *, path="/uploads/alice/a.txt", filed=True):
    aid = str(uuid.uuid4())
    db.execute(
        "INSERT INTO chat_attachments (id, user_id, conversation_id, message_id, stored_path, "
        "original_filename, stored_suffix, mime_type, kind, size_bytes, status, text, filed_at) "
        "VALUES (%s::uuid, %s, %s::uuid, %s::uuid, %s, 'a.txt', '.txt', 'text/plain', "
        "'document', 10, 'ready', 'hello', %s)",
        (aid, uid, chat, msg_id, path, datetime.now(timezone.utc) if filed else None),
    )
    return aid


def test_fork_copies_attachment_rows(db):
    chat = new_chat()
    a = turn(chat, "first", "a1")
    _attach(db, "alice", chat, a.user_message_id)
    fork = conv.fork_conversation(user(), chat, a.assistant_message_id)
    copies = db.fetch_all(
        "SELECT message_id::text AS mid, stored_path, filed_at FROM chat_attachments "
        "WHERE conversation_id = %s::uuid",
        (fork.conversation_id,),
    )
    assert len(copies) == 1 and copies[0]["stored_path"] == "/uploads/alice/a.txt"
    assert copies[0]["mid"] in {r["id"] for r in rows(db, fork.conversation_id)}
    assert copies[0]["filed_at"] is not None  # nothing is filed twice


def test_fork_never_copies_another_members_attachment(db):
    chat = new_chat()
    a = turn(chat, "first", "a1")
    _attach(db, "bob", chat, a.user_message_id, path="/uploads/bob/b.txt")
    fork = conv.fork_conversation(user(), chat, a.assistant_message_id)
    assert not db.fetch_all(
        "SELECT 1 FROM chat_attachments WHERE conversation_id = %s::uuid", (fork.conversation_id,)
    )


def test_purge_keeps_shared_unfiled_file(db, tmp_path):
    from services import chat_attachments as att

    chat = new_chat()
    a = turn(chat, "first", "a1")
    _attach(db, "alice", chat, a.user_message_id, path="/p/shared.png", filed=False)
    fork = conv.fork_conversation(user(), chat, a.assistant_message_id)
    with db.transaction():
        gone = att.unfiled_paths_for_conversation(db, user_id="alice", conversation_id=chat)
    assert gone == []  # the fork still names the file
    with db.transaction():
        gone = att.unfiled_paths_for_conversation(
            db, user_id="alice", conversation_id=fork.conversation_id
        )
    assert gone == ["/p/shared.png"]


def test_sweep_keeps_shared_unfiled_file(db, tmp_path, monkeypatch):
    from services import chat_attachments as att

    monkeypatch.setattr(att, "check_reader", lambda: None)
    chat = new_chat()
    a = turn(chat, "first", "a1")
    keeper = _attach(db, "alice", chat, a.user_message_id, path="/p/s.png", filed=False)
    stray = _attach(db, "alice", chat, a.user_message_id, path="/p/s.png", filed=False)
    db.execute("UPDATE chat_attachments SET message_id = NULL WHERE id = %s::uuid", (stray,))
    unlinked: list[str] = []
    monkeypatch.setattr(att, "_unlink_member_file", lambda uid, p: unlinked.append(p) or True)
    out = att.sweep_chat_attachments(now=datetime.now(timezone.utc) + timedelta(days=3))
    assert out["unbound_unfiled_deleted"] == 1 and unlinked == []  # row gone, file kept
    assert db.fetch_one("SELECT 1 AS x FROM chat_attachments WHERE id = %s::uuid", (keeper,))


def test_context_attachments_excludes_abandoned_branch_photo(db):
    from services import chat_attachments as att

    chat = new_chat()
    a = turn(chat, "first", "a1")
    aid = _attach(db, "alice", chat, a.user_message_id)
    n = turn(chat, "first v2", "b1", after=a.assistant_message_id, replaces=a.user_message_id)
    ids = conv.path_ids_for_turn("alice", chat, None)
    got = att.context_attachments(
        user_id="alice", conversation_id=chat, current=[], path_message_ids=ids, max_chars=1000
    )
    assert got == []  # the file belongs to the abandoned version
    conv.switch_branch(user(), chat, a.user_message_id)
    ids = conv.path_ids_for_turn("alice", chat, None)
    got = att.context_attachments(
        user_id="alice", conversation_id=chat, current=[], path_message_ids=ids, max_chars=1000
    )
    assert [g.id for g in got] == [aid] and n.user_message_id


def test_context_attachments_replace_uses_target_ancestors(db):
    chat = new_chat()
    a = turn(chat, "first", "a1")
    b = turn(chat, "second", "a2", after=a.assistant_message_id)
    assert conv.path_ids_for_turn("alice", chat, b.user_message_id) == [
        a.user_message_id,
        a.assistant_message_id,
    ]
    assert conv.path_ids_for_turn("alice", chat, str(uuid.uuid4())) == []


# ── §6 branch, fork, pin ─────────────────────────────────────────────────────


def test_switch_branch_moves_to_newest_leaf_under_sibling(db):
    chat = new_chat()
    a, b = two_turns(chat)
    turn(chat, "third", "a3", after=b.assistant_message_id)  # follow-up under the old version
    n = turn(chat, "second v2", "x", after=str(wc(db, chat)["current_leaf_id"]),
             replaces=b.user_message_id)  # fmt: skip
    detail = conv.switch_branch(user(), chat, b.user_message_id)
    assert [m.content for m in detail.messages] == ["first", "a1", "second", "a2", "third", "a3"]
    assert n.user_message_id


def test_switch_branch_refused_while_answer_live(db):
    chat = new_chat()
    a, b = two_turns(chat)
    live = turn(chat, "third", after=b.assistant_message_id, finish=False)
    assert live.assistant_message_id in conv._LIVE_ANSWERS
    with pytest.raises(conv.AnswerInProgressError):
        conv.switch_branch(user(), chat, a.user_message_id)


def test_switch_branch_to_an_ancestor_lands_on_its_newest_leaf(db):
    chat = new_chat()
    a, b = two_turns(chat)
    n = turn(chat, "second v2", "x", after=b.assistant_message_id, replaces=b.user_message_id)
    detail = conv.switch_branch(user(), chat, a.user_message_id)
    assert detail.messages[-1].message_id == n.assistant_message_id  # max-seq descendant


def test_switch_branch_unknown_message_404(db):
    chat = new_chat()
    two_turns(chat)
    with pytest.raises(conv.ReplaceTargetNotFoundError):
        conv.switch_branch(user(), chat, str(uuid.uuid4()))


def test_fork_copies_path_up_to_answer(db):
    chat = new_chat()
    a = turn(chat, "q1", "a1")
    b = turn(chat, "q2", "a2", after=a.assistant_message_id)
    turn(chat, "q3", "a3", after=b.assistant_message_id)
    db.execute(
        "UPDATE web_messages SET thinking = 'because', steps = %s::jsonb, "
        "source_refs = '[{\"file_path\": \"/x.pdf\"}]'::jsonb, cut_off = TRUE, "
        "action_proposal_id = NULL WHERE message_id = %s::uuid",
        ('[{"kind": "tool", "label": "t", "tool": "x", "write": false, "ran": true}]',
         b.assistant_message_id),
    )  # fmt: skip
    src_before = rows(db, chat)
    fork = conv.fork_conversation(user(), chat, b.assistant_message_id)
    r = rows(db, fork.conversation_id)
    assert [x["content"] for x in r] == ["q1", "a1", "q2", "a2"]
    assert [x["seq"] for x in r] == [1, 2, 3, 4]
    assert r[0]["parent"] is None and [x["parent"] for x in r[1:]] == [x["id"] for x in r[:-1]]
    assert not {x["id"] for x in r} & {x["id"] for x in src_before}
    last = shown(fork.conversation_id)[-1]
    assert last.thinking == "because" and last.cut_off is True and last.steps
    assert last.source_refs == [{"file_path": "/x.pdf"}]
    w = wc(db, fork.conversation_id)
    assert w["title"] == "q1 (fork)" and w["title_set_by_user"] is True
    assert w["message_count"] == w["summarised_message_count"] == 4
    assert w["summarised_through_seq"] == 4
    assert w["last_message_at"] > datetime.now(timezone.utc) - timedelta(minutes=1)
    assert rows(db, chat) == src_before  # the source is unchanged


def test_fork_follows_the_named_answers_branch_not_the_shown_one(db):
    chat = new_chat()
    a, b = two_turns(chat)
    turn(chat, "second v2", "x2", after=b.assistant_message_id, replaces=b.user_message_id)
    fork = conv.fork_conversation(user(), chat, b.assistant_message_id)  # the hidden version
    assert texts(fork.conversation_id) == ["first", "a1", "second", "a2"]


def test_fork_does_not_copy_action_proposal_id(db):
    chat = new_chat()
    a = turn(chat, "q", "a")
    row = db.fetch_one("INSERT INTO action_proposals DEFAULT VALUES RETURNING id")
    db.execute(
        "UPDATE web_messages SET action_proposal_id = %s WHERE message_id = %s::uuid",
        (row["id"], a.assistant_message_id),
    )
    fork = conv.fork_conversation(user(), chat, a.assistant_message_id)
    assert all(m.action_proposal_id is None for m in shown(fork.conversation_id))


def test_fork_from_an_error_answer_copies_it_as_error(db):
    chat = new_chat()
    bad = turn(chat, "q", "", status="error")
    fork = conv.fork_conversation(user(), chat, bad.assistant_message_id)
    assert shown(fork.conversation_id)[-1].status == "error"


def test_fork_stale_streaming_copied_as_stopped(db):
    chat = new_chat()
    s = turn(chat, "q", finish=False)
    conv._LIVE_ANSWERS.discard(s.assistant_message_id)
    _backdate(db, s.assistant_message_id, 20)
    fork = conv.fork_conversation(user(), chat, s.assistant_message_id)
    assert shown(fork.conversation_id)[-1].status == "stopped"


def test_fork_from_user_message_refused(db):
    chat = new_chat()
    a = turn(chat, "q", "a")
    with pytest.raises(conv.ForkNeedsAnswerError):
        conv.fork_conversation(user(), chat, a.user_message_id)


def test_fork_of_a_live_answer_refused(db):
    chat = new_chat()
    live = turn(chat, "q", finish=False)
    with pytest.raises(conv.AnswerInProgressError):
        conv.fork_conversation(user(), chat, live.assistant_message_id)


# LUM-1050: an answer this process is writing stays live however long it runs.


def test_replace_of_a_long_live_answer_refused_and_nothing_deleted(db):
    chat = new_chat()
    _a, live = long_live_turn(db, chat)
    with pytest.raises(conv.AnswerInProgressError):
        turn(
            chat,
            "q2 again",
            after=live.assistant_message_id,
            replaces=live.user_message_id,
        )
    kept = {r["id"]: r for r in rows(db, chat)}
    assert len(kept) == 4 and live.user_message_id in kept
    assert kept[live.assistant_message_id]["status"] == "streaming"
    assert str(wc(db, chat)["current_leaf_id"]) == live.assistant_message_id


def test_switch_branch_refused_while_a_long_answer_is_live(db):
    chat = new_chat()
    a, live = long_live_turn(db, chat)
    with pytest.raises(conv.AnswerInProgressError):
        conv.switch_branch(user(), chat, a.user_message_id)
    assert str(wc(db, chat)["current_leaf_id"]) == live.assistant_message_id


def test_fork_of_a_long_live_answer_refused(db):
    chat = new_chat()
    _a, live = long_live_turn(db, chat)
    with pytest.raises(conv.AnswerInProgressError):
        conv.fork_conversation(user(), chat, live.assistant_message_id)
    n = db.fetch_one("SELECT count(*) AS n FROM web_conversations WHERE user_id = 'alice'")
    assert n["n"] == 1


def test_long_live_answer_reads_as_streaming(db):
    chat = new_chat()
    _a, live = long_live_turn(db, chat)
    last = shown(chat)[-1]
    assert last.message_id == live.assistant_message_id
    assert last.status == "streaming"


def test_long_orphaned_answer_still_reads_stopped_and_retry_deletes_it(db):
    chat = new_chat()
    _a, orphan = long_live_turn(db, chat)
    conv._LIVE_ANSWERS.discard(orphan.assistant_message_id)
    assert shown(chat)[-1].status == "stopped"
    turn(chat, "q2", "ok", after=orphan.assistant_message_id, replaces=orphan.user_message_id)
    ids = {r["id"] for r in rows(db, chat)}
    assert len(ids) == 4
    assert not ids & {orphan.user_message_id, orphan.assistant_message_id}


def test_is_empty_failed_answer_never_true_for_a_live_answer(db):
    chat = new_chat()
    _a, live = long_live_turn(db, chat)

    def empty_failed():
        all_rows = conv._chat_rows(db, chat, "alice")
        question = next(r for r in all_rows if str(r["message_id"]) == live.user_message_id)
        return conv._is_empty_failed_answer(db, chat, "alice", question, all_rows)

    assert empty_failed() is False
    conv._LIVE_ANSWERS.discard(live.assistant_message_id)
    assert empty_failed() is True  # the same row, once nobody is writing it
    # finish_turn has committed an empty failed end but not yet discarded the id
    db.execute(
        "UPDATE web_messages SET status = 'error' WHERE message_id = %s::uuid",
        (live.assistant_message_id,),
    )
    conv._LIVE_ANSWERS.add(live.assistant_message_id)
    assert empty_failed() is False


def test_rating_a_long_live_answer_refused(db):
    chat = new_chat()
    _a, live = long_live_turn(db, chat)
    with pytest.raises(conv.AnswerInProgressError):
        conv.set_message_rating("alice", chat, live.assistant_message_id, 1)


def test_finish_turn_logs_ids_when_no_row_matches(db, caplog):
    chat = new_chat()
    live = turn(chat, "q", finish=False)
    db.execute("DELETE FROM web_messages WHERE message_id = %s::uuid", (live.user_message_id,))
    with caplog.at_level(logging.INFO, logger="services.conversations"):
        conv.finish_turn(
            user_id="alice",
            conversation_id=chat,
            assistant_message_id=live.assistant_message_id,
            content="x",
            status="complete",
        )
    recs = [
        r
        for r in caplog.records
        if r.name == "services.conversations"
        and r.getMessage().startswith("finish_turn: no streaming row")
    ]
    assert len(recs) == 1 and recs[0].levelno == logging.INFO
    assert recs[0].args == (chat, live.assistant_message_id)  # ids only, never content
    assert live.assistant_message_id not in conv._LIVE_ANSWERS


def test_fork_message_of_another_chat_404(db):
    one, other = new_chat(), new_chat()
    turn(one, "q", "a")
    o = turn(other, "o", "oa")
    with pytest.raises(conv.ReplaceTargetNotFoundError):
        conv.fork_conversation(user(), one, o.assistant_message_id)


def test_bob_cannot_branch_fork_or_pin_alices_chat(db):
    chat = new_chat()
    a = turn(chat, "q", "a")
    with pytest.raises(conv.ConversationNotFoundError):
        conv.switch_branch(user("bob"), chat, a.user_message_id)
    with pytest.raises(conv.ConversationNotFoundError):
        conv.fork_conversation(user("bob"), chat, a.assistant_message_id)
    with pytest.raises(conv.ConversationNotFoundError):
        conv.set_pinned("bob", chat, True)


def test_fork_projection_id_404(db):
    chat = new_chat()
    a = turn(chat, "q", "a")
    proj = str(uuid.uuid4())
    db.execute(
        "INSERT INTO sessions (session_id, user_id, scope, published_from) "
        "VALUES (%s::uuid, 'alice', 'shared', %s::uuid)",
        (proj, chat),
    )
    with pytest.raises(conv.ConversationNotFoundError):
        conv.fork_conversation(user(), proj, a.assistant_message_id)


def test_purged_chat_branch_fork_pin_404(db):
    chat = new_chat()
    a = turn(chat, "q", "a")
    db.execute(
        "INSERT INTO purged_conversations (user_id, conversation_id) VALUES ('alice', %s::uuid)",
        (chat,),
    )
    with pytest.raises(conv.ConversationNotFoundError):
        conv.switch_branch(user(), chat, a.user_message_id)
    with pytest.raises(conv.ConversationNotFoundError):
        conv.fork_conversation(user(), chat, a.assistant_message_id)
    with pytest.raises(conv.ConversationNotFoundError):
        conv.set_pinned("alice", chat, True)


def _pin_chats(db, n, uid="alice"):
    out = []
    for _ in range(n):
        c = new_chat()
        turn(c, "q", "a", uid=uid)
        out.append(c)
    return out


def test_pin_and_list(db):
    c1, c2, c3 = _pin_chats(db, 3)
    conv.set_pinned("alice", c1, True)
    conv.set_pinned("alice", c2, True)
    pinned = conv.list_pinned_conversations(user())
    assert [p.conversation_id for p in pinned] == [c2, c1] and all(p.pinned for p in pinned)
    page, _ = conv.list_conversations(user(), limit=50)
    ids = [p.conversation_id for p in page]
    assert c3 in ids and c1 not in ids and c2 not in ids


def test_pin_twice_keeps_pinned_at_and_unpin(db):
    (c,) = _pin_chats(db, 1)
    conv.set_pinned("alice", c, True)
    first = wc(db, c)["pinned_at"]
    conv.set_pinned("alice", c, True)
    assert wc(db, c)["pinned_at"] == first
    conv.set_pinned("alice", c, False)
    assert wc(db, c)["pinned_at"] is None and conv.list_pinned_conversations(user()) == []


def test_pin_51st_refused(db):
    chats = _pin_chats(db, conv.PINNED_MAX + 1)
    for c in chats[: conv.PINNED_MAX]:
        conv.set_pinned("alice", c, True)
    with pytest.raises(conv.TooManyPinnedError):
        conv.set_pinned("alice", chats[-1], True)
    assert wc(db, chats[-1])["pinned_at"] is None


def test_pinned_chat_emptied_by_an_older_core_frees_its_place(db):
    # Added at /verify-plan: an emptied pinned chat is not listed and cannot be unpinned
    # (404), so it must not count toward the cap.
    chats = _pin_chats(db, conv.PINNED_MAX + 1)
    for c in chats[: conv.PINNED_MAX]:
        conv.set_pinned("alice", c, True)
    db.execute(
        "UPDATE web_conversations SET message_count = 0 WHERE conversation_id = %s::uuid",
        (chats[0],),
    )
    conv.set_pinned("alice", chats[-1], True)
    assert wc(db, chats[-1])["pinned_at"] is not None


def test_concurrent_pins_respect_the_cap(db):
    chats = _pin_chats(db, conv.PINNED_MAX + 1)
    for c in chats[: conv.PINNED_MAX - 1]:
        conv.set_pinned("alice", c, True)
    outcomes: list[str] = []

    def go(c):
        try:
            conv.set_pinned("alice", c, True)
            outcomes.append("ok")
        except conv.TooManyPinnedError:
            outcomes.append("refused")

    ts = [threading.Thread(target=go, args=(c,)) for c in chats[-2:]]
    for t in ts:
        t.start()
    for t in ts:
        t.join(15)
    assert sorted(outcomes) == ["ok", "refused"]


def test_pinned_list_shows_more_than_the_cap_when_present(db):
    chats = _pin_chats(db, conv.PINNED_MAX + 1)
    db.execute("UPDATE web_conversations SET pinned_at = NOW() WHERE user_id = 'alice'")
    assert len(conv.list_pinned_conversations(user())) == len(chats)


def test_pin_of_empty_chat_404_and_creates_no_row(db):
    cid = new_chat()
    with pytest.raises(conv.ConversationNotFoundError):
        conv.update_web_conversation(user_id="alice", conversation_id=cid, pinned=True)
    assert wc(db, cid) is None


def test_refused_pin_with_title_changes_nothing(db):
    cid = new_chat()
    with pytest.raises(conv.ConversationNotFoundError):
        conv.update_web_conversation(user_id="alice", conversation_id=cid, title="x", pinned=True)
    assert wc(db, cid) is None
    chats = _pin_chats(db, conv.PINNED_MAX + 1)
    for c in chats[: conv.PINNED_MAX]:
        conv.set_pinned("alice", c, True)
    with pytest.raises(conv.TooManyPinnedError):
        conv.update_web_conversation(
            user_id="alice", conversation_id=chats[-1], title="renamed", pinned=True
        )
    assert wc(db, chats[-1])["title"] != "renamed"


def test_list_pinned_conversations_newest_pin_first_and_owner_only(db):
    mine = _pin_chats(db, 1)[0]
    theirs = _pin_chats(db, 1, uid="bob")[0]
    conv.set_pinned("alice", mine, True)
    conv.set_pinned("bob", theirs, True)
    assert [p.conversation_id for p in conv.list_pinned_conversations(user())] == [mine]
    db.execute("DELETE FROM web_messages WHERE conversation_id = %s::uuid", (mine,))
    assert conv.list_pinned_conversations(user()) == []  # a pinned chat that was emptied


def test_list_conversations_still_returns_two_values(db):
    _pin_chats(db, 2)
    out = conv.list_conversations(user(), limit=10)
    assert isinstance(out, tuple) and len(out) == 2


def test_concurrent_turn_and_branch_switch_serialise(db):
    chat = new_chat()
    a, b = two_turns(chat)
    n = turn(chat, "second v2", "x", after=b.assistant_message_id, replaces=b.user_message_id)
    results: list[str] = []

    def switch():
        conv.switch_branch(user(), chat, b.user_message_id)
        results.append("switched")

    with db.transaction():
        db.fetch_one(
            "SELECT 1 AS x FROM web_conversations WHERE conversation_id = %s::uuid FOR UPDATE",
            (chat,),
        )
        t = threading.Thread(target=switch)
        t.start()
        t.join(0.5)
        assert results == []  # waits on the chat row lock held by the other transaction
    t.join(10)
    assert results == ["switched"] and n.user_message_id


def test_purge_waits_for_the_chat_row_lock(db, monkeypatch):
    # Added at /verify-plan: purge takes the chat row lock before reading unfiled paths, so
    # it serialises with fork_conversation, which holds that lock while it copies attachments.
    # The read itself is observed: without the lock it would run while the other transaction
    # still holds the row (only the later message delete would wait, in its trigger).
    from services import chat_attachments as att

    chat = new_chat()
    turn(chat, "q1", "a1")
    done: list[str] = []
    real_read = att.unfiled_paths_for_conversation

    def recording_read(*args, **kwargs):
        done.append("read")
        return real_read(*args, **kwargs)

    monkeypatch.setattr(att, "unfiled_paths_for_conversation", recording_read)

    def purge():
        conv.delete_conversation("alice", chat)
        done.append("purged")

    with db.transaction():
        db.fetch_one(
            "SELECT 1 AS x FROM web_conversations WHERE conversation_id = %s::uuid FOR UPDATE",
            (chat,),
        )
        t = threading.Thread(target=purge)
        t.start()
        t.join(0.5)
        assert done == []  # not even the unfiled read: it waits on the chat row lock
        assert len(rows(db, chat)) == 2
    t.join(10)
    assert done == ["read", "purged"] and not rows(db, chat)


def test_purge_after_fork_keeps_the_fork_readable(db):
    chat = new_chat()
    a = turn(chat, "q1", "a1")
    fork = conv.fork_conversation(user(), chat, a.assistant_message_id)
    conv.delete_conversation("alice", chat)
    assert texts(fork.conversation_id) == ["q1", "a1"]
    assert not rows(db, chat)


# ── import of an account archive ─────────────────────────────────────────────


def test_import_pre_tree_archive_links_rows_linearly():
    from services import user_export

    rows_ = [
        {"conversation_id": "c", "message_id": "m1", "seq": 1},
        {"conversation_id": "c", "message_id": "m2", "seq": 2},
        {"conversation_id": "d", "message_id": "n1", "seq": 1},
        {"conversation_id": "c", "message_id": "m3", "seq": 3},
    ]
    user_export._assign_import_parents(rows_)
    assert [r["parent_message_id"] for r in rows_] == [None, "m1", None, "m2"]


def test_import_tree_archive_keeps_root_siblings_and_leaf():
    from services import user_export

    rows_ = [
        {"conversation_id": "c", "message_id": "m1", "seq": 1, "parent_message_id": None},
        {"conversation_id": "c", "message_id": "m2", "seq": 2, "parent_message_id": None},
        {"conversation_id": "c", "message_id": "m3", "seq": 3, "parent_message_id": "m2"},
    ]
    user_export._assign_import_parents(rows_)
    assert [r["parent_message_id"] for r in rows_] == [None, None, "m2"]


def test_import_of_a_pre_tree_archive_on_the_database(db):
    """Added at /verify-plan: the import path end to end on Postgres — a pre-tree archive's
    rows (no ``parent_message_id`` key, shuffled) become one line, the leaf is the last row
    and the chat counts as summarised through its highest ``seq``."""
    from services import user_export

    chat = new_chat()
    db.execute(
        "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s, 'alice')", (chat,)
    )
    ids = [str(uuid.uuid4()) for _ in range(4)]
    batch = [
        {
            "conversation_id": chat,
            "user_id": "alice",
            "message_id": ids[i],
            "seq": i + 1,
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"m{i + 1}",
        }
        for i in (2, 0, 3, 1)
    ]
    user_export._sort_web_messages_for_import(batch)
    user_export._assign_import_parents(batch)
    inserted, skipped = user_export._insert_rows_for_table(
        db, "web_messages", batch, on_conflict=True
    )
    assert (inserted, skipped) == (4, 0)
    user_export._recount_imported_chats(db, "alice")
    got = rows(db, chat)
    assert [r["parent"] for r in got] == [None, ids[0], ids[1], ids[2]]
    head = wc(db, chat)
    assert str(head["current_leaf_id"]) == ids[3]
    assert head["summarised_through_seq"] == 4 and head["message_count"] == 4
    assert texts(chat) == ["m1", "m2", "m3", "m4"]


def test_import_inserts_a_tree_and_skips_a_failed_rows_subtree(db):
    """A row that cannot be inserted takes its descendants with it (the parent FK), and the
    chat opens on its latest remaining row."""
    from services import user_export

    chat = new_chat()
    db.execute(
        "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s, 'alice')", (chat,)
    )
    ids = [str(uuid.uuid4()) for _ in range(4)]
    base = {"conversation_id": chat, "user_id": "alice", "content": "x"}
    batch = [
        {**base, "message_id": ids[0], "seq": 1, "role": "user", "parent_message_id": None},
        # a bad row: an invalid role breaks the CHECK, so it is skipped
        {**base, "message_id": ids[1], "seq": 2, "role": "bogus", "parent_message_id": ids[0]},
        {**base, "message_id": ids[2], "seq": 3, "role": "assistant", "parent_message_id": ids[1]},
        {**base, "message_id": ids[3], "seq": 4, "role": "assistant", "parent_message_id": ids[0]},
    ]
    inserted, skipped = user_export._insert_rows_for_table(
        db, "web_messages", batch, on_conflict=True
    )
    assert inserted == 2 and skipped == 2
    db.execute(
        "UPDATE web_conversations SET current_leaf_id = %s::uuid WHERE conversation_id = %s::uuid",
        (ids[2], chat),  # a dangling leaf: its row was skipped
    )
    assert [m.message_id for m in shown(chat)] == [ids[0], ids[3]]
