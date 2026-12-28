# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Un-sharing takes the shared text out of search before it drops the row.

A row that is gone while its points remain is text the household still finds and
nobody can see or take back. The vector store here can be switched off (every call
raises, as ``QdrantStore`` does) or made to ignore deletes.
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from auth import UserContext
from fastapi import FastAPI
from fastapi.testclient import TestClient
from services.batch_handlers.share_document import ShareDocumentPayload
from services.batch_handlers.share_document import handle_share
from services.batch_handlers.share_document import handle_unshare
from tests._fakes import MockVectorStore

import config
from services import admin_unshare as admin_svc
from services import documents as doc_svc
from services import projection as proj

OWNER = "bob-uid"
ADMIN = UserContext(user_id="carol-admin", role="admin", is_authenticated=True)
SENTENCE = (
    "The shared text could not be removed from search yet, so this is still shared. "
    "Please try again."
)


class _Vectors(MockVectorStore):
    def __init__(self):
        super().__init__()
        self.down = False  # every call raises
        self.stubborn = False  # deletes "succeed" and remove nothing

    def _check(self):
        if self.down:
            raise ConnectionError("qdrant down")

    def delete(self, collection, id):
        self._check()
        if not self.stubborn:
            super().delete(collection, id)

    def delete_where(self, collection, filter):
        self._check()
        if not self.stubborn:
            super().delete_where(collection, filter)

    def count_where(self, collection, filter):
        self._check()
        return super().count_where(collection, filter)

    def ids(self, collection) -> set[str]:
        return {p["id"] for p in self._collections.get(collection, [])}


# table -> the column a projection row is identified by
_PK = {
    "notes": "note_id",
    "sessions": "session_id",
    "audio_memos": "audio_id",
    "file_index": "id",
    "entities": "entity_id",
    "signals": "signal_id",
}


class _Store:
    """Answers the queries the un-share paths send, over in-memory rows."""

    def __init__(self):
        self.rows: dict[str, list[dict]] = {t: [] for t in _PK}
        self.jobs: list[dict] = []  # user_batch_jobs
        self.on_delete = None  # runs just before a projection row is deleted
        self.audit = 0
        self.jobs_unreadable = False
        self.erasures: list[dict] = []  # member_erasures
        self.erasures_unreadable = False
        self.audit_down = False

    def add_shared(self, table, src, owner=OWNER, **more):
        pk = 900 if table == "file_index" else f"copy-of-{src}"
        row = {_PK[table]: pk, "published_from": src, "scope": "shared", "user_id": owner}
        row.update(file_path=f"/docs/{src}.pdf", **more)
        self.rows[table].append(row)
        return row

    def shared(self, table, src) -> list[dict]:
        return [
            r
            for r in self.rows[table]
            if r.get("scope") == "shared" and str(r.get("published_from")) == str(src)
        ]

    def fetch_one(self, query, params=None):
        q = " ".join(query.split()).lower()
        if "library_spaces" in q:
            return None
        if q.startswith("insert into audit_log"):
            if self.audit_down:
                raise ConnectionError("postgres down")
            self.audit += 1
            return {"id": self.audit}
        if q.startswith("delete from "):
            table = q.split()[2]
            found = self.shared(table, params[0])
            if not found:
                return None
            if self.on_delete:
                self.on_delete()
            self.rows[table].remove(found[0])
            return dict(found[0])
        if q.startswith("select 1 from user_batch_jobs"):
            user_id, kind, job_id, document_id = params
            return next(
                (
                    {"x": 1}
                    for j in self.jobs
                    if j["user_id"] == user_id
                    and j["kind"] == kind
                    and j["id"] > job_id
                    and j["payload"]["document_id"] == document_id
                    and j["status"] != "dead"
                ),
                None,
            )
        if q.startswith("select user_id from file_index where (published_from"):
            src, scope, pk, *_ = params
            rows = self.rows["file_index"]
            found = [r for r in rows if r.get("published_from") == src and r["scope"] == scope] or [
                r for r in rows if r["id"] == pk
            ]
            return {"user_id": found[0]["user_id"]} if found else None
        if "from file_index where id = %s and user_id = %s" in q:
            return next(
                (
                    dict(r)
                    for r in self.rows["file_index"]
                    if r["id"] == int(params[0])
                    and r["user_id"] == params[1]
                    and r["scope"] == "personal"
                ),
                None,
            )
        if "published_from = %s and scope = 'shared'" in q:
            table = q.split(" from ")[1].split()[0]
            found = self.shared(table, params[0])
            if not found:
                return None
            row = found[0]
            return dict(row, row_id=row[_PK[table]], label=row.get("file_path"))
        raise AssertionError(f"unexpected query: {q}")

    def fetch_all(self, query, params=None):
        if "member_erasures" in query:
            if self.erasures_unreadable:
                raise ConnectionError("postgres down")
            return [e for e in self.erasures if e["kept_items"]]
        if "user_batch_jobs" in query:
            if self.jobs_unreadable:
                raise ConnectionError("postgres down")
            return [
                j
                for j in sorted(self.jobs, key=lambda j: -j["id"])
                if j["user_id"] == params[0] and j["status"] in ("pending", "running")
            ]
        return []

    def execute(self, query, params=None):
        return None

    def new_lock_connection(self):
        from unittest.mock import MagicMock

        return MagicMock()


