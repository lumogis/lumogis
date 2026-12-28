# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Projects on a real Postgres (LUM-1040): CRUD, isolation, files, the turn's project.

Scratch database of ``_chat_attachments_db`` (migration 104 applied). Skips without a
Postgres; fails under ``LUMOGIS_REQUIRE_INTEGRATION_DB=1``. Anna owns, Ben is a member,
Carol is an admin (no god-mode).
"""

from __future__ import annotations

import uuid

import pytest
from auth import UserContext
from services.document_scope import readable_copies
from tests._chat_attachments_db import FakeVectorStore
from tests._chat_attachments_db import prepare_env
from tests._chat_attachments_db import scratch_attachments_db

import config
from services import conversations as conv
from services import projects

ANNA = UserContext(user_id="anna", is_authenticated=True, role="user", allows_shared=True)
BEN = UserContext(user_id="ben", is_authenticated=True, role="user", allows_shared=True)
BEN_NO_SHARE = UserContext(user_id="ben", is_authenticated=True, role="user", allows_shared=False)
ANNA_NO_SHARE = UserContext(user_id="anna", is_authenticated=True, role="user", allows_shared=False)
CAROL = UserContext(user_id="carol", is_authenticated=True, role="admin", allows_shared=True)
BIG = 1_000_000


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def env(monkeypatch, tmp_path, store):
    prepare_env(monkeypatch, tmp_path, store, inline=True)
    store.execute(
        "TRUNCATE file_index, users, projects, web_conversations RESTART IDENTITY CASCADE"
    )
    store.execute("INSERT INTO users (id) VALUES ('anna'), ('ben'), ('carol')")
    vs = FakeVectorStore()
    monkeypatch.setitem(config._instances, "vector_store", vs)
    return vs


def _doc(store, path, *, owner="anna", scope="personal", chunks=3, name=None, pf=None) -> int:
    return store.fetch_one(
        "INSERT INTO file_index (file_path, user_id, scope, chunk_count, display_name, "
        "file_type, published_from) VALUES (%s, %s, %s, %s, %s, '.pdf', %s) RETURNING id",
        (path, owner, scope, chunks, name, pf),
    )["id"]


def _chat(store, user, project_id=None, title="t") -> str:
    cid = str(uuid.uuid4())
    store.execute(
        "INSERT INTO web_conversations "
        "(conversation_id, user_id, title, message_count, project_id) "
        "VALUES (%s::uuid, %s, %s, 1, %s)",
        (cid, user, title, project_id),
    )
    return cid


def _chat_project(store, cid):
    row = store.fetch_one(
        "SELECT project_id::text AS p FROM web_conversations WHERE conversation_id = %s::uuid",
        (cid,),
    )
    return row["p"]


# ── create / limits / isolation ──────────────────────────────────────────────


def test_create_cleans_and_limits(env):
    p = projects.create(ANNA, "  Bath\x00room\n ", "Line 1\n\x07Line 2 ")
    assert p.name == "Bathroom" and p.instructions == "Line 1\nLine 2" and p.scope == "personal"
    for bad in ("", "   ", "x" * 81):
        with pytest.raises(projects.InvalidProjectName):
            projects.create(ANNA, bad)
    with pytest.raises(projects.InvalidProjectInstructions):
        projects.create(ANNA, "ok", "y" * 2001)
    projects.create(ANNA, "ok", "y" * 2000)


def test_create_cap_100(env, store):
    for i in range(100):
        store.execute(
            "INSERT INTO projects (project_id, user_id, name) VALUES (%s::uuid, 'anna', %s)",
            (str(uuid.uuid4()), f"p{i}"),
        )
    with pytest.raises(projects.TooManyProjects):
        projects.create(ANNA, "one too many")
    projects.create(BEN, "Ben may")


def test_personal_project_is_invisible_to_everyone_else(env):
    p = projects.create(ANNA, "Mine")
    for other in (BEN, CAROL):
        with pytest.raises(projects.ProjectNotFound):
            projects.get_visible(other, p.project_id)
        with pytest.raises(projects.ProjectNotFound):
            projects.update(other, p.project_id, name="x")
        with pytest.raises(projects.ProjectNotFound):
            projects.delete(other, p.project_id)
        assert projects.list_visible(other) == []
    with pytest.raises(projects.ProjectNotFound):
        projects.get_visible(ANNA, "not-a-uuid")


def test_shared_project_is_read_only_for_others(env):
    p = projects.create(ANNA, "Shared one", "Be brief")
    projects.share(ANNA, p.project_id)
    got = projects.get_visible(BEN, p.project_id)
    assert got.scope == "shared" and not got.is_owner(BEN)
    for call in (
        lambda: projects.update(BEN, p.project_id, name="x"),
        lambda: projects.delete(BEN, p.project_id),
        lambda: projects.share(BEN, p.project_id),
        lambda: projects.unshare(BEN, p.project_id),
        lambda: projects.add_file(BEN, p.project_id, 1),
        lambda: projects.remove_file(BEN, p.project_id, str(uuid.uuid4())),
    ):
        with pytest.raises(projects.NotProjectOwner):
            call()
    with pytest.raises(projects.ProjectNotFound):  # allows_shared is false for Ben
        projects.get_visible(BEN_NO_SHARE, p.project_id)
    assert projects.update(ANNA, p.project_id).project_id == p.project_id  # empty update


def test_owner_without_shared_access_keeps_own_shared_project(env, store):
    p = projects.create(ANNA, "Mine, shared")
    projects.share(ANNA, p.project_id)
    cid = _chat(store, "anna", p.project_id)
    assert projects.get_visible(ANNA_NO_SHARE, p.project_id).project_id == p.project_id
    assert [i.project.project_id for i in projects.list_visible(ANNA_NO_SHARE)] == [p.project_id]
    boundary = projects.recall_boundary(ANNA_NO_SHARE, p.project_id)
    assert boundary.mode == "project" and boundary.ids == (cid,)
    assert projects.recall_boundary(ANNA_NO_SHARE, None).ids == (cid,)
    turn = projects.project_for_turn(ANNA_NO_SHARE, cid, None)
    assert turn.state == "project" and turn.project_id == p.project_id
    with pytest.raises(projects.ProjectNotFound):
        projects.get_visible(BEN_NO_SHARE, p.project_id)


def test_unshare_clears_other_members_chats(env, store):
    p = projects.create(ANNA, "Team")
    projects.share(ANNA, p.project_id)
    anna_chat = _chat(store, "anna", p.project_id)
    ben_chat = _chat(store, "ben", p.project_id)
    assert projects.list_visible(BEN)[0].chat_count == 1
    out = projects.unshare(ANNA, p.project_id)
    assert out.scope == "personal"
    assert _chat_project(store, ben_chat) is None
    assert _chat_project(store, anna_chat) == p.project_id
    assert projects.unshare(ANNA, p.project_id).scope == "personal"  # idempotent


def test_delete_keeps_chats_and_documents_and_drops_file_links(env, store):
    p = projects.create(ANNA, "Gone soon")
    doc = _doc(store, "/u/a/lease.pdf")
    projects.add_file(ANNA, p.project_id, doc)
    cid = _chat(store, "anna", p.project_id)
    projects.delete(ANNA, p.project_id)
    assert _chat_project(store, cid) is None
    assert store.fetch_one("SELECT COUNT(*) AS n FROM file_index")["n"] == 1
    assert store.fetch_one("SELECT COUNT(*) AS n FROM chat_attachments")["n"] == 0


def test_list_counts(env, store):
    p = projects.create(ANNA, "Counted")
    _chat(store, "anna", p.project_id)
    _chat(store, "anna", p.project_id)
    projects.add_file(ANNA, p.project_id, _doc(store, "/u/a/one.pdf"))
    (item,) = projects.list_visible(ANNA)
    assert (item.chat_count, item.file_count) == (2, 1)


# ── the turn's project and the recall boundary ───────────────────────────────


def test_project_for_turn_rules(env, store, monkeypatch):
    mine = projects.create(ANNA, "Mine")
    other = projects.create(BEN, "Ben's personal")
    chat_in = _chat(store, "anna", mine.project_id)
    assert projects.project_for_turn(ANNA, chat_in, str(uuid.uuid4())).project_id == mine.project_id
    assert projects.project_for_turn(ANNA, None, None).state == "none"
    assert projects.project_for_turn(ANNA, str(uuid.uuid4()), mine.project_id).project_id == (
        mine.project_id
    )
    with pytest.raises(projects.ProjectNotFound):
        projects.project_for_turn(ANNA, str(uuid.uuid4()), other.project_id)
    # not the caller's chat -> none
    assert projects.project_for_turn(BEN, chat_in, None).state == "none"
    # a stored project the caller can no longer see -> none
    stale = _chat(store, "ben", mine.project_id)
    assert projects.project_for_turn(BEN, stale, None).state == "none"

    class _Boom:
        def fetch_one(self, *a, **k):
            raise RuntimeError("down")

    monkeypatch.setitem(config._instances, "metadata_store", _Boom())
    assert projects.project_for_turn(ANNA, chat_in, None).state == "unknown"


def test_recall_boundary_project_ids_and_outside(env, store):
    shared = projects.create(ANNA, "Shared")
    projects.share(ANNA, shared.project_id)
    ben_personal = projects.create(BEN, "Ben private")
    a1 = _chat(store, "anna", shared.project_id)
    b1 = _chat(store, "ben", shared.project_id)
    b2 = _chat(store, "ben", ben_personal.project_id)
    free = _chat(store, "anna")
    inside = projects.recall_boundary(ANNA, shared.project_id)
    assert (inside.mode, set(inside.ids)) == ("project", {a1, b1})
    anna_out = projects.recall_boundary(ANNA, None)
    assert anna_out.mode == "outside" and set(anna_out.ids) == {a1, b1}
    ben_out = projects.recall_boundary(BEN, None)
    assert set(ben_out.ids) == {a1, b1, b2}  # b2 sits in Ben's own project
    assert free not in anna_out.ids and free not in ben_out.ids
    # Anna cannot see Ben's personal project: b2 is not in her PROJ (decision 8)
    assert b2 not in anna_out.ids


# ── files ────────────────────────────────────────────────────────────────────


def test_add_file_checks_and_duplicates(env, store):
    p = projects.create(ANNA, "Files")
    doc = _doc(store, "/u/a/a.pdf")
    f = projects.add_file(ANNA, p.project_id, doc)
    assert f.available and f.document_id == doc and f.household_can_read is False
    with pytest.raises(projects.ProjectFileExists):
        projects.add_file(ANNA, p.project_id, doc)
    # the aborted transaction did not poison the next add
    projects.add_file(ANNA, p.project_id, _doc(store, "/u/a/b.pdf"))
    with pytest.raises(projects.DocumentNotFound):
        projects.add_file(ANNA, p.project_id, _doc(store, "/u/b/secret.pdf", owner="ben"))
    with pytest.raises(projects.DocumentNotIndexed):
        projects.add_file(ANNA, p.project_id, _doc(store, "/u/a/empty.pdf", chunks=0))
    import services.chat_attachments as ca

    assert "services.projects" not in open(ca.__file__).read().replace("projects import", "")


def test_add_file_cap_is_20(env, store):
    p = projects.create(ANNA, "Full")
    for i in range(20):
        projects.add_file(ANNA, p.project_id, _doc(store, f"/u/a/{i}.pdf"))
    with pytest.raises(projects.TooManyProjectFiles):
        projects.add_file(ANNA, p.project_id, _doc(store, "/u/a/21.pdf"))


def test_add_file_stores_source_id(env, store):
    p = projects.create(ANNA, "Source ids")
    x = _doc(store, "/u/b/ben.pdf", owner="ben")
    y = _doc(store, "/u/b/ben.pdf", owner="ben", scope="shared", pf=x)
    f = projects.add_file(ANNA, p.project_id, y)  # the picker lists Ben's shared copy Y
    stored = store.fetch_one("SELECT document_id FROM chat_attachments")["document_id"]
    assert stored == x and f.document_id == y
    with pytest.raises(projects.ProjectFileExists):  # the same document by its source id
        projects.add_file(ANNA, p.project_id, y)


def test_non_owner_gets_no_name_for_unreadable_file(env, store):
    p = projects.create(ANNA, "Docs")
    secret = _doc(store, "/u/a/Divorce settlement draft.pdf")
    shared_src = _doc(store, "/u/a/guide.pdf", name="Old name")
    projects.add_file(ANNA, p.project_id, secret)
    projects.add_file(ANNA, p.project_id, shared_src)
    shared_copy = _doc(store, "/u/a/guide.pdf", scope="shared", pf=shared_src, name="Guide")
    projects.share(ANNA, p.project_id)

    ben_files = {f.document_id: f for f in projects.list_files(BEN, p.project_id) if f.available}
    assert set(ben_files) == {shared_copy} and ben_files[shared_copy].filename == "Guide"
    unavailable = [f for f in projects.list_files(BEN, p.project_id) if not f.available]
    assert [(f.filename, f.document_id, f.household_can_read) for f in unavailable] == [
        (None, None, None)
    ]
    assert "Divorce" not in repr(projects.list_files(BEN, p.project_id))

    anna = {f.filename or "": f for f in projects.list_files(ANNA, p.project_id)}
    assert anna["Divorce settlement draft.pdf"].household_can_read is False
    guide = next(f for f in projects.list_files(ANNA, p.project_id) if f.document_id == shared_src)
    assert guide.household_can_read is True
    store.execute("UPDATE file_index SET display_name = 'Renamed' WHERE id = %s", (shared_copy,))
    assert any(f.filename == "Renamed" for f in projects.list_files(BEN, p.project_id))


def test_remove_file(env, store):
    p = projects.create(ANNA, "Rm")
    f = projects.add_file(ANNA, p.project_id, _doc(store, "/u/a/a.pdf"))
    with pytest.raises(projects.ProjectFileNotFound):
        projects.remove_file(ANNA, p.project_id, str(uuid.uuid4()))
    with pytest.raises(projects.ProjectFileNotFound):
        projects.remove_file(ANNA, p.project_id, "nope")
    projects.remove_file(ANNA, p.project_id, f.id)
    assert projects.list_files(ANNA, p.project_id) == []


# ── readable_copies ──────────────────────────────────────────────────────────


def test_readable_copies(env, store):
    x = _doc(store, "/u/a/x.pdf")
    assert readable_copies(ANNA, [x])[x].id == x
    assert readable_copies(BEN, [x]) == {}
    y = _doc(store, "/u/a/x.pdf", scope="shared", pf=x)
    assert readable_copies(BEN, [x])[x].id == y  # keyed by the requested id
    assert readable_copies(ANNA, [x])[x].id == x  # the direct row wins
    assert readable_copies(BEN_NO_SHARE, [x]) == {}
    assert readable_copies(BEN, []) == {}
    assert readable_copies(BEN, [y])[y].id == y  # a projection requested by its own id


# ── conversations carry the project ──────────────────────────────────────────


def test_move_list_and_owner_only_project_id(env, store):
    p = projects.create(ANNA, "Room")
    projects.share(ANNA, p.project_id)
    private = projects.create(ANNA, "Private")
    cid = _chat(store, "anna")
    out = conv.update_web_conversation(user_id="anna", conversation_id=cid, project_id=p.project_id)
    assert out.project_id == p.project_id
    with pytest.raises(projects.ProjectNotFound):  # Ben cannot move into Anna's personal one
        conv.update_web_conversation(
            user_id="ben", conversation_id=_chat(store, "ben"), project_id=private.project_id
        )
    rows, _ = conv.list_conversations(ANNA, scope_filter="personal", project_id=p.project_id)
    assert [r.conversation_id for r in rows] == [cid] and rows[0].project_id == p.project_id
    assert (
        conv.list_conversations(ANNA, scope_filter="personal", project_id=private.project_id)[0]
        == []
    )
    assert conv.get_conversation(ANNA, cid).project_id == p.project_id
    # absent keeps; None removes
    assert conv.update_web_conversation(
        user_id="anna", conversation_id=cid, title="T"
    ).project_id == (p.project_id)
    assert (
        conv.update_web_conversation(
            user_id="anna", conversation_id=cid, project_id=None
        ).project_id
        is None
    )


def test_fork_keeps_project_and_compat_create_checks_visibility(env, store):
    p = projects.create(ANNA, "Forky")
    private = projects.create(ANNA, "Hers")
    conv.upsert_web_conversation(
        user_id="ben", conversation_id=(c := str(uuid.uuid4())), project_id=private.project_id
    )
    assert _chat_project(store, c) is None  # another member's personal project writes NULL
    conv.upsert_web_conversation(
        user_id="anna", conversation_id=(c2 := str(uuid.uuid4())), project_id=p.project_id
    )
    assert _chat_project(store, c2) == p.project_id


def test_filing_a_chat_does_not_depend_on_allows_shared_of_a_bare_id(env, store):
    """The route checked the project with the real user (an admin's rule differs from a bare
    id's); the write path must not re-decide it with ``allows_shared`` from the database."""
    p = projects.create(ANNA, "Team")
    projects.share(ANNA, p.project_id)
    store.execute("UPDATE users SET allows_shared = FALSE WHERE id = 'carol'")
    conv.upsert_web_conversation(
        user_id="carol", conversation_id=(c := str(uuid.uuid4())), project_id=p.project_id
    )
    assert _chat_project(store, c) == p.project_id
    out = conv.update_web_conversation(
        user_id="carol", conversation_id=_chat(store, "carol"), project_id=p.project_id
    )
    assert out.project_id == p.project_id
    private = projects.create(ANNA, "Hers")
    with pytest.raises(projects.ProjectNotFound):
        conv.update_web_conversation(
            user_id="carol", conversation_id=_chat(store, "carol"), project_id=private.project_id
        )


def test_unused_user_context_allows_shared_default():
    assert UserContext(user_id="x").allows_shared is None
