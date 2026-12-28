# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""An admin gives what a deleted member shared to someone else, or deletes it (LUM-188).

Builds on the fixtures of ``test_user_erasure_live.py``: a real Postgres and throwaway
members, files and vectors. Skips when Postgres is unreachable.
"""
# ruff: noqa: F811 - pytest fixtures are imported by name and requested by name

from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from auth import UserContext
from tests.integration.test_account_state_cascade_live import _app
from tests.integration.test_account_state_cascade_live import _connect
from tests.integration.test_account_state_cascade_live import _h
from tests.integration.test_account_state_cascade_live import _login
from tests.integration.test_account_state_cascade_live import auth_env  # noqa: F401
from tests.integration.test_account_state_cascade_live import cast  # noqa: F401
from tests.integration.test_account_state_cascade_live import live_postgres  # noqa: F401
from tests.integration.test_user_erasure_live import _points
from tests.integration.test_user_erasure_live import _rows
from tests.integration.test_user_erasure_live import shared_things  # noqa: F401
from tests.integration.test_user_erasure_live import stores  # noqa: F401

import config
from services import kept_items
from services import user_erasure


class _Embedder:
    vector_size = 1

    def ping(self) -> bool:
        return True

    def embed(self, _text: str) -> list[float]:
        return [0.0]


def kept_admin(cast, stores, monkeypatch) -> tuple[UserContext, str]:
    """An admin with their email, and vectors a transfer can copy. Call it before the erasure."""

    def scroll(name, *, user_id, file_path, scope=None, with_vectors=False):
        found = []
        for point in stores.vectors._collections.get(name, []):
            p = point["payload"]
            same = p.get("user_id") == user_id and p.get("file_path") == file_path
            if same and scope in (None, p.get("scope")):
                found.append({"id": point["id"], "payload": dict(p), "vector": point["vector"]})
        return found

    if not hasattr(stores.vectors, "scroll_collection"):
        monkeypatch.setattr(stores.vectors, "scroll_collection", scroll, raising=False)
    monkeypatch.setattr(config, "get_embedder", _Embedder)
    for point in stores.vectors._collections["documents"]:
        stores.vectors.set_payload(
            "documents",
            {"chunk_index": 0},
            {"must": [{"key": "user_id", "match": {"value": point["payload"]["user_id"]}}]},
        )

    admin_id, email = cast.user("admin", "admin")
    return UserContext(user_id=admin_id, is_authenticated=True, role="admin"), email


@pytest.fixture
def kept(cast, live_postgres, stores, shared_things, monkeypatch):
    """The member is gone; an admin and two members stay. ``ids`` are the kept items."""

    admin_ctx, admin_email = kept_admin(cast, stores, monkeypatch)
    heir_id, _ = cast.user("heir")
    reader_id, _ = cast.user("reader")
    receipt = user_erasure.erase_member(shared_things.owner, by_admin_user_id=admin_ctx.user_id)
    assert receipt.status == "complete"

    def item_id(table: str, pk: str) -> str:
        row = live_postgres.fetch_one(
            f"SELECT {pk}::text AS id FROM {table} WHERE user_id = %s", (shared_things.owner,)
        )
        return row["id"]

    class Kept:
        owner = shared_things.owner
        file = shared_things.file
        heir = heir_id
        reader = reader_id
        email = admin_email
        admin = admin_ctx
        ids = {
            "notes": item_id("notes", "note_id"),
            "files": item_id("file_index", "id"),
            "entities": item_id("entities", "entity_id"),
            "projects": shared_things.project_id,
        }

        @classmethod
        def give(cls, resource: str) -> None:
            kept_items.transfer(
                actor=cls.admin, resource=resource, pk=cls.ids[resource], to_user_id=cls.heir
            )

    yield Kept
    ms = _connect()  # the app of a route test closed the pool
    for table in ("captures", "entity_relations", "chat_attachments"):
        ms.execute(f"DELETE FROM {table} WHERE user_id = ANY(%s)", ([heir_id, reader_id],))


def _pair(ms, table: str, pk: str, owner: str) -> tuple[dict, dict]:
    """The private row and its household copy; nothing else may be there."""
    rows = ms.fetch_all(f"SELECT *, {pk}::text AS id_ FROM {table} WHERE user_id = %s", (owner,))
    by_scope = {r["scope"]: r for r in rows}
    assert len(rows) == 2 and set(by_scope) == {"personal", "shared"}
    assert str(by_scope["shared"]["published_from"]) == by_scope["personal"]["id_"]
    return by_scope["personal"], by_scope["shared"]


def _scopes(stores, collection: str, owner: str) -> list[str]:
    points = stores.vectors._collections[collection]
    return sorted(p["payload"]["scope"] for p in points if p["payload"]["user_id"] == owner)


def test_a_document_moves_with_its_file_its_text_and_its_entries(kept, live_postgres, stores):
    from services import documents

    ms = live_postgres
    ms.execute(
        "INSERT INTO entity_hidden (user_id, entity_key) VALUES (%s, %s)",
        (kept.reader, kept.ids["entities"]),
    )
    ms.execute(
        "INSERT INTO chat_attachments (id, user_id, original_filename, stored_suffix, mime_type, "
        "kind, size_bytes, status, source, document_id, project_id) "
        "VALUES (gen_random_uuid(), %s, 'lease.pdf', '.pdf', 'application/pdf', 'document', 0, "
        "'ready', 'library', %s, %s)",
        (kept.owner, int(kept.ids["files"]), kept.ids["projects"]),
    )
    kept.give("files")

    private, shared = _pair(ms, "file_index", "id", kept.heir)
    new_file = stores.root / "uploads" / kept.heir / kept.file.name
    assert private["file_path"] == shared["file_path"]
    assert new_file.parent == type(new_file)(private["file_path"]).parent
    assert type(new_file)(private["file_path"]).read_text() == "lease"
    assert not kept.file.exists()
    assert _scopes(stores, "documents", kept.heir) == ["personal", "shared"]

    entry, copy = _pair(ms, "entities", "entity_id", kept.heir)
    assert entry["name"] == copy["name"] == "Landlord"
    hidden = ms.fetch_all("SELECT entity_key::text AS k FROM entity_hidden", ())
    assert entry["id_"] in {h["k"] for h in hidden}

    link = ms.fetch_one(
        "SELECT document_id FROM chat_attachments WHERE project_id = %s", (kept.ids["projects"],)
    )
    assert link["document_id"] == private["id"]

    owner_view = documents.get_document(UserContext(kept.heir, True), private["id"])
    assert owner_view.is_owner and owner_view.source_available
    reader_view = documents.get_document(UserContext(kept.reader, True), shared["id"])
    assert not reader_view.is_owner and reader_view.source_available

    left = {t: n for t, n in _rows(ms, kept.owner).items() if n}
    assert left == {"notes": 1, "projects": 1, "chat_attachments": 1}
    assert _points(stores, kept.owner) == 1  # the note's


def test_a_note_becomes_an_editable_note_that_stays_shared(kept, live_postgres, stores):
    kept.give("notes")
    ms = live_postgres
    note, copy = _pair(ms, "notes", "note_id", kept.heir)
    assert note["text"] == copy["text"] == "Bins go out on Monday"
    capture = ms.fetch_one("SELECT * FROM captures WHERE user_id = %s", (kept.heir,))
    assert str(capture["note_id"]) == note["id_"] and capture["text"] == note["text"]
    assert _scopes(stores, "conversations", kept.heir) == ["personal", "shared"]
    assert _rows(ms, kept.owner)["notes"] == 0


def test_an_entry_moves_and_its_document_still_names_it(kept, live_postgres, stores):
    from services import documents

    ms = live_postgres
    kept.give("entities")
    entry, _copy = _pair(ms, "entities", "entity_id", kept.heir)
    assert _scopes(stores, "entities", kept.heir) == ["personal", "shared"]
    assert _rows(ms, kept.owner)["entities"] == 0

    # The document follows later and joins the entry instead of making a second one.
    kept.give("files")
    again, _copy = _pair(ms, "entities", "entity_id", kept.heir)
    assert again["id_"] == entry["id_"]
    doc, _ = _pair(ms, "file_index", "id", kept.heir)
    detail = documents.get_document(UserContext(kept.heir, True), doc["id"])
    assert [e.name for e in detail.entities] == ["Landlord"]


def test_a_transfer_holds_the_new_documents_lock_too(kept, live_postgres, monkeypatch):
    from services.share_lock import SHARE_DOCUMENT_ADVISORY_KEY1

    held: list[tuple[bool, bool]] = []

    def free(document_id: int) -> bool:
        conn = live_postgres.new_lock_connection()  # closing it gives the lock back
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_try_advisory_lock(%s::integer, %s::integer)",
                    (SHARE_DOCUMENT_ADVISORY_KEY1, document_id),
                )
                return cur.fetchone()[0]
        finally:
            conn.close()

    def watch(module, step):
        real = getattr(module, step)

        def watched(*args, **kwargs):
            new = live_postgres.fetch_one(
                "SELECT id FROM file_index WHERE user_id = %s AND scope = 'personal'",
                (kept.heir,),
            )
            held.append((not free(int(kept.ids["files"])), not free(int(new["id"]))))
            return real(*args, **kwargs)

        monkeypatch.setattr(module, step, watched)

    watch(kept_items, "_copy_chunks")
    watch(kept_items.projection, "unproject_file")
    kept.give("files")
    assert held == [(True, True), (True, True)]


@pytest.mark.parametrize(
    ("resource", "module", "step"),
    [
        ("files", "projection", "unproject_file"),
        ("notes", "projection", "unproject_note"),
        ("entities", "projection", "unproject_entity"),
    ],
)
def test_a_transfer_that_stopped_half_way_is_finished_by_asking_again(
    kept, live_postgres, monkeypatch, resource, module, step
):
    table, pk = {
        "files": ("file_index", "id"),
        "notes": ("notes", "note_id"),
        "entities": ("entities", "entity_id"),
    }[resource]

    def down(*_a, **_k):
        raise ConnectionError

    with monkeypatch.context() as broken:
        broken.setattr(getattr(kept_items, module), step, down)
        with pytest.raises(kept_items.TransferIncomplete):
            kept.give(resource)
    assert _rows(live_postgres, kept.owner)[table] == 1, "the household still has it"
    if resource == "files":
        assert kept.file.exists()

    kept.give(resource)
    _pair(live_postgres, table, pk, kept.heir)
    assert _rows(live_postgres, kept.owner)[table] == 0


def test_a_project_gets_a_new_owner_or_is_deleted(kept, live_postgres):
    from services import projects

    kept.give("projects")
    project = projects.get_visible(UserContext(kept.heir, True), kept.ids["projects"])
    assert project.owner_user_id == kept.heir and project.scope == "shared"

    # It has an owner again, so it is theirs to delete.
    with pytest.raises(kept_items.KeptItemNotFound):
        kept_items.delete_kept_project(actor=kept.admin, project_id=kept.ids["projects"])


def _at_once(*jobs) -> list:
    """Run the jobs at the same moment; return each one's result or its exception."""
    ready = threading.Barrier(len(jobs))

    def run(job):
        ready.wait(timeout=10)
        try:
            return job()
        except Exception as exc:  # noqa: BLE001 - the test looks at it
            return exc

    with ThreadPoolExecutor(len(jobs)) as pool:
        return [f.result(timeout=60) for f in [pool.submit(run, job) for job in jobs]]