@pytest.fixture
def env(monkeypatch):
    store, vs = _Store(), _Vectors()
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setitem(config._instances, "vector_store", vs)
    monkeypatch.setattr(
        "services.ingest_progress.update_ingest_job_progress", lambda **kw: progress.append(kw)
    )
    progress: list[dict] = []

    def enqueue(*, user_id, kind, payload, run_after=None):
        job = {"id": 1 + max((j["id"] for j in store.jobs), default=0)}
        job.update(user_id=user_id, kind=kind, payload=payload, status="pending")
        store.jobs.append(job)
        return job["id"]

    monkeypatch.setattr("services.batch_queue.enqueue", enqueue)
    ns = type("Env", (), {})()
    ns.store, ns.vs, ns.progress = store, vs, progress
    return ns


def _job(env, job_id, kind, document_id=7, status="pending"):
    env.store.jobs.append(
        {
            "id": job_id,
            "user_id": OWNER,
            "kind": kind,
            "payload": {"document_id": document_id},
            "status": status,
        }
    )


def _chunk(env, point_id, src, *, scope="shared", owner=OWNER):
    env.vs.upsert(
        "documents",
        point_id,
        [0.0],
        {"published_from": src, "scope": scope, "user_id": owner},
    )


def _shared_document(env, src=7, path="/docs/7.pdf"):
    env.store.rows["file_index"].append(
        {"id": src, "user_id": OWNER, "scope": "personal", "file_path": path}
    )
    env.store.add_shared("file_index", src)
    _chunk(env, f"shared-{src}", src)


# resource -> (table, collection, unproject, source id)
_TEXT = {
    "files": ("file_index", "documents", proj.unproject_file, 7),
    "notes": ("notes", "conversations", proj.unproject_note, "note-1"),
    "sessions": ("sessions", "conversations", proj.unproject_session, "session-1"),
    "audio_memos": ("audio_memos", "conversations", proj.unproject_audio_memo, "audio-1"),
}


def _seed(env, resource) -> str:
    table, collection, _, src = _TEXT[resource]
    env.store.add_shared(table, src)
    point_id = (
        "chunk-0" if resource == "files" else proj.projection_point_id(collection, src, "shared")
    )
    payload = {"published_from": src, "scope": "shared", "user_id": OWNER}
    env.vs.upsert(collection, point_id, [0.0], payload)
    return point_id


@pytest.mark.parametrize("fault", ["down", "stubborn"])
@pytest.mark.parametrize("resource", list(_TEXT))
def test_the_row_stays_until_the_text_is_gone(env, resource, fault):
    table, collection, unproject, src = _TEXT[resource]
    point_id = _seed(env, resource)
    setattr(env.vs, fault, True)

    with pytest.raises(proj.UnshareIncomplete) as exc:
        unproject(src)
    assert str(exc.value) == SENTENCE
    assert env.store.shared(table, src), "still shown as shared"

    setattr(env.vs, fault, False)
    assert unproject(src) == 1
    assert env.store.shared(table, src) == []
    assert point_id not in env.vs.ids(collection)


