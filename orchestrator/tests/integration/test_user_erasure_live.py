# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Deleting a member removes all of their data and nobody else's (LUM-188).

Runs on a real Postgres: every per-user table in the live schema gets a row for each of
two throwaway members, found from the catalogue rather than from a list in this file, so
a table added later is covered without touching the test. Qdrant is the in-memory double
and the graph a small fake; both are asked with the filters the real stores get.

Skips when Postgres is unreachable (see ``test_account_state_cascade_live.py``).
"""
# ruff: noqa: F811 - pytest fixtures are imported by name and requested by name

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from auth import UserContext
from fastapi.testclient import TestClient
from services.labels import LabelBook
from tests._fakes import MockVectorStore
from tests.integration.test_account_state_cascade_live import PW
from tests.integration.test_account_state_cascade_live import _app
from tests.integration.test_account_state_cascade_live import _connect
from tests.integration.test_account_state_cascade_live import _h
from tests.integration.test_account_state_cascade_live import _login
from tests.integration.test_account_state_cascade_live import auth_env  # noqa: F401
from tests.integration.test_account_state_cascade_live import cast  # noqa: F401
from tests.integration.test_account_state_cascade_live import live_postgres  # noqa: F401

import config
from services import cleaned_question
from services import embedding_readiness
from services import user_erasure
from services import user_export
from services import users as users_service

COLLECTIONS = embedding_readiness._EMBED_COLLECTIONS


class FakeGraph:
    """Nodes and edges as dicts; understands the two statements the erasure sends."""

    def __init__(self) -> None:
        self.nodes: list[dict] = []
        self.edges: list[dict] = []
        self.down = False

    def ping(self) -> bool:
        return True

    def query(self, cypher: str, params: dict | None = None) -> list[dict]:
        if self.down:
            raise ConnectionError("graph is down")
        uid = (params or {}).get("uid")
        if "DETACH DELETE n" in cypher:
            before = len(self.nodes)
            self.nodes = [n for n in self.nodes if n["user_id"] != uid]
            return [{"deleted": before - len(self.nodes)}]
        if "DELETE r" in cypher:
            self.edges = [e for e in self.edges if e["user_id"] != uid]
        return []


@pytest.fixture
def stores(monkeypatch, tmp_path, cast):
    """Vectors, a graph and every file root, all of them throwaway."""
    from services import email_attachment_staging
    from services import media_storage
    from services import routines

    vs, gs = MockVectorStore(), FakeGraph()
    monkeypatch.setattr(config, "get_vector_store", lambda: vs)
    monkeypatch.setattr(
        config, "get_graph_store", lambda bank=None: gs if bank == "personal" else None
    )
    monkeypatch.setattr(config, "get_graph_mode", lambda: "inprocess")
    monkeypatch.setattr(config, "get_workspace_path", lambda: tmp_path)
    monkeypatch.setattr(config, "resolve_uploads_path", lambda: tmp_path / "uploads")
    monkeypatch.setattr(media_storage, "_CAPTURE_MEDIA_ROOT", tmp_path / "captures")
    monkeypatch.setattr(routines, "_OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(user_export, "_USER_EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(email_attachment_staging, "_staging_root", lambda: tmp_path / "staging")
    monkeypatch.delenv("INBOX_OWNER_USER_ID", raising=False)
    monkeypatch.delenv("INGEST_PATHS_OWNER_USER_ID", raising=False)

    class Stores:
        vectors = vs
        graph = gs
        root = tmp_path

    ms = _connect()
    # An erasure another test left open must not be due while this one counts sweeps.
    ms.execute("UPDATE member_erasures SET next_attempt_at = NOW() + INTERVAL '1 hour'")
    yield Stores
    for uid in cast.ids:
        for table in ("projects", "notes", "file_index", "entities"):
            ms.execute(f"DELETE FROM {table} WHERE user_id = %s", (uid,))
        user_erasure._delete_rows(ms, uid)
        ms.execute("DELETE FROM member_erasures WHERE erased_user_id = %s", (uid,))


# ── Seeding: one row per member in every per-user table of the live schema ───


def _user_tables(ms) -> list[str]:
    rows = ms.fetch_all(
        "SELECT c.table_name AS t FROM information_schema.columns c "
        "JOIN information_schema.tables t USING (table_schema, table_name) "
        "WHERE c.table_schema = 'public' AND c.column_name = 'user_id' "
        "AND t.table_type = 'BASE TABLE' ORDER BY 1"
    )
    return [r["t"] for r in rows]


def _growing_uuid() -> str:
    """Later calls sort higher, which is what the ``a < b`` CHECKs of pair tables want."""
    return str(uuid.UUID(int=time.time_ns() << 64 | uuid.uuid4().int >> 64))


_VALUES = {
    "uuid": _growing_uuid,
    "text": lambda: uuid.uuid4().hex,
    "varchar": lambda: uuid.uuid4().hex[:20],
    "bpchar": lambda: uuid.uuid4().hex[:4],
    "int2": lambda: 1,
    "int4": lambda: uuid.uuid4().int % 2_000_000_000,
    "int8": lambda: uuid.uuid4().int % 2_000_000_000,
    "bool": lambda: False,
    "float4": lambda: 0.5,
    "float8": lambda: 0.5,
    "numeric": lambda: 1,
    "jsonb": lambda: "{}",
    "json": lambda: "{}",
    "bytea": lambda: b"x",
    "date": lambda: "2026-01-01",
    "time": lambda: "09:00",
    "timestamptz": lambda: "2026-01-01T00:00:00Z",
    "timestamp": lambda: "2026-01-01T00:00:00",
    "_text": lambda: [],
    "_uuid": lambda: "{}",
    "_int4": lambda: [],
}


# Columns whose CHECK is not a plain ``col IN (...)``.
def _hash() -> str:
    return uuid.uuid4().hex * 2


_SPECIAL: dict[str, dict] = {
    "auth_sessions": {
        "ip_hash": _hash,
        "ua_hash": _hash,
        "refresh_token_hash": _hash,
    },
    "email_sender_rule": {"action": lambda: "hide"},
    "entity_name_rules": {"action": lambda: "block"},
}


def _allowed_values(ms, table: str) -> dict[str, str]:
    """``column -> a value its CHECK allows``, for CHECKs of the form ``col IN (...)``."""
    rows = ms.fetch_all(
        "SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint "
        "WHERE contype = 'c' AND conrelid = %s::regclass",
        (table,),
    )
    found = {}
    for r in rows:
        m = re.search(r"\(\(?(\w+) = ANY \(\(?ARRAY\['([^']*)'", r["d"])
        if m:
            found[m[1]] = m[2]
    return found


def _seed_row(ms, table: str, uid: str) -> None:
    """Insert one row owned by ``uid``: only the required columns, with any valid value."""
    cols = ms.fetch_all(
        "SELECT column_name AS c, udt_name AS t FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s "
        "AND is_generated = 'NEVER' AND is_identity = 'NO' "
        "AND ((is_nullable = 'NO' AND column_default IS NULL) OR column_name = 'user_id')",
        (table,),
    )
    allowed = _allowed_values(ms, table)
    values = {r["c"]: allowed.get(r["c"]) or _VALUES[r["t"]]() for r in cols}
    values.update({c: make() for c, make in _SPECIAL.get(table, {}).items()})
    values["user_id"] = uid
    names = ", ".join(f'"{c}"' for c in values)
    marks = ", ".join(["%s"] * len(values))
    ms.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(values.values()))


def _seed_everything(ms, stores, uid: str) -> None:
    with ms.transaction():
        # No foreign keys while seeding: the parents need not exist for this test.
        ms.execute("SET LOCAL session_replication_role = replica")
        for table in _user_tables(ms):
            _seed_row(ms, table, uid)
    for coll in COLLECTIONS:
        for scope in ("personal", "shared"):
            stores.vectors.upsert(coll, str(uuid.uuid4()), [0.0], {"user_id": uid, "scope": scope})
    stores.graph.nodes += [{"user_id": uid}, {"user_id": uid}]
    stores.graph.edges.append({"user_id": uid})
    for rel in (
        f"uploads/{uid}/a.pdf",
        f"captures/{uid}/c1/photo.jpg",
        f"outbox/{uid}/digest.md",
        f"exports/{uid}/old.zip",
        f"integrity-removed/2026-01-01/uploads/{uid}/b.pdf",
        f"staging/{uid}-staged/blob",
    ):
        path = stores.root / rel
        path.parent.mkdir(parents=True)
        path.write_text(uid)
    ms.execute(
        "UPDATE email_attachment_staged SET storage_key = %s WHERE user_id = %s",
        (f"{uid}-staged/blob", uid),
    )


def _rows(ms, uid: str) -> dict[str, int]:
    return {
        t: ms.fetch_one(f"SELECT COUNT(*) AS n FROM {t} WHERE user_id = %s", (uid,))["n"]
        for t in _user_tables(ms)
    }


def _files(stores, uid: str) -> list[str]:
    return sorted(str(p.relative_to(stores.root)) for p in stores.root.rglob("*") if uid in str(p))


def _points(stores, uid: str) -> int:
    mine = {"must": [{"key": "user_id", "match": {"value": uid}}]}
    return sum(stores.vectors.count_where(c, mine) for c in COLLECTIONS)


# ── The proof ────────────────────────────────────────────────────────────────


def test_erasing_one_member_leaves_nothing_of_theirs_and_all_of_the_other(
    cast,
    live_postgres,
    stores,
):
    ms = live_postgres
    admin, _ = cast.user("admin", "admin")
    gone, gone_email = cast.user("gone")
    stays, _ = cast.user("stays")
    _seed_everything(ms, stores, gone)
    _seed_everything(ms, stores, stays)
    ms.execute(
        "INSERT INTO system_mail_outbox (id, to_addr, subject, body) "
        "VALUES (%s::uuid, %s, 's', 'b')",
        (str(uuid.uuid4()), gone_email.upper()),
    )
    before = _rows(ms, stays)
    files_before = _files(stores, stays)
    assert all(n >= 1 for n in _rows(ms, gone).values())  # negative control

    receipt = user_erasure.erase_member(gone, by_admin_user_id=admin)

    assert {t: n for t, n in _rows(ms, gone).items() if n} == {}
    assert ms.fetch_one("SELECT 1 AS x FROM users WHERE id = %s", (gone,)) is None
    assert (
        ms.fetch_one(
            "SELECT 1 AS x FROM system_mail_outbox WHERE lower(to_addr) = %s", (gone_email,)
        )
        is None
    )
    assert _points(stores, gone) == 0
    assert [n for n in stores.graph.nodes + stores.graph.edges if n["user_id"] == gone] == []
    assert _files(stores, gone) == []

    assert _rows(ms, stays) == before
    assert _points(stores, stays) == 2 * len(COLLECTIONS)
    assert len(stores.graph.nodes) == 2 and len(stores.graph.edges) == 1
    assert _files(stores, stays) == files_before

    assert receipt is not None and receipt.status == "complete"
    removed = {s.name: s.removed_count for s in receipt.sections}
    assert {f"postgres/{t}" for t in _user_tables(ms)} <= set(removed)
    assert all(removed[f"qdrant/{c}"] == 2 for c in COLLECTIONS)
    assert removed["falkordb/nodes"] == 2
    assert removed["files/uploads"] == removed["files/email_staging"] == 1

    audit = ms.fetch_one(
        "SELECT input_summary, result_summary FROM audit_log "
        "WHERE user_id = %s AND action_name = '__user_erasure__.completed'",
        (admin,),
    )
    assert json.loads(audit["input_summary"])["erased_user_id"] == gone
    assert gone_email not in audit["input_summary"] + audit["result_summary"]


def test_open_previews_and_labels_go_with_the_member(cast, stores, monkeypatch):
    """LUM-1126: they live in memory only and hold names in clear, so no table shows them."""
    drafts, temporary = {}, {}
    monkeypatch.setattr(cleaned_question, "_drafts", drafts)
    monkeypatch.setattr(cleaned_question, "_temporary", temporary)
    gone, _ = cast.user("gone")
    stays, _ = cast.user("stays")
    for uid in (gone, stays):
        drafts[uid] = cleaned_question._Draft(
            id=uid,
            user_id=uid,
            model="cloud",
            expires=float("inf"),
            question_raw="Is Mia home?",
            parts=(),
            found=(),
            base=LabelBook(),
            groups=(),
            left_out=(),
            holds_health=False,
        )
        temporary[(uid, "t1")] = cleaned_question._Temporary(expires=float("inf"))

    assert user_erasure.erase_member(gone) is not None

    assert list(drafts) == [stays] and list(temporary) == [(stays, "t1")]


def test_every_user_table_is_on_the_erasure_list(live_postgres):
    assert set(_user_tables(live_postgres)) == set(user_erasure.erased_tables())


def test_erasing_a_member_removes_their_files_from_before_sign_in(cast, live_postgres, stores):
    """They stay in the ``default`` folders, which no account is called (LUM-31)."""
    ms = live_postgres
    admin, _ = cast.user("admin", "admin")
    gone, _ = cast.user("gone")
    stays, _ = cast.user("stays")
    files = {}
    for name in (
        "uploads/default/theirs.pdf",
        "uploads/default/attached.pdf",
        "uploads/default/unread.pdf",
        "uploads/default/other.pdf",
        "uploads/default/both.pdf",
        "captures/default/c1/a1/blob.jpg",
        "captures/default/c2/a2/blob.jpg",
    ):
        files[name] = stores.root / name
        files[name].parent.mkdir(parents=True, exist_ok=True)
        files[name].write_text("x")

    def document(uid: str, name: str) -> None:
        ms.execute(
            "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id) "
            "VALUES (%s, 'h', 'pdf', 1, %s)",
            (str(files[name]), uid),
        )

    def capture(uid: str, key: str) -> None:
        cid = str(uuid.uuid4())
        ms.execute(
            "INSERT INTO captures (id, user_id, status, capture_type, text) "
            "VALUES (%s, %s, 'pending', 'photo', 't')",
            (cid, uid),
        )
        ms.execute(
            "INSERT INTO capture_attachments (capture_id, user_id, attachment_type, "
            "storage_key, mime_type, size_bytes) VALUES (%s, %s, 'image', %s, 'image/jpeg', 1)",
            (cid, uid, key),
        )

    document(gone, "uploads/default/theirs.pdf")
    ms.execute(
        "INSERT INTO chat_attachments (id, user_id, stored_path, original_filename, "
        "stored_suffix, mime_type, kind, size_bytes) "
        "VALUES (%s, %s, %s, 'a.pdf', '.pdf', 'application/pdf', 'document', 1)",
        (str(uuid.uuid4()), gone, str(files["uploads/default/attached.pdf"])),
    )
    ms.execute(
        "INSERT INTO unread_files (user_id, file_path, reason) VALUES (%s, %s, 'no_text')",
        (gone, str(files["uploads/default/unread.pdf"])),
    )
    document(stays, "uploads/default/other.pdf")
    document(gone, "uploads/default/both.pdf")
    document(stays, "uploads/default/both.pdf")
    capture(gone, "default/c1/a1/blob.jpg")
    capture(stays, "default/c2/a2/blob.jpg")

    receipt = user_erasure.erase_member(gone, by_admin_user_id=admin)

    assert receipt.status == "complete", receipt.warnings
    assert sorted(name for name, path in files.items() if path.exists()) == [
        "captures/default/c2/a2/blob.jpg",
        "uploads/default/both.pdf",
        "uploads/default/other.pdf",
    ]
    removed = {s.name: s.removed_count for s in receipt.sections}
    assert removed["files/before_sign_in"] == 4
    assert _record(ms, gone)["staged_files"] == []


# ── What the member shared with the household ────────────────────────────────


@pytest.fixture
def shared_things(monkeypatch, cast, live_postgres, stores):
    """``gone`` shares a note, a document with one entry, and a project; the rest is private."""
    from services import projection

    monkeypatch.setattr(projection, "_embed_for_projection", lambda text: [0.0])
    ms = live_postgres
    gone, _ = cast.user("gone")
    actor = UserContext(user_id=gone, is_authenticated=True)

    def one(sql: str, *params) -> dict:
        return ms.fetch_one(sql + " RETURNING *", params)

    note = one("INSERT INTO notes (text, user_id) VALUES ('Bins go out on Monday', %s)", gone)
    projection.project_note(note, target_scope="shared", actor=actor)
    one("INSERT INTO notes (text, user_id) VALUES ('private', %s)", gone)

    path = stores.root / "uploads" / gone / "lease.pdf"
    path.parent.mkdir(parents=True)
    path.write_text("lease")
    path.with_name("private.pdf").write_text("private")
    doc = one(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id) "
        "VALUES (%s, 'h', 'pdf', 1, %s)",
        str(path),
        gone,
    )
    shared_doc = projection._project_file_row(doc, target_scope="shared", actor=actor)
    for scope, extra in (("personal", {}), ("shared", {"published_from": doc["id"]})):
        stores.vectors.upsert(
            "documents",
            str(uuid.uuid4()),
            [0.0],
            {"user_id": gone, "scope": scope, "file_path": str(path), "text": "lease", **extra},
        )

    entries = {}
    for name in ("Landlord", "Secret"):
        entries[name] = one(
            "INSERT INTO entities (name, entity_type, user_id) VALUES (%s, 'PERSON', %s)",
            name,
            gone,
        )
        ms.execute(
            "INSERT INTO entity_relations (source_id, relation_type, evidence_type, evidence_id, "
            "user_id) VALUES (%s, 'MENTIONED_IN', 'DOCUMENT', %s, %s)",
            (entries[name]["entity_id"], str(path), gone),
        )
    projection.project_entity(
        entries["Landlord"], target_scope="shared", actor=actor, share_origin="document"
    )

    project = str(uuid.uuid4())
    ms.execute(
        "INSERT INTO projects (project_id, user_id, name, scope) "
        "VALUES (%s, %s, 'House', 'shared')",
        (project, gone),
    )

    class Things:
        owner = gone
        file = path
        document_id = shared_doc["id"]
        landlord = str(entries["Landlord"]["entity_id"])
        project_id = project

    return Things


def test_shared_items_stay_for_the_household_without_a_name(
    cast, live_postgres, stores, shared_things
):
    from services import documents
    from services import projects

    ms = live_postgres
    owner = shared_things.owner
    admin, _ = cast.user("admin", "admin")
    other, _ = cast.user("other")
    ms.execute(
        "INSERT INTO entity_hidden (user_id, entity_key) VALUES (%s, %s)",
        (admin, shared_things.landlord),
    )
    receipt = user_erasure.erase_member(owner, by_admin_user_id=admin)

    assert receipt.status == "complete"
    assert receipt.kept_shared == {"notes": 1, "file_index": 1, "entities": 1, "projects": 1}
    left = {t: n for t, n in _rows(ms, owner).items() if n}
    assert left == {**receipt.kept_shared, "entity_relations": 1}
    for table in ("notes", "file_index", "entities"):
        rows = ms.fetch_all(f"SELECT scope FROM {table} WHERE user_id = %s", (owner,))
        assert [r["scope"] for r in rows] == ["shared"]

    # The vectors that stay are the shared ones, and the document's names its live row.
    points = [p["payload"] for c in COLLECTIONS for p in stores.vectors._collections.get(c, [])]
    assert {p["scope"] for p in points} == {"shared"} and len(points) == 3
    assert shared_things.document_id in {p["published_from"] for p in points}

    assert shared_things.file.exists()
    assert not shared_things.file.with_name("private.pdf").exists()

    reader = UserContext(user_id=other, is_authenticated=True)
    doc = documents.get_document(reader, shared_things.document_id)
    assert doc.shared_by is None and doc.is_owner is False and doc.source_available
    assert [e.name for e in doc.entities] == ["Landlord"]
    assert projects.get_visible(reader, shared_things.project_id).name == "House"
    assert ms.fetch_one(
        "SELECT 1 AS x FROM entity_hidden h JOIN entities e ON e.entity_id = h.entity_key "
        "WHERE h.user_id = %s AND e.name = 'Landlord'",
        (admin,),
    ), "the admin had hidden this entry; it must stay hidden"

    # Later passes leave them alone.
    _due(ms, owner, age_minutes=61)
    assert user_erasure.sweep_erasures() == 1
    assert {t: n for t, n in _rows(ms, owner).items() if n} == left
    assert _points(stores, owner) == 3


def test_a_kept_project_keeps_the_files_the_household_can_still_open(
    cast, live_postgres, stores, shared_things
):
    """Another member's shared document stays in the project; a private one goes."""
    from services import projection
    from services import projects

    ms = live_postgres
    owner = shared_things.owner
    admin, _ = cast.user("admin", "admin")
    other, _ = cast.user("other")

    def document(uid: str, name: str) -> dict:
        return ms.fetch_one(
            "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id) "
            "VALUES (%s, 'h', 'pdf', 1, %s) RETURNING *",
            (f"/docs/{uid}/{name}", uid),
        )

    theirs = document(other, "kids-rules.pdf")
    projection._project_file_row(
        theirs,
        target_scope="shared",
        actor=UserContext(user_id=other, is_authenticated=True),
    )
    actor = UserContext(user_id=owner, is_authenticated=True)
    for doc_id in (
        theirs["id"],
        shared_things.document_id,
        document(owner, "diary.pdf")["id"],
    ):
        projects.add_file(actor, shared_things.project_id, doc_id)

    assert user_erasure.erase_member(owner, by_admin_user_id=admin).status == "complete"

    reader = UserContext(user_id=other, is_authenticated=True)
    files = projects.list_files(reader, shared_things.project_id)
    assert sorted(f.filename for f in files if f.available) == ["kids-rules.pdf", "lease.pdf"]
    assert len(files) == 2, "a link to an erased document stayed"