@pytest.mark.parametrize("resource", ["notes", "files", "entities", "projects"])
def test_two_admins_transferring_the_same_item_make_one_transfer(
    kept, live_postgres, monkeypatch, resource
):
    looked_up = kept_items._kept_row

    def slow(*args):
        row = looked_up(*args)
        time.sleep(0.3)  # long enough for the other admin to look it up too
        return row

    monkeypatch.setattr(kept_items, "_kept_row", slow)

    def give(to: str):
        return lambda: kept_items.transfer(
            actor=kept.admin, resource=resource, pk=kept.ids[resource], to_user_id=to
        )

    results = _at_once(give(kept.heir), give(kept.reader))
    assert sorted(type(r).__name__ for r in results) == ["KeptItemNotFound", "NoneType"]
    winner, loser = (kept.heir, kept.reader) if results[0] is None else (kept.reader, kept.heir)
    table = {"files": "file_index"}.get(resource, resource)
    assert _rows(live_postgres, winner)[table] >= 1
    assert _rows(live_postgres, loser)[table] == 0
    assert _rows(live_postgres, kept.owner)[table] == 0


@pytest.mark.parametrize("resource", ["notes", "projects"])
def test_a_delete_during_a_transfer_waits_and_finds_nothing(
    kept, live_postgres, monkeypatch, resource
):
    from services.admin_unshare import SharedItemNotFound
    from services.admin_unshare import admin_unshare

    started = threading.Event()
    audit = kept_items._audit

    def slow_audit(action, *args, **more):
        audit(action, *args, **more)
        if action == "admin_transfer_kept_item":
            started.set()
            time.sleep(0.5)

    monkeypatch.setattr(kept_items, "_audit", slow_audit)
    pk = kept.ids[resource]

    def delete():
        assert started.wait(timeout=10)
        if resource == "projects":
            return kept_items.delete_kept_project(actor=kept.admin, project_id=pk)
        return admin_unshare(actor=kept.admin, resource=resource, pk=pk)

    given, deleted = _at_once(lambda: kept.give(resource), delete)
    assert given is None
    assert isinstance(deleted, (kept_items.KeptItemNotFound, SharedItemNotFound)), deleted
    assert _rows(live_postgres, kept.heir)[resource] >= 1