@pytest.mark.parametrize(
    "table,unproject", [("entities", proj.unproject_entity), ("signals", proj.unproject_signal)]
)
def test_entries_and_signals_lose_their_row_even_when_search_is_down(env, table, unproject):
    # Readers check the row before they answer, so the row is what hides an entry.
    env.store.add_shared(table, "x-1")
    env.vs.down = True
    assert unproject("x-1") == 1
    assert env.store.shared(table, "x-1") == []


def test_leftover_chunks_without_a_row_are_cleared(env):
    _chunk(env, "left", 7)
    assert proj.unproject_file(7) == 0
    assert env.vs.ids("documents") == set()


def test_other_documents_and_private_chunks_are_untouched(env):
    _seed(env, "files")
    _chunk(env, "other-shared", 8)
    _chunk(env, "private", 7, scope="personal")
    proj.unproject_file(7)
    assert env.vs.ids("documents") == {"other-shared", "private"}


@pytest.mark.parametrize("row", ["shared", "source", "none"])
def test_only_the_owners_chunks_go(env, row):
    # An import gives documents new ids but keeps published_from, so two members' copies
    # can name the same source id.
    if row == "shared":
        env.store.add_shared("file_index", 7)
    if row == "source":
        env.store.rows["file_index"].append({"id": 7, "user_id": OWNER, "scope": "personal"})
    _chunk(env, "mine", 7)
    _chunk(env, "theirs", 7, owner="dora-uid")
    proj.unproject_file(7)
    # Without a row nobody can be named as the owner, so the filter stays as it was.
    assert env.vs.ids("documents") == (set() if row == "none" else {"theirs"})


def test_the_shared_rows_owner_wins_over_the_source_rows(env):
    env.store.rows["file_index"].append({"id": 7, "user_id": "dora-uid", "scope": "personal"})
    env.store.add_shared("file_index", 7)
    _chunk(env, "mine", 7)
    _chunk(env, "theirs", 7, owner="dora-uid")
    proj.unproject_file(7)
    assert env.vs.ids("documents") == {"theirs"}


def test_an_id_written_in_capitals_takes_the_same_text_back(env):
    src = "3f2b8c1a-9d4e-4b6a-a1c2-7e5f0d9b8a6c"
    env.store.add_shared("sessions", src)
    payload = {"published_from": src, "scope": "shared"}
    point_id = proj.projection_point_id("conversations", src, "shared")
    env.vs.upsert("conversations", point_id, [0.0], payload)
    env.vs.upsert("conversations", "by-payload-only", [0.0], payload)
    assert proj.unproject_session(src.upper()) == 1
    assert env.vs.ids("conversations") == set()


def test_a_point_written_while_the_row_is_being_deleted_is_removed(env):
    point_id = _seed(env, "notes")
    env.store.on_delete = lambda: env.vs.upsert(
        "conversations", point_id, [0.0], {"published_from": "note-1", "scope": "shared"}
    )
    assert proj.unproject_note("note-1") == 1
    assert env.vs.ids("conversations") == set()


# -- a deleted member's kept item, its points not yet re-pointed -------------


def _kept_pending(env, resource):
    """The row already names its own id; one point still names the old source."""
    table, collection, unproject, src = _TEXT[resource]
    old = 3 if resource == "files" else f"old-{src}"
    env.store.add_shared(table, src)
    env.store.erasures.append({"kept_items": [[collection, old, src]]})
    env.vs.upsert(
        collection, "old-point", [0.0], {"published_from": old, "scope": "shared", "user_id": OWNER}
    )
    return table, collection, unproject, src


@pytest.mark.parametrize("resource", list(_TEXT))
def test_a_kept_items_points_under_the_old_id_go_too(env, resource):
    table, collection, unproject, src = _kept_pending(env, resource)
    env.vs.stubborn = True
    with pytest.raises(proj.UnshareIncomplete):
        unproject(src)  # counted under the old id as well
    assert env.store.shared(table, src)

    env.vs.stubborn = False
    assert unproject(src) == 1
    assert env.vs.ids(collection) == set()


def test_pending_ids_of_another_item_or_collection_are_left_alone(env):
    env.store.erasures.append({"kept_items": [["documents", 3, 8], ["conversations", 4, 7]]})
    _chunk(env, "three", 3)
    _chunk(env, "four", 4)
    proj.unproject_file(7)
    assert env.vs.ids("documents") == {"three", "four"}