def test_vectors_of_shared_items_survive_qdrant_being_down(
    cast, live_postgres, stores, shared_things, monkeypatch
):
    ms = live_postgres
    owner = shared_things.owner
    admin, _ = cast.user("admin", "admin")

    def down(*_a, **_k):
        raise ConnectionError

    with monkeypatch.context() as broken:
        broken.setattr(stores.vectors, "set_payload", down)
        receipt = user_erasure.erase_member(owner, by_admin_user_id=admin)
    assert receipt.status == "partial"
    assert len(_record(ms, owner)["kept_items"]) == 3

    _due(ms, owner, age_minutes=61)
    assert user_erasure.sweep_erasures() == 1
    assert _points(stores, owner) == 3
    assert _record(ms, owner)["kept_items"] == []


def test_an_admin_can_delete_what_a_deleted_member_shared(
    cast, live_postgres, stores, shared_things
):
    from services import admin_unshare

    ms = live_postgres
    owner = shared_things.owner
    admin, _ = cast.user("admin", "admin")
    user_erasure.erase_member(owner, by_admin_user_id=admin)
    actor = UserContext(user_id=admin, is_authenticated=True, role="admin")

    def kept() -> dict[str, dict]:
        items = admin_unshare.admin_list_shared_items(limit=10_000)
        return {i["resource_type"]: i for i in items if i["source_owner_id"] == owner}

    items = kept()
    assert set(items) == {"notes", "files", "entities"}
    assert all(i["owner_deleted"] for i in items.values())

    for resource in ("notes", "files"):
        done = admin_unshare.admin_unshare(
            actor=actor, resource=resource, pk=items[resource]["resource_id"]
        )
        assert done["unshared"] is True
    # The entry came along with the document only, so it goes with the document.
    assert kept() == {}
    assert _points(stores, owner) == 0
    assert not shared_things.file.exists()
    assert {t: n for t, n in _rows(ms, owner).items() if n} == {"projects": 1}