def test_only_kept_items_and_only_to_an_active_member(kept, live_postgres):
    def give(resource="notes", pk=None, to=None):
        kept_items.transfer(
            actor=kept.admin,
            resource=resource,
            pk=pk or kept.ids.get(resource, str(uuid.uuid4())),
            to_user_id=to or kept.heir,
        )

    ms = live_postgres
    private = ms.fetch_one(
        "INSERT INTO notes (text, user_id) VALUES ('mine', %s) RETURNING note_id::text AS id",
        (kept.reader,),
    )
    ms.execute(
        "UPDATE notes SET scope = 'shared', published_from = note_id WHERE note_id = %s",
        (private["id"],),
    )
    for pk in (private["id"], str(uuid.uuid4()), "nonsense"):
        with pytest.raises(kept_items.KeptItemNotFound):
            give(pk=pk)
    for resource in ("signals", "sessions", "audio_memos"):
        with pytest.raises(kept_items.NotTransferable):
            give(resource=resource)
    with pytest.raises(kept_items.NewOwnerNotFound):
        give(to="nobody")
    ms.execute("UPDATE users SET disabled = TRUE WHERE id = %s", (kept.heir,))
    with pytest.raises(kept_items.NewOwnerNotFound):
        give()
    ms.execute("UPDATE users SET disabled = FALSE WHERE id = %s", (kept.heir,))
    ms.execute(
        "UPDATE member_erasures SET kept_items = '[[\"a\", 1, 2]]' WHERE erased_user_id = %s",
        (kept.owner,),
    )
    with pytest.raises(kept_items.StillErasing):
        give()
    assert _rows(ms, kept.owner)["notes"] == 1