@pytest.mark.parametrize("resource", list(_TEXT))
def test_the_row_stays_when_pending_ids_cannot_be_read(env, resource):
    table, collection, unproject, src = _TEXT[resource]
    point_id = _seed(env, resource)
    env.store.erasures_unreadable = True
    with pytest.raises(proj.UnshareIncomplete):
        unproject(src)
    assert env.store.shared(table, src)
    assert point_id in env.vs.ids(collection)


# -- the background jobs ----------------------------------------------------


def _unshare(job_id):
    handle_unshare(user_id=OWNER, payload=ShareDocumentPayload(document_id=7), job_id=job_id)


def test_a_failed_unshare_job_finishes_on_its_next_run(env):
    _shared_document(env)
    env.vs.down = True
    with pytest.raises(proj.UnshareIncomplete):
        _unshare(1)
    assert env.store.shared("file_index", 7)
    env.vs.down = False
    _unshare(1)
    assert env.store.shared("file_index", 7) == []
    assert env.vs.ids("documents") == set()


@pytest.fixture
def shares(monkeypatch):
    calls: list = []
    monkeypatch.setattr(
        "services.projection.project_file_with_status",
        lambda src, **kw: calls.append(src) or ({}, 1, 0),
    )
    return calls


def _share(job_id):
    handle_share(user_id=OWNER, payload=ShareDocumentPayload(document_id=7), job_id=job_id)


@pytest.mark.parametrize("status", ["pending", "running", "done"])
def test_a_share_job_stands_down_after_a_newer_unshare(env, shares, status):
    _shared_document(env)
    _job(env, 2, "unshare_document", status=status)
    _share(1)
    assert shares == []
    assert env.progress[-1]["stage"] == "done"
    assert env.progress[-1]["status_message"] == "No longer shared"


def test_a_share_job_newer_than_the_unshare_shares(env, shares):
    _shared_document(env)
    _job(env, 1, "unshare_document", status="done")
    _share(2)
    assert len(shares) == 1


def test_an_unshare_job_runs_even_after_a_newer_share(env):
    _shared_document(env)
    _job(env, 2, "share_document")
    _unshare(1)
    assert env.store.shared("file_index", 7) == []


@pytest.fixture
def no_lock(monkeypatch):
    """Records who asks for the document lock; ``state["busy"]`` refuses it."""
    from services.family_folder import GateBusy

    state = {"calls": [], "busy": False, "held": False}

    @contextmanager
    def lock(document_id, *, required=False):
        state["calls"].append((document_id, required))
        if state["busy"]:
            raise GateBusy("busy")
        state["held"] = True
        try:
            yield
        finally:
            state["held"] = False

    monkeypatch.setattr("services.share_lock.share_document_lock", lock)
    monkeypatch.setattr("services.admin_unshare.share_document_lock", lock, raising=False)
    return state


def test_the_unshare_job_needs_the_lock(env, no_lock):
    _shared_document(env)
    _unshare(1)
    assert no_lock["calls"] == [(7, True)]


# -- DELETE /api/v1/files/{id}/publish --------------------------------------


@pytest.fixture
def client(env):
    from authz import require_user
    from main import _family_folder_refused
    from routes.scope import router
    from services.family_folder import FamilyFolderError

    app = FastAPI()
    app.include_router(router)
    app.add_exception_handler(FamilyFolderError, _family_folder_refused)
    app.dependency_overrides[require_user] = lambda: UserContext(
        user_id=OWNER, is_authenticated=True
    )
    return TestClient(app)


def _delete(client):
    return client.delete("/api/v1/files/7/publish")


def test_route_unshares_under_the_required_lock(env, client, no_lock):
    _shared_document(env)
    held_at_delete = []
    env.store.on_delete = lambda: held_at_delete.append(no_lock["held"])
    assert _delete(client).status_code == 204
    assert no_lock["calls"] == [(7, True)]
    assert held_at_delete == [True]


def test_route_changes_nothing_without_the_lock(env, client, no_lock):
    _shared_document(env)
    no_lock["busy"] = True
    resp = _delete(client)
    assert resp.status_code == 503
    assert resp.json()["detail"]["error"] == "family_folder_busy"
    assert env.store.shared("file_index", 7)
    assert env.vs.ids("documents") == {"shared-7"}