# ── A store that is down, and work that was already running ──────────────────


def _due(ms, uid: str, *, age_minutes: int) -> None:
    ms.execute(
        "UPDATE member_erasures SET next_attempt_at = NOW() - INTERVAL '1 minute', "
        "created_at = NOW() - INTERVAL '1 minute' * %s WHERE erased_user_id = %s",
        (age_minutes, uid),
    )


def _record(ms, uid: str) -> dict:
    return ms.fetch_one("SELECT * FROM member_erasures WHERE erased_user_id = %s", (uid,))


def test_a_store_that_was_down_is_finished_by_the_sweep(cast, live_postgres, stores):
    ms = live_postgres
    admin, _ = cast.user("admin", "admin")
    gone, _ = cast.user("gone")
    stores.graph.nodes.append({"user_id": gone})
    stores.graph.down = True

    receipt = user_erasure.erase_member(gone, by_admin_user_id=admin)
    assert receipt.status == "partial"
    assert receipt.warnings == ["falkordb:ConnectionError"]
    assert ms.fetch_one("SELECT 1 AS x FROM users WHERE id = %s", (gone,)) is None

    _due(ms, gone, age_minutes=120)
    user_erasure.sweep_erasures()
    assert _record(ms, gone)["completed_at"] is None  # still down

    stores.graph.down = False
    _due(ms, gone, age_minutes=120)
    user_erasure.sweep_erasures()
    assert stores.graph.nodes == []
    row = _record(ms, gone)
    assert row["completed_at"] is not None and row["graph_erased_at"] is not None
    assert row["receipt"]["status"] == "complete"
    assert ms.fetch_one(
        "SELECT 1 AS x FROM audit_log WHERE user_id = %s "
        "AND action_name = '__user_erasure__.completed'",
        (admin,),
    )