def test_a_document_of_a_library_folder_follows_its_file(kept, live_postgres, stores, monkeypatch):
    """The next folder scan would read it again for the account that owns the folder."""
    library = stores.root / "library"
    library.mkdir()
    (library / "manual.pdf").write_text("manual")
    monkeypatch.setenv("INGEST_PATHS", f'["{library}"]')
    live_postgres.execute(
        "UPDATE file_index SET file_path = %s WHERE id = %s",
        (str(library / "manual.pdf"), int(kept.ids["files"])),
    )
    base = "/api/v1/admin/shared-items"
    with _app() as client:
        headers = _h(_login(client, kept.email))
        listed = client.get(base, headers=headers).json()["items"]
        mine = {i["resource_type"]: i for i in listed if i["source_owner_id"] == kept.owner}
        assert mine["files"]["can_transfer"] is False and mine["notes"]["can_transfer"] is True
        r = client.post(
            f"{base}/files/{kept.ids['files']}/transfer",
            headers=headers,
            json={"user_id": kept.heir},
        )
        assert r.status_code == 422 and r.json()["detail"]["error"] == "in_library_folder"
        # An upload can be given away also when the uploads lie inside a library folder.
        monkeypatch.setenv("INGEST_PATHS", f'["{stores.root}"]')
        assert kept_items._in_library_folder(str(library / "manual.pdf"), kept.owner)
        assert not kept_items._in_library_folder(str(kept.file), kept.owner)
    assert (library / "manual.pdf").exists()