def test_route_says_it_is_still_shared_when_search_is_down(env, client, no_lock):
    _shared_document(env)
    env.vs.down = True
    resp = _delete(client)
    assert resp.status_code == 502
    assert resp.json()["detail"] == {"error": "unprojection_failed", "message": SENTENCE}
    assert env.store.shared("file_index", 7)


def test_route_shows_no_internal_error_text(env, client, no_lock):
    _shared_document(env)

    def boom():
        raise RuntimeError("password=hunter2 at 10.0.0.1")

    env.store.on_delete = boom
    resp = _delete(client)
    assert resp.status_code == 502
    assert resp.json()["detail"]["message"] == "Couldn't stop sharing this. Please try again."


def test_route_outdates_a_share_job_in_flight(env, client, no_lock):
    _shared_document(env)
    _job(env, 1, "share_document")
    assert _delete(client).status_code == 204
    assert [j["kind"] for j in env.store.jobs] == ["share_document", "unshare_document"]
    assert env.store.shared("file_index", 7) == [], "the inline un-share runs as well"


def test_route_queues_nothing_without_a_share_job(env, client, no_lock):
    _shared_document(env)
    assert _delete(client).status_code == 204
    assert env.store.jobs == []


def test_route_queues_nothing_without_the_lock(env, client, no_lock):
    _shared_document(env)
    _job(env, 1, "share_document")
    no_lock["busy"] = True
    assert _delete(client).status_code == 503
    assert [j["kind"] for j in env.store.jobs] == ["share_document"]


def test_route_queues_under_the_lock(env, client, no_lock, monkeypatch):
    held = []
    monkeypatch.setattr(
        "services.documents.outdate_share_in_flight", lambda *a: held.append(no_lock["held"])
    )
    _shared_document(env)
    assert _delete(client).status_code == 204
    assert held == [True]


def test_route_fails_when_share_jobs_cannot_be_read(env, client, no_lock):
    _shared_document(env)
    env.store.jobs_unreadable = True
    with pytest.raises(ConnectionError):
        _delete(client)
    assert env.store.shared("file_index", 7)
    assert env.vs.ids("documents") == {"shared-7"}


# -- admin un-share ---------------------------------------------------------


@pytest.fixture
def kept(monkeypatch):
    """``state["kept"]`` says the item belongs to a deleted member."""
    state = {"kept": False, "inside": False, "forgot": []}

    @contextmanager
    def item_lock(resource, pk):
        state["inside"] = True
        try:
            yield
        finally:
            state["inside"] = False

    monkeypatch.setattr("services.kept_items.is_kept", lambda r, pk: state["kept"])
    monkeypatch.setattr("services.kept_items.item_lock", item_lock)
    monkeypatch.setattr(
        "services.user_erasure.forget_kept_document",
        lambda *a: state["forgot"].append(a),
    )
    return state


def _admin(resource="files", pk="7"):
    return admin_svc.admin_unshare(actor=ADMIN, resource=resource, pk=pk)


def test_admin_takes_the_document_lock_for_files_only(env, kept, no_lock):
    _shared_document(env)
    env.store.add_shared("notes", "note-1")
    _admin("notes", "note-1")
    assert no_lock["calls"] == []
    _admin()
    assert no_lock["calls"] == [(7, True)]


def test_admin_locks_a_kept_document_inside_the_item_lock(env, kept, no_lock):
    _shared_document(env)
    kept["kept"] = True
    inside = []
    env.store.on_delete = lambda: inside.append((kept["inside"], no_lock["held"]))
    _admin()
    assert inside == [(True, True)]


def test_admin_outdates_the_owners_share_job(env, kept, no_lock):
    _shared_document(env)
    _job(env, 1, "share_document")
    _admin()
    assert [(j["kind"], j["user_id"]) for j in env.store.jobs][-1] == ("unshare_document", OWNER)


def test_admin_keeps_a_non_number_opaque(env, kept, no_lock):
    with pytest.raises(admin_svc.SharedItemNotFound):
        _admin(pk="abc")
    assert no_lock["calls"] == []