def test_late_writes_are_removed_before_the_erasure_closes(cast, live_postgres, stores):
    ms = live_postgres
    admin, _ = cast.user("admin", "admin")
    gone, _ = cast.user("gone")
    assert user_erasure.erase_member(gone, by_admin_user_id=admin).status == "complete"

    # A job that was running at the deletion writes afterwards.
    ms.execute("INSERT INTO notes (text, user_id) VALUES ('late', %s)", (gone,))
    stores.vectors.upsert("documents", str(uuid.uuid4()), [0.0], {"user_id": gone})

    _due(ms, gone, age_minutes=10)
    user_erasure.sweep_erasures()
    assert _record(ms, gone)["completed_at"] is None, "it must keep looking for the first hour"
    assert _rows(ms, gone)["notes"] == 0 and _points(stores, gone) == 0

    _due(ms, gone, age_minutes=61)
    assert user_erasure.sweep_erasures() == 1
    assert _record(ms, gone)["completed_at"] is not None


def test_a_graph_turned_on_later_is_still_erased(cast, live_postgres, stores, monkeypatch):
    ms = live_postgres
    admin, _ = cast.user("admin", "admin")
    gone, _ = cast.user("gone")
    stores.graph.nodes.append({"user_id": gone})
    running = config.get_graph_store
    with monkeypatch.context() as off:
        off.setattr(config, "get_graph_store", lambda bank=None: None)
        off.setattr(config, "get_graph_mode", lambda: "disabled")
        assert user_erasure.erase_member(gone, by_admin_user_id=admin).status == "complete"
        _due(ms, gone, age_minutes=120)
        user_erasure.sweep_erasures()
        assert _record(ms, gone)["completed_at"] is not None
        _due(ms, gone, age_minutes=120)
        assert user_erasure.sweep_erasures() == 0
    assert config.get_graph_store is running and len(stores.graph.nodes) == 1

    user_erasure.sweep_erasures()
    assert stores.graph.nodes == []
    assert _record(ms, gone)["graph_erased_at"] is not None