def test_the_admin_routes(kept, live_postgres):
    base = "/api/v1/admin/shared-items"
    with _app() as client:
        headers = _h(_login(client, kept.email))
        listed = client.get(base, headers=headers).json()["items"]
        mine = {i["resource_type"]: i for i in listed if i["source_owner_id"] == kept.owner}
        assert set(mine) == {"notes", "files", "entities", "projects"}
        assert all(i["owner_deleted"] and i["can_transfer"] for i in mine.values())

        note = f"{base}/notes/{kept.ids['notes']}/transfer"
        done = client.post(note, headers=headers, json={"user_id": kept.heir})
        assert done.status_code == 200 and done.json()["new_owner_id"] == kept.heir
        assert client.post(note, headers=headers, json={"user_id": kept.heir}).status_code == 404
        signal = f"{base}/signals/{uuid.uuid4()}/transfer"
        refused = client.post(signal, headers=headers, json={"user_id": kept.heir})
        assert refused.status_code == 422
        assert refused.json()["detail"]["error"] == "not_transferable"

        project = f"{base}/projects/{kept.ids['projects']}"
        assert client.delete(project, headers=headers).status_code == 200
        assert client.delete(project, headers=headers).status_code == 404
    ms = _connect()
    assert _rows(ms, kept.owner)["projects"] == 0
    audited = ms.fetch_all(
        "SELECT action_name FROM audit_log WHERE user_id = %s", (kept.admin.user_id,)
    )
    assert {"admin_transfer_kept_item", "admin_delete_kept_project"} <= {
        a["action_name"] for a in audited
    }


def test_a_chat_of_another_member_keeps_the_document_after_a_transfer(kept, live_postgres):
    """The new owner's own chat moves to their private document, not to the household copy."""
    from services import chat_attachments

    ms = live_postgres
    reader, heir = UserContext(kept.reader, True), UserContext(kept.heir, True)
    chats = {}
    for user in (reader, heir):
        chat, message = str(uuid.uuid4()), str(uuid.uuid4())
        ms.execute(
            "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s, %s)",
            (chat, user.user_id),
        )
        ms.execute(
            "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
            "VALUES (%s, %s, %s, 'user', 'what does it say?')",
            (message, chat, user.user_id),
        )
        attached = chat_attachments.create_from_library(
            user=user, document_id=int(kept.ids["files"])
        )
        ms.execute(
            "UPDATE chat_attachments SET conversation_id = %s, message_id = %s WHERE id = %s",
            (chat, message, attached.id),
        )
        chats[user.user_id] = chat, message

    def read(user: UserContext):
        chat, message = chats[user.user_id]
        found = chat_attachments.message_attachments(user, chat, [message])[message][0]
        return found.library, found.document_id

    try:
        kept.give("files")

        private, shared = _pair(ms, "file_index", "id", kept.heir)
        assert read(reader) == ("kept", shared["id"])
        assert read(heir) == ("kept", private["id"])
    finally:
        ms.execute(
            "DELETE FROM web_conversations WHERE conversation_id = ANY(%s::uuid[])",
            ([chat for chat, _message in chats.values()],),
        )