@pytest.mark.parametrize("is_kept", [False, True])
def test_admin_keeps_the_row_when_search_is_down_and_finishes_later(env, kept, no_lock, is_kept):
    _shared_document(env)
    if is_kept:
        kept["kept"] = True
        env.store.shared("file_index", 7)[0]["id"] = 7  # a kept row is its own source
    env.vs.down = True
    with pytest.raises(admin_svc.TeardownIncomplete):
        _admin()
    assert env.store.shared("file_index", 7)
    assert kept["forgot"] == []

    env.vs.down = False
    assert _admin()["unshared"] is True
    assert env.store.shared("file_index", 7) == []
    assert env.vs.ids("documents") == set()
    assert len(kept["forgot"]) == (1 if is_kept else 0)


def test_admin_queues_nothing_without_the_lock(env, kept, no_lock):
    from services.family_folder import GateBusy

    _shared_document(env)
    _job(env, 1, "share_document")
    no_lock["busy"] = True
    with pytest.raises(GateBusy):
        _admin()
    assert [j["kind"] for j in env.store.jobs] == ["share_document"]


def test_admin_queues_nothing_when_the_audit_fails(env, kept, no_lock):
    _shared_document(env)
    _job(env, 1, "share_document")
    env.store.audit_down = True
    with pytest.raises(admin_svc.AuditWriteFailed):
        _admin()
    assert [j["kind"] for j in env.store.jobs] == ["share_document"]
    assert env.store.shared("file_index", 7)


def test_admin_reports_an_incomplete_teardown_when_share_jobs_cannot_be_read(env, kept, no_lock):
    _shared_document(env)
    env.store.jobs_unreadable = True
    with pytest.raises(admin_svc.TeardownIncomplete):
        _admin()
    assert env.store.shared("file_index", 7)


def test_only_outdating_treats_unreadable_share_jobs_as_an_error(env):
    env.store.jobs_unreadable = True
    assert doc_svc._fetch_inflight_share_jobs(OWNER) == {}
    with pytest.raises(ConnectionError):
        doc_svc.outdate_share_in_flight(OWNER, 7)


def test_admin_leaves_another_members_chunks_and_reports_success(env, kept, no_lock):
    _shared_document(env)
    _chunk(env, "theirs", 7, owner="dora-uid")
    assert _admin()["unshared"] is True
    assert env.vs.ids("documents") == {"theirs"}


def test_outdate_share_in_flight_without_a_job_queues_nothing(env):
    _job(env, 1, "unshare_document")
    doc_svc.outdate_share_in_flight(OWNER, 7)
    assert len(env.store.jobs) == 1


def test_admin_deletes_nothing_when_the_pending_ids_cannot_be_read(env, kept, no_lock):
    _chunk(env, "left", 7)
    env.store.erasures_unreadable = True
    with pytest.raises(admin_svc.TeardownIncomplete) as exc:
        _admin()
    assert exc.value.args[-1] == "verification_failed"
    assert env.vs.ids("documents") == {"left"}
    assert env.store.audit == 0


@pytest.mark.parametrize("pending", [[], [["documents", 7, 7]]])
def test_admin_still_cleans_an_orphan(env, kept, no_lock, pending):
    env.store.erasures.append({"kept_items": pending})
    _chunk(env, "left", 7)
    assert _admin()["unshared"] is True
    assert env.vs.ids("documents") == set()


def test_admin_uses_a_shared_row_over_a_pending_move(env, kept, no_lock):
    _shared_document(env)
    env.store.erasures.append({"kept_items": [["documents", 7, 8]]})
    assert _admin()["resource_id"] == "7"
    assert env.store.shared("file_index", 7) == []


@pytest.mark.parametrize("resource", list(_TEXT))
def test_admin_deletes_nothing_when_asked_by_a_kept_items_old_id(env, kept, no_lock, resource):
    table, collection, _, src = _kept_pending(env, resource)
    old = str(env.store.erasures[0]["kept_items"][0][1])
    env.store.shared(table, src)[0][_PK[table]] = src  # a kept item is its own source
    before = env.vs.ids(collection)
    kept["kept"] = False  # the old id names no kept item
    with pytest.raises(admin_svc.SharedItemMoved):
        _admin(resource, old)
    assert env.store.shared(table, src)
    assert env.vs.ids(collection) == before
    assert kept["forgot"] == []
    assert env.store.audit == 0

    kept["kept"] = True
    assert _admin(resource, str(src))["unshared"] is True
    assert env.store.shared(table, src) == []
    assert env.vs.ids(collection) == set()
    assert len(kept["forgot"]) == (resource == "files")