def test_a_failure_in_the_database_changes_nothing(cast, live_postgres, stores, monkeypatch):
    ms = live_postgres
    admin, _ = cast.user("admin", "admin")
    m, _ = cast.user("member")
    ms.execute("INSERT INTO notes (text, user_id) VALUES ('mine', %s)", (m,))
    upload = stores.root / "uploads" / m / "a.pdf"
    upload.parent.mkdir(parents=True)
    upload.write_text("x")
    with monkeypatch.context() as broken:
        broken.setattr(user_erasure, "_EXTRA_USER_TABLES", ("notes", "no_such_table"))
        with pytest.raises(Exception, match="no_such_table"):
            user_erasure.erase_member(m, by_admin_user_id=admin)
    assert ms.fetch_one("SELECT 1 AS x FROM users WHERE id = %s", (m,)) is not None
    assert _rows(ms, m)["notes"] == 1
    assert upload.exists()
    assert _record(ms, m) is None


@pytest.mark.parametrize("step", ["revocation", "second delete", "record"])
def test_a_database_failure_after_the_deletion_is_not_an_error(cast, stores, monkeypatch, step):
    """The account is gone, so the answer must not read as "nothing happened"."""
    cast.user("admin", "admin")
    m, email = cast.user("member")
    with _app() as client:
        token = _login(client, email)
        _connect().execute("INSERT INTO notes (text, user_id) VALUES ('mine', %s)", (m,))
        with monkeypatch.context() as broken:

            def down(*_a, **_k):
                raise ConnectionError("the database went away")

            if step == "revocation":
                broken.setattr(users_service, "finish_credential_revocation", down)
            elif step == "record":
                broken.setattr(user_erasure, "_record_pass", down)
            else:
                real, calls = user_erasure._delete_rows, []

                def second_time_down(ms, user_id):
                    calls.append(user_id)
                    return real(ms, user_id) if len(calls) == 1 else down()

                broken.setattr(user_erasure, "_delete_rows", second_time_down)
            r = _delete_me(client, token)
        assert r.status_code == 200, r.text
        receipt = r.json()["receipt"]
        assert receipt["status"] == "partial"
        assert "stopped:ConnectionError" in receipt["warnings"]

        ms = config.get_metadata_store()
        assert ms.fetch_one("SELECT 1 AS x FROM users WHERE id = %s", (m,)) is None
        # The sweep finishes what the failure left open.
        _due(ms, m, age_minutes=60)
        user_erasure.sweep_erasures()
        assert {t: n for t, n in _rows(ms, m).items() if n} == {}
        assert _record(ms, m)["completed_at"] is not None