def test_a_transfer_that_stops_keeps_the_project_link(kept, live_postgres, monkeypatch):
    ms = live_postgres

    def link(document_id: int) -> None:
        ms.execute(
            "INSERT INTO chat_attachments (id, user_id, original_filename, stored_suffix, "
            "mime_type, kind, size_bytes, status, source, document_id, project_id) "
            "VALUES (gen_random_uuid(), %s, 'lease.pdf', '.pdf', 'application/pdf', "
            "'document', 0, 'ready', 'library', %s, %s)",
            (kept.owner, document_id, kept.ids["projects"]),
        )

    def links() -> list[int]:
        rows = ms.fetch_all(
            "SELECT document_id FROM chat_attachments WHERE project_id = %s",
            (kept.ids["projects"],),
        )
        return [int(r["document_id"]) for r in rows]

    link(int(kept.ids["files"]))

    def down(*_a, **_k):
        raise ConnectionError

    with monkeypatch.context() as broken:
        broken.setattr(kept_items.projection, "project_file_with_status", down)
        with pytest.raises(kept_items.TransferIncomplete):
            kept.give("files")

    link(2_000_000_000)  # names no document: the sweep removes it, which shows that it ran
    ms.execute(
        "UPDATE member_erasures SET completed_at = NULL, next_attempt_at = NOW() "
        "- INTERVAL '1 second' WHERE erased_user_id = %s",
        (kept.owner,),
    )
    user_erasure.sweep_erasures()
    assert links() == [int(kept.ids["files"])]

    kept.give("files")

    private, _shared = _pair(ms, "file_index", "id", kept.heir)
    assert links() == [int(private["id_"])]


# ── the links of an entry that is given away early ───────────────────────────────


def _sweep_now(ms, owner: str) -> None:
    ms.execute(
        "UPDATE member_erasures SET next_attempt_at = NOW() WHERE erased_user_id = %s", (owner,)
    )
    user_erasure.sweep_erasures()


def _linked_to(ms, entry_id: str) -> list[str]:
    rows = ms.fetch_all("SELECT user_id FROM entity_relations WHERE source_id = %s", (entry_id,))
    return [r["user_id"] for r in rows]


def _given_entry(kept, ms) -> str:
    """The kept entry, given to the heir, after the erasure has swept again."""
    kept.give("entities")
    entry, _copy = _pair(ms, "entities", "entity_id", kept.heir)
    stray = ms.fetch_one(
        "INSERT INTO entities (name, entity_type, user_id) VALUES ('Late', 'PERSON', %s) "
        "RETURNING entity_id",
        (kept.owner,),
    )
    ms.execute(
        "INSERT INTO entity_relations (source_id, relation_type, evidence_type, evidence_id, "
        "user_id) VALUES (%s, 'MENTIONED_IN', 'DOCUMENT', '/late', %s)",
        (stray["entity_id"], kept.owner),
    )
    _sweep_now(ms, kept.owner)
    # an erased member's other links still go
    assert _linked_to(ms, stray["entity_id"]) == []
    return entry["id_"]


def test_a_given_entry_keeps_its_links_and_only_its_name_travels_on(kept, live_postgres, stores):
    ms = live_postgres
    entry = _given_entry(kept, ms)
    assert _linked_to(ms, entry) == [kept.owner]
    ms.execute(
        "INSERT INTO entity_hidden (user_id, entity_key) VALUES (%s, %s)", (kept.reader, entry)
    )
    ms.execute(
        "UPDATE entities SET context_tags = '{their-own}', aliases = '{Another}', "
        "extraction_quality = 0.9 WHERE entity_id = %s",
        (entry,),
    )
    third = kept.admin.user_id

    kept_items.transfer(actor=kept.admin, resource="files", pk=kept.ids["files"], to_user_id=third)

    theirs = ms.fetch_one(
        "SELECT * FROM entities WHERE user_id = %s AND scope = 'personal' AND name = 'Landlord'",
        (third,),
    )
    assert theirs["entity_type"] == "PERSON"
    assert theirs["aliases"] == [] and theirs["context_tags"] == []
    assert theirs["extraction_quality"] != pytest.approx(0.9)
    hidden = ms.fetch_all("SELECT entity_key::text AS k FROM entity_hidden", ())
    assert str(theirs["entity_id"]) in {h["k"] for h in hidden}


def test_deleting_a_kept_document_takes_the_links_of_a_given_entry(kept, live_postgres, stores):
    from services import admin_unshare

    ms = live_postgres
    entry = _given_entry(kept, ms)

    admin_unshare.admin_unshare(actor=kept.admin, resource="files", pk=kept.ids["files"])

    assert _linked_to(ms, entry) == []


def test_a_given_entry_merged_away_keeps_its_links_and_undo_returns_them(
    kept, live_postgres, stores
):
    from services import entity_merge

    ms = live_postgres
    entry = _given_entry(kept, ms)
    survivor = str(
        ms.fetch_one(
            "INSERT INTO entities (name, entity_type, user_id) VALUES ('Owner', 'PERSON', %s) "
            "RETURNING entity_id",
            (kept.heir,),
        )["entity_id"]
    )

    def merge():
        return entity_merge.merge_entities(
            survivor, entry, kept.heir, origin="member", acted_by=kept.heir, keep_name="winner"
        )

    merged = merge()

    assert _linked_to(ms, survivor) == [kept.owner]

    with ms.transaction():
        out = entity_merge.undo_in_transaction(
            ms, merge_id=merged.merge_id, user_id=kept.heir, acted_by=kept.heir
        )
    entity_merge.after_undo_commit(out)

    assert _linked_to(ms, entry) == [kept.owner]
    assert _linked_to(ms, survivor) == []

    merge()
    # the household copy keeps the name it has; the private row changes without it
    ms.execute(
        "UPDATE entities SET name = 'Private name', aliases = '{Private}' WHERE entity_id = %s",
        (survivor,),
    )
    third = kept.admin.user_id

    kept_items.transfer(actor=kept.admin, resource="files", pk=kept.ids["files"], to_user_id=third)

    theirs = ms.fetch_all(
        "SELECT name, aliases FROM entities WHERE user_id = %s AND scope = 'personal'", (third,)
    )
    assert [(t["name"], t["aliases"]) for t in theirs] == [("Owner", [])]


@pytest.mark.parametrize("how", ["rename", "merge"])
def test_an_entry_its_new_owner_unshared_passes_nothing_on(kept, live_postgres, stores, how):
    from services import entity_merge
    from services import projection

    ms = live_postgres
    entry = _given_entry(kept, ms)
    projection.unproject_entity(entry)
    if how == "merge":
        own = ms.fetch_one(
            "INSERT INTO entities (name, entity_type, user_id) "
            "VALUES ('My secret name', 'PERSON', %s) RETURNING entity_id",
            (kept.heir,),
        )
        entity_merge.merge_entities(
            str(own["entity_id"]), entry, kept.heir, origin="member", acted_by=kept.heir
        )
    else:
        ms.execute("UPDATE entities SET name = 'My secret name' WHERE entity_id = %s", (entry,))
    third = kept.admin.user_id

    kept_items.transfer(actor=kept.admin, resource="files", pk=kept.ids["files"], to_user_id=third)

    assert ms.fetch_all("SELECT name, scope FROM entities WHERE user_id = %s", (third,)) == []


def test_a_given_entry_still_shared_passes_on_what_the_household_sees(kept, live_postgres, stores):
    ms = live_postgres
    entry = _given_entry(kept, ms)
    ms.execute(
        "UPDATE entities SET name = 'My secret name', entity_type = 'ORG' WHERE entity_id = %s",
        (entry,),
    )
    third = kept.admin.user_id

    kept_items.transfer(actor=kept.admin, resource="files", pk=kept.ids["files"], to_user_id=third)

    theirs = ms.fetch_all("SELECT name, entity_type FROM entities WHERE user_id = %s", (third,))
    assert {(t["name"], t["entity_type"]) for t in theirs} == {("Landlord", "PERSON")}


def test_a_kept_document_counts_only_the_entries_it_lists(kept, live_postgres, stores):
    from services import documents

    ms = live_postgres
    reader = UserContext(kept.reader, True)
    doc_id = int(kept.ids["files"])

    def counts():
        detail = documents.get_document(reader, doc_id)
        rows, _more = documents.list_document_page(reader, limit=50)
        (row,) = [r for r in rows if r.document_id == doc_id]
        return row.entity_count, detail.entity_count, len(detail.entities)

    assert counts() == (1, 1, 1)
    _given_entry(kept, ms)
    assert counts() == (0, 0, 0)