def test_pending_speaker_requests_stop_naming_the_deleted_admin(cast, live_postgres, stores):
    ms = live_postgres
    stays, _ = cast.user("admin", "admin")
    gone, _ = cast.user("admin2", "admin")
    ids = {}
    for claimed_by in (None, gone):
        ids[claimed_by] = ms.fetch_one(
            "INSERT INTO speaker_requests (kind, state, action, utterance, token_id, candidates, "
            "claimed_by, expires_at) VALUES ('action', %s, '{}', 'open the blinds', "
            "gen_random_uuid(), %s, %s, NOW() + INTERVAL '1 hour') RETURNING id",
            ("claimed" if claimed_by else "open", [stays, gone], claimed_by),
        )["id"]
    try:
        user_erasure.erase_member(gone, by_admin_user_id=stays)
        waiting, claimed = (
            ms.fetch_one("SELECT * FROM speaker_requests WHERE id = %s", (ids[key],))
            for key in (None, gone)
        )
        assert waiting["state"] == "open" and waiting["candidates"] == [stays]
        assert claimed["state"] == "expired" and claimed["claimed_by"] is None
        assert claimed["utterance"] is None and claimed["candidates"] == [stays]
    finally:
        for request_id in ids.values():
            ms.execute("DELETE FROM speaker_requests WHERE id = %s", (request_id,))


def test_a_symlinked_member_folder_is_removed_without_touching_its_target(stores, cast):
    admin, _ = cast.user("admin", "admin")
    gone, _ = cast.user("gone")
    outside = stores.root / "someone-else"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (stores.root / "uploads").mkdir()
    (stores.root / "uploads" / gone).symlink_to(outside)
    user_erasure.erase_member(gone, by_admin_user_id=admin)
    assert not os.path.lexists(stores.root / "uploads" / gone)
    assert (outside / "keep.txt").exists()


# ── The routes ───────────────────────────────────────────────────────────────


def _delete_me(client: TestClient, token: str, password: str = PW):
    return client.post(
        "/api/v1/me/delete-account", json={"current_password": password}, headers=_h(token)
    )


def test_a_member_deletes_their_own_account(cast, stores):
    admin, _ = cast.user("admin", "admin")
    m, email = cast.user("member")
    with _app() as client:
        token = _login(client, email)
        assert _delete_me(client, token, "not-the-password").status_code == 403
        assert client.get("/api/v1/auth/me", headers=_h(token)).status_code == 200

        r = _delete_me(client, token)
        assert r.status_code == 200, r.text
        assert r.json()["receipt"]["self_requested"] is True
        assert "lumogis_refresh=" in r.headers["set-cookie"]
        assert client.get("/api/v1/auth/me", headers=_h(token)).status_code == 401
        assert (
            client.post("/api/v1/auth/login", json={"email": email, "password": PW}).status_code
            == 401
        )
    ms = _connect()
    # The token and session revocation is audited under the member, and must go too.
    assert {t: n for t, n in _rows(ms, m).items() if n} == {}
    assert ms.fetch_one(
        "SELECT 1 AS x FROM audit_log WHERE user_id = %s "
        "AND action_name = '__user_erasure__.completed'",
        (admin,),
    )


@pytest.fixture
def no_other_admins(live_postgres):
    """Admins that are already in the test database count as disabled for this test."""
    others = live_postgres.fetch_all(
        "UPDATE users SET disabled = TRUE WHERE role = 'admin' AND NOT disabled RETURNING id"
    )
    yield
    _connect().execute(
        "UPDATE users SET disabled = FALSE WHERE id = ANY(%s)", ([r["id"] for r in others],)
    )


def test_the_last_admin_cannot_delete_their_own_account(no_other_admins, cast, stores):
    _a, email = cast.user("admin", "admin")
    with _app() as client:
        token = _login(client, email)
        r = _delete_me(client, token)
        assert r.status_code == 400 and "last active admin" in r.json()["detail"]
        assert client.get("/api/v1/auth/me", headers=_h(token)).status_code == 200


@pytest.mark.parametrize("change", ["demote", "disable"])
def test_one_admin_stays_when_the_other_leaves_at_the_same_moment(
    no_other_admins, cast, live_postgres, stores, monkeypatch, change
):
    a, _ = cast.user("admin", "admin")
    b, _ = cast.user("admin2", "admin")
    revoke = users_service.revoke_credentials_in_transaction

    def slow(*args, **kwargs):
        time.sleep(0.3)  # both are past their check of the admins, if nothing makes them wait
        return revoke(*args, **kwargs)

    monkeypatch.setattr(users_service, "revoke_credentials_in_transaction", slow)
    ready = threading.Barrier(2)

    def run(job):
        ready.wait(timeout=10)
        try:
            job()
        except users_service.LastAdminError:
            return "refused"
        return "done"

    jobs = [
        lambda: user_erasure.erase_member(a),
        (lambda: users_service.update_role(b, "user", by_admin_user_id=a))
        if change == "demote"
        else (lambda: users_service.set_disabled(b, True, by_admin_user_id=a)),
    ]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(run, jobs))
    assert sorted(results) == ["done", "refused"]
    left = live_postgres.fetch_all("SELECT id FROM users WHERE role = 'admin' AND disabled = FALSE")
    assert len(left) == 1


@pytest.mark.parametrize("body", [{"role": "user"}, {"disabled": True}])
def test_the_admin_route_refuses_when_the_other_admin_just_left(
    no_other_admins, cast, live_postgres, stores, monkeypatch, body
):
    import routes.admin_users as admin_users

    _a, email = cast.user("admin", "admin")
    b, _ = cast.user("admin2", "admin")
    with _app() as client:
        token = _login(client, email)
        looked_up = admin_users.users_service.get_user_by_id

        def then_the_other_leaves(user_id):
            user = looked_up(user_id)
            if user_id == b:
                live_postgres.execute("UPDATE users SET disabled = TRUE WHERE id = %s", (_a,))
            return user

        # The route's own count still sees two admins; the locked one does not.
        monkeypatch.setattr(admin_users.users_service, "count_admins", lambda **_k: 2)
        monkeypatch.setattr(admin_users.users_service, "get_user_by_id", then_the_other_leaves)
        r = client.patch(f"/api/v1/admin/users/{b}", json=body, headers=_h(token))
        assert r.status_code == 400 and "last active admin" in r.json()["detail"], r.text


@pytest.mark.parametrize("variable", ["INBOX_OWNER_USER_ID", "INGEST_PATHS_OWNER_USER_ID"])
def test_the_owner_of_the_watched_folders_is_refused(cast, stores, monkeypatch, variable):
    _admin, admin_email = cast.user("admin", "admin")
    m, email = cast.user("member")
    monkeypatch.setenv(variable, m)
    with _app() as client:
        r = _delete_me(client, _login(client, email))
        assert r.status_code == 409 and variable in r.json()["detail"]
        r = client.delete(f"/api/v1/admin/users/{m}", headers=_h(_login(client, admin_email)))
        assert r.status_code == 409


def test_an_admin_gets_the_receipt(cast, stores):
    _admin, admin_email = cast.user("admin", "admin")
    m, _ = cast.user("member")
    with _app() as client:
        r = client.delete(f"/api/v1/admin/users/{m}", headers=_h(_login(client, admin_email)))
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert r.json()["receipt"]["erased_user_id"] == m
