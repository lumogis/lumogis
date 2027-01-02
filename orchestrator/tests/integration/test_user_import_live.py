# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Importing a member's export loses nothing (LUM-1180), on a real Postgres.

One row with every column filled goes into every exported table, built from the live
catalogue, so a new table or column is covered without a list in this file. The last test
checks the importer's lists against the same catalogue.
"""
# ruff: noqa: F811 - pytest fixtures are imported by name and requested by name

from __future__ import annotations

import io
import json
import logging
import uuid
import zipfile

import pytest
from auth import UserContext
from models.user_export import ImportRefused
from psycopg2.extras import Json
from tests.integration._pgguard import integration_dsn_or_skip
from tests.integration.test_account_state_cascade_live import auth_env  # noqa: F401
from tests.integration.test_account_state_cascade_live import cast  # noqa: F401
from tests.integration.test_account_state_cascade_live import live_postgres  # noqa: F401
from tests.integration.test_user_erasure_live import _VALUES
from tests.integration.test_user_erasure_live import _allowed_values
from tests.integration.test_user_erasure_live import stores  # noqa: F401

import config
from services import conversations
from services import media_storage
from services import user_erasure
from services import user_export
from tests import _family_household

PASSWORD = "correct-horse-battery-1"


class _Embedder:
    vector_size = 3

    def __init__(self) -> None:
        self.calls = 0
        self.down = False

    def embed(self, text: str) -> list[float]:
        self.calls += 1
        if self.down:
            raise ConnectionError("model is down")
        return [1.0, 0.0, 0.0]


class _Env:
    # At module level: a class made inside the fixture would keep each test's connection
    # pool until a late garbage collection, and Postgres runs out of connections.
    def __init__(self, cast, ms, vectors, embedder) -> None:
        self.cast = cast
        self.ms = ms
        self.vectors = vectors
        self.embedder = embedder
        self.members = 0

    def member(self, name: str = "member") -> str:
        return self.cast.user(name)[0]

    def export(self, uid: str):
        _data, filename = user_export.export_user(uid)
        return user_export._USER_EXPORT_DIR / uid / filename

    def delete_rows(self, uid: str) -> None:
        for table in ("projects", "notes", "file_index", "entities"):
            self.ms.execute(f"DELETE FROM {table} WHERE user_id = %s", (uid,))
        user_erasure._delete_rows(self.ms, uid)

    def email(self) -> str:
        self.members += 1
        return f"lum1180-{self.cast.suffix}-{self.members}@home.lan"

    def load(self, path):
        email = self.email()
        try:
            receipt = user_export.import_user(path, email, PASSWORD)
        finally:
            row = self.ms.fetch_one("SELECT id FROM users WHERE email = %s", (email,))
            if row:
                self.cast.ids.append(row["id"])
        return receipt

    def nobody_new(self) -> bool:
        like = f"lum1180-{self.cast.suffix}-%"
        return self.ms.fetch_one("SELECT 1 AS x FROM users WHERE email LIKE %s", (like,)) is None


@pytest.fixture
def env(cast, live_postgres, stores, monkeypatch):
    vs = stores.vectors

    def scroll(collection, user_id=None, with_vectors=False):
        return [
            {"id": i["id"], "payload": dict(i["payload"])}
            for i in vs._collections.get(collection, [])
            if i["payload"].get("user_id") == user_id
        ]

    monkeypatch.setattr(vs, "scroll_collection", scroll, raising=False)
    embedder = _Embedder()
    monkeypatch.setattr(config, "get_embedder", lambda: embedder)
    return _Env(cast, live_postgres, vs, embedder)


def _rewrite(path, table: str, change) -> None:
    """Change one ``postgres/<table>.json`` of an archive; ``change`` returns the new rows."""
    entry = f"postgres/{table}.json"
    out = io.BytesIO()
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(out, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == entry:
                rows = change(json.loads(data))
                data = json.dumps(rows)
            elif name == "manifest.json":
                manifest = json.loads(data)
                rows = change(json.loads(src.read(entry)))
                for section in manifest["sections"]:
                    if section["name"] == entry:
                        section["row_count"] = len(rows)
                data = json.dumps(manifest)
            dst.writestr(name, data)
    path.write_bytes(out.getvalue())


def _set_graph_nodes(path, entry: str, nodes: list[dict]) -> None:
    """Give an archive ``entry`` as its only graph file."""
    out = io.BytesIO()
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(out, "w") as dst:
        manifest = json.loads(src.read("manifest.json"))
        manifest["sections"] = [
            s for s in manifest["sections"] if not s["name"].startswith("falkordb/")
        ]
        dst.writestr("manifest.json", json.dumps(manifest))
        for name in src.namelist():
            if name != "manifest.json" and not name.startswith("falkordb/"):
                dst.writestr(name, src.read(name))
        dst.writestr(entry, json.dumps(nodes))
    path.write_bytes(out.getvalue())


# ── Seeding ──────────────────────────────────────────────────────────────────


def _columns(ms, table: str) -> list[dict]:
    return ms.fetch_all(
        "SELECT column_name AS c, udt_name AS t, column_default AS d, "
        "is_generated AS g, is_identity AS i FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position",
        (table,),
    )


def _serial(column: dict) -> bool:
    return column["i"] == "YES" or (column["d"] or "").startswith("nextval(")


def _insert(ms, table: str, uid: str, **given) -> dict:
    """One row of ``uid`` with every column filled, unless ``given`` says otherwise."""
    allowed = _allowed_values(ms, table)
    values: dict = {}
    for col in _columns(ms, table):
        name, kind = col["c"], col["t"]
        if col["g"] == "ALWAYS" or (_serial(col) and name not in given):
            continue
        if name in given:
            value = given[name]
        elif name == "user_id":
            value = uid
        elif name == "scope":
            value = "personal"
        elif name == "published_from":
            value = None
        elif name in allowed:
            value = allowed[name]
        elif kind == "jsonb":
            value = [{"k": uuid.uuid4().hex}]
        elif kind == "_text":
            value = [uuid.uuid4().hex]
        elif kind == "time":
            value = "08:30:00"
        else:
            value = _VALUES[kind]()
        values[name] = Json(value) if kind == "jsonb" and value is not None else value
    names = ", ".join(f'"{c}"' for c in values)
    marks = ", ".join(["%s"] * len(values))
    with ms.transaction():
        # No foreign keys or triggers: the row is written as given.
        ms.execute("SET LOCAL session_replication_role = replica")
        return ms.fetch_one(
            f"INSERT INTO {table} ({names}) VALUES ({marks}) RETURNING *", tuple(values.values())
        )


def _seed_every_table(ms, uid: str) -> dict[str, dict]:
    """``table -> the row``, foreign keys pointing at the member's own rows."""
    low, high = sorted(str(uuid.uuid4()) for _ in range(2))
    ids = {
        name: str(uuid.uuid4())
        for name in (
            "session",
            "project",
            "conversation",
            "message",
            "note",
            "signal",
            "source",
            "run",
            "capture",
            "attachment",
            "rule",
        )
    }
    source, signal, capture = ids["source"], ids["signal"], ids["capture"]
    given: dict[str, dict] = {
        "entities": {"entity_id": low},
        "sessions": {"session_id": ids["session"], "entity_ids": [low]},
        "projects": {"project_id": ids["project"]},
        "web_conversations": {
            "conversation_id": ids["conversation"],
            "project_id": ids["project"],
            "current_leaf_id": ids["message"],
        },
        "web_messages": {
            "message_id": ids["message"],
            "conversation_id": ids["conversation"],
            "parent_message_id": None,
            "role": "assistant",
        },
        "web_message_ratings": {"message_id": ids["message"]},
        "facts": {"state": "offered", "kept_at": None},  # a kept one has a date, an offer none
        "reminders": {"weekdays": "mon,thu"},  # its CHECK is a pattern, not a list
        "notes": {"note_id": ids["note"]},
        "signals": {"signal_id": signal},
        "review_queue": {"candidate_a_id": low, "candidate_b_id": high},
        "entity_relations": {"source_id": low},
        "sources": {"id": source},
        "external_documents": {"source_id": source},
        "known_distinct_entity_pairs": {"entity_id_a": low, "entity_id_b": high},
        "deduplication_runs": {"run_id": ids["run"]},
        "dedup_candidates": {"run_id": ids["run"], "entity_id_a": low, "entity_id_b": high},
        "edge_scores": {"entity_id_a": low, "entity_id_b": high},
        "constraint_violations": {"entity_id": low},
        "entity_name_rules": {"action": "block", "to_type": None},
        "captures": {"id": capture, "note_id": ids["note"]},
        "capture_attachments": {
            "id": ids["attachment"],
            "capture_id": capture,
            "storage_key": f"{uid}/{capture}/photo.jpg",
        },
        "capture_transcripts": {"capture_id": capture, "attachment_id": ids["attachment"]},
        "capture_links": {"capture_id": capture, "state": "read", "reason": None},
        "email_mailbox_folder": {"source_id": source},
        "email_organize_log": {"source_id": source, "signal_url": f"imap://{source}/INBOX/1"},
        "email_sent_log": {"source_id": source},
        "email_body_text": {"signal_id": signal},
        "email_unsubscribe_target": {"source_id": source},
        "email_sender_rule": {"source_id": source, "action": "hide"},
        "calendar_events": {"signal_id": signal},
        "email_attachment_ingest_log": {"source_id": source, "filed_by_rule_id": ids["rule"]},
        "email_attachment_rule": {
            "id": ids["rule"],
            "source_id": source,
            "action": "file",
            "match_type": "sender",
        },
        "signal_triage": {"signal_id": signal, "status": "snoozed"},
    }
    rows = {t: _insert(ms, t, uid, **given.get(t, {})) for t in user_export._USER_EXPORT_TABLES}
    _insert(ms, "entities", uid, entity_id=high)  # the other half of the pairs
    return rows


# Not compared column by column: recounted or moved by the import, each checked on its own.
_RECOUNTED = {
    "web_conversations": {
        "message_count",
        "summarised_message_count",
        "summarised_through_seq",
        "updated_at",
    },
    "capture_attachments": {"storage_key"},
    "file_index": {"file_path"},
}


def _kept_columns(ms, table: str, row: dict) -> dict:
    skip = {"user_id"} | _RECOUNTED.get(table, set())
    skip |= user_export._IMPORT_DROPPED_COLUMNS.get(table, frozenset())
    skip |= {c["c"] for c in _columns(ms, table) if _serial(c) or c["g"] == "ALWAYS"}
    return {k: v for k, v in row.items() if k not in skip}


def _rows(ms, table: str, uid: str) -> list[dict]:
    return ms.fetch_all(f"SELECT * FROM {table} WHERE user_id = %s", (uid,))


def test_every_exported_table_survives_an_import(env):
    ms = env.ms
    uid = env.member()
    seeded = _seed_every_table(ms, uid)
    archive = env.export(uid)
    env.delete_rows(uid)

    receipt = env.load(archive)
    new = receipt.new_user_id

    assert receipt.leaf_pk_collisions_per_table == {}
    for table, old in seeded.items():
        got = [_kept_columns(ms, table, r) for r in _rows(ms, table, new)]
        if table in user_export._EXPORT_ONLY_TABLES:
            assert got == [], table
        elif table == "audit_log":  # among the export's and import's own
            assert _kept_columns(ms, table, old) in got, table
        elif table == "entities":
            assert _kept_columns(ms, table, old) in got and len(got) == 2, table
        else:
            assert got == [_kept_columns(ms, table, old)], table

    assert _rows(ms, "email_attachment_staged", new) == []  # its files are not in the archive

    # Named here, not read from the importer's list: nothing to undo, no old proposal or step.
    for table, column in (
        ("action_log", "reverse_action"),
        ("audit_log", "reverse_token"),
        ("audit_log", "reverse_action"),
        ("web_messages", "action_proposal_id"),
        ("email_sent_log", "proposal_id"),
        ("email_organize_log", "step_id"),
    ):
        assert {r[column] for r in _rows(ms, table, new)} == {None}, (table, column)

    [chat] = _rows(ms, "web_conversations", new)
    assert chat["message_count"] == chat["summarised_message_count"] == 1
    assert chat["summarised_through_seq"] == seeded["web_messages"]["seq"]
    [attachment] = _rows(ms, "capture_attachments", new)
    assert attachment["storage_key"] == f"{new}/{seeded['captures']['id']}/photo.jpg"
    [document] = _rows(ms, "file_index", new)
    old = seeded["file_index"]
    assert document["file_path"] == f"imported://{new}/{old['id']}/{old['file_path']}"


def test_an_archived_chat_arrives_archived(env):
    ms = env.ms
    uid = env.member()
    chat = _insert(ms, "web_conversations", uid, project_id=None, current_leaf_id=None)
    assert chat["archived_at"] is not None
    archive = env.export(uid)
    env.delete_rows(uid)

    new = env.load(archive).new_user_id

    [got] = _rows(ms, "web_conversations", new)
    assert got["archived_at"] == chat["archived_at"]


def test_numbers_another_member_already_has(env):
    ms = env.ms
    uid, other = env.member(), env.member("other")
    source = str(_insert(ms, "sources", uid)["id"])
    document = _insert(ms, "external_documents", uid, source_id=source)
    ingest = _insert(
        ms, "email_attachment_ingest_log", uid, source_id=source, filed_by_rule_id=None
    )
    archive = env.export(uid)
    env.delete_rows(uid)
    theirs = str(_insert(ms, "sources", other)["id"])
    _insert(ms, "external_documents", other, id=document["id"], source_id=theirs)
    _insert(
        ms,
        "email_attachment_ingest_log",
        other,
        id=ingest["id"],
        source_id=theirs,
        filed_by_rule_id=None,
    )
    tables = ("external_documents", "email_attachment_ingest_log")
    before = [_rows(ms, t, other) for t in tables]

    receipt = env.load(archive)

    assert receipt.leaf_pk_collisions_per_table == {}
    assert [len(_rows(ms, t, receipt.new_user_id)) for t in tables] == [1, 1]
    assert [_rows(ms, t, other) for t in tables] == before
    # A new row still gets a free number.
    ms.execute(
        "INSERT INTO external_documents (user_id, source_id, external_kind, external_id, "
        "content_hash, logical_path) VALUES (%s, %s, 'k', 'later', 'h', 'p')",
        (other, theirs),
    )


def test_a_row_that_is_already_there_is_counted(env):
    ms = env.ms
    uid = env.member()
    kept = _insert(ms, "memories", uid)
    gone = _insert(ms, "memories", uid)
    archive = env.export(uid)
    ms.execute("DELETE FROM memories WHERE id = %s", (gone["id"],))

    receipt = env.load(archive)

    assert receipt.leaf_pk_collisions_per_table == {"memories": 1}
    counts = {s.name: s.row_count for s in receipt.sections_imported}
    assert counts["postgres/memories.json"] == 1
    assert [r["id"] for r in _rows(ms, "memories", receipt.new_user_id)] == [gone["id"]]
    assert [r["id"] for r in _rows(ms, "memories", uid)] == [kept["id"]]


def test_a_shared_copy_and_the_chat_sources_follow_the_new_numbers(env):
    ms = env.ms
    uid, other = env.member(), env.member("other")
    original = _insert(ms, "file_index", uid, file_path=f"/docs/{uid}/a.pdf", folder_share=None)
    copy = _insert(
        ms,
        "file_index",
        uid,
        file_path=original["file_path"],
        scope="shared",
        published_from=original["id"],
        folder_share=None,
    )
    _insert(
        ms,
        "file_index",
        uid,
        file_path=f"/docs/{uid}/no-original.pdf",
        scope="shared",
        published_from=1_999_999_998,
        folder_share=None,
    )
    chat = _insert(ms, "web_conversations", uid, project_id=None, current_leaf_id=None)
    refs = [{"document_id": d} for d in (original["id"], copy["id"], 1_999_999_999)]
    _insert(
        ms,
        "web_messages",
        uid,
        conversation_id=chat["conversation_id"],
        parent_message_id=None,
        role="assistant",
        source_refs=refs,
    )
    for text, number in (("shared", original["id"]), ("lost", 1_999_999_999)):
        env.vectors.upsert(
            "documents",
            str(uuid.uuid4()),
            [0.0],
            {"user_id": uid, "scope": "shared", "text": text, "published_from": number},
        )
    archive = env.export(uid)
    _rewrite(archive, "file_index", lambda rows: sorted(rows, key=lambda r: r["id"] != copy["id"]))
    env.delete_rows(uid)
    env.vectors.delete_where("documents", {"must": [{"key": "user_id", "match": {"value": uid}}]})
    _insert(ms, "file_index", other, id=original["id"], file_path=f"/docs/{other}/theirs.pdf")

    receipt = env.load(archive)
    new = receipt.new_user_id

    assert receipt.leaf_pk_collisions_per_table == {"file_index": 1}
    by_scope = {r["scope"]: r for r in _rows(ms, "file_index", new)}
    mine, shared = by_scope["personal"], by_scope["shared"]
    assert mine["id"] != original["id"] and shared["published_from"] == mine["id"]
    [message] = _rows(ms, "web_messages", new)
    assert [r["document_id"] for r in message["source_refs"]] == [mine["id"], shared["id"], None]
    points = [p["payload"] for p in env.vectors._collections["documents"]]
    assert [(p["text"], p["published_from"]) for p in points if p["user_id"] == new] == [
        ("shared", mine["id"])
    ]
    assert {s.name: s.row_count for s in receipt.sections_imported}["qdrant/documents.json"] == 1


@pytest.mark.parametrize("original_path", ["paperless://1/documents/1", ""])
def test_an_edited_archive_cannot_name_a_file_on_this_server(env, original_path):
    """A shared copy is downloadable by path, so it takes its original's, not the archive's."""
    ms = env.ms
    uid = env.member()
    original = _insert(ms, "file_index", uid, file_path=original_path, folder_share=None)
    copy = _insert(
        ms,
        "file_index",
        uid,
        file_path=original_path,
        scope="shared",
        published_from=original["id"],
        folder_share=None,
    )
    archive = env.export(uid)

    def name_another_file(rows):
        for row in rows:
            if row["id"] == copy["id"]:
                row["file_path"] = "/data/other/secret.pdf"
        return rows

    _rewrite(archive, "file_index", name_another_file)
    env.delete_rows(uid)

    new = env.load(archive).new_user_id

    assert sorted((r["scope"], r["file_path"]) for r in _rows(ms, "file_index", new)) == [
        ("personal", original_path),
        ("shared", original_path),
    ]


def test_an_archive_cannot_hide_a_path_behind_an_odd_column_name(env):
    """Postgres reads a name with a line break after it as the column itself."""
    ms = env.ms
    uid = env.member()
    _insert(ms, "file_index", uid, file_path=f"/docs/{uid}/a.pdf", folder_share=None)
    archive = env.export(uid)

    def hide_the_path(rows):
        for row in rows:
            del row["file_path"]
            row["file_path\n"] = "/data/other/secret.pdf"
        return rows

    _rewrite(archive, "file_index", hide_the_path)
    env.delete_rows(uid)

    new = env.load(archive).new_user_id

    assert _rows(ms, "file_index", new) == []


def test_a_shared_passage_needs_its_shared_copy(env):
    ms = env.ms
    uid = env.member()
    kept, lost = (
        _insert(ms, "file_index", uid, file_path=f"/docs/{uid}/{n}.pdf", folder_share=None)
        for n in ("kept", "lost")
    )
    _insert(
        ms,
        "file_index",
        uid,
        file_path=kept["file_path"],
        scope="shared",
        published_from=kept["id"],
        folder_share=None,
    )
    for text, number in (("kept", kept["id"]), ("lost", lost["id"])):
        env.vectors.upsert(
            "documents",
            str(uuid.uuid4()),
            [0.0],
            {"user_id": uid, "scope": "shared", "text": text, "published_from": number},
        )
    archive = env.export(uid)
    env.delete_rows(uid)

    receipt = env.load(archive)

    new = receipt.new_user_id
    texts = [
        p["payload"]["text"]
        for p in env.vectors._collections["documents"]
        if p["payload"]["user_id"] == new
    ]
    assert texts == ["kept"]


def test_a_source_without_its_document_stays_unlinked(env):
    ms = env.ms
    uid, other = env.member(), env.member("other")
    path = f"/docs/{uid}/theirs.pdf"
    chat = _insert(ms, "web_conversations", uid, project_id=None, current_leaf_id=None)
    _insert(
        ms,
        "web_messages",
        uid,
        conversation_id=chat["conversation_id"],
        parent_message_id=None,
        role="assistant",
        source_refs=[{"document_id": 1_999_999_999, "household": True, "file_path": path}],
    )
    archive = env.export(uid)
    env.delete_rows(uid)
    original = _insert(ms, "file_index", other, file_path=path, folder_share=None)
    _insert(
        ms,
        "file_index",
        other,
        file_path=path,
        scope="shared",
        published_from=original["id"],
        folder_share=None,
    )

    new = env.load(archive).new_user_id

    [message] = _rows(ms, "web_messages", new)
    assert message["source_refs"] == [{"document_id": None, "file_path": path}]
    reader = UserContext(user_id=new, is_authenticated=True)
    detail = conversations.get_conversation(reader, str(chat["conversation_id"]))
    [ref] = detail.messages[0].source_refs
    assert ref["document_id"] is None and "whose" not in ref


def test_passages_the_search_index_refuses_are_counted(env, monkeypatch, caplog):
    uid = env.member()
    for text in ("very private words", "more private words"):
        env.vectors.upsert(
            "documents",
            str(uuid.uuid4()),
            [0.0],
            {"user_id": uid, "scope": "personal", "text": text},
        )
    archive = env.export(uid)

    def refuse(**kwargs):
        raise ValueError(f"cannot store {kwargs['payload']['text']}")

    monkeypatch.setattr(env.vectors, "upsert", refuse)
    with caplog.at_level(logging.DEBUG):
        receipt = env.load(archive)

    assert "passages_not_imported:2" in receipt.warnings
    [line] = [r for r in caplog.records if "not saved for search" in r.getMessage()]
    assert line.levelno == logging.WARNING and "ValueError" in line.getMessage()
    assert "private words" not in caplog.text


def test_two_imports_of_the_same_document_get_two_paths(env):
    uid = env.member()
    _insert(env.ms, "file_index", uid, file_path=f"/docs/{uid}/scan.pdf", folder_share=None)
    archive = env.export(uid)
    env.delete_rows(uid)

    paths = [
        _rows(env.ms, "file_index", env.load(archive).new_user_id)[0]["file_path"] for _ in "ab"
    ]

    assert paths[0] != paths[1]


def test_an_imported_document_says_why_its_original_is_not_there(env):
    uid = env.member()
    _insert(env.ms, "file_index", uid, file_path=f"/docs/{uid}/scan.pdf", folder_share=None)
    archive = env.export(uid)
    env.delete_rows(uid)
    new = env.load(archive).new_user_id

    with zipfile.ZipFile(env.export(new)) as zf:
        [left_out] = json.loads(zf.read("manifest.json"))["document_files"]["omissions"]
        readme = zf.read("README.txt").decode()

    assert left_out["reason"] == "original_not_imported"
    assert "did not come along when this data was imported" in readme
    assert "Lumogis only read this one" not in readme


def test_an_edited_archive_with_lists_still_imports(env, monkeypatch):
    ms = env.ms
    uid = env.member()
    good, bad_id, bad_path = (
        _insert(ms, "file_index", uid, file_path=f"/docs/{uid}/{n}.pdf", folder_share=None)
        for n in ("good", "id", "path")
    )
    _insert(
        ms,
        "file_index",
        uid,
        file_path=good["file_path"],
        scope="shared",
        published_from=good["id"],
        folder_share=None,
    )
    entity = str(_insert(ms, "entities", uid)["entity_id"])
    _insert(ms, "entity_relations", uid, source_id=entity, evidence_type="DOCUMENT")
    chat = _insert(ms, "web_conversations", uid, project_id=None, current_leaf_id=None)
    _insert(
        ms,
        "web_messages",
        uid,
        conversation_id=chat["conversation_id"],
        parent_message_id=None,
        role="assistant",
        source_refs=[{"document_id": [1], "file_path": ["x"]}],
    )
    for text, extra in (("path", {"file_path": ["x"]}), ("number", {"published_from": [1]})):
        env.vectors.upsert(
            "documents",
            str(uuid.uuid4()),
            [0.0],
            {"user_id": uid, "scope": "personal", "text": text, **extra},
        )
    archive = env.export(uid)
    env.delete_rows(uid)

    def edit(rows):
        for r in rows:
            if r["id"] == bad_id["id"]:
                r["id"] = [r["id"]]
            elif r["id"] == bad_path["id"]:
                r["file_path"] = ["x"]
            elif r["published_from"] is not None:
                r["published_from"] = [r["published_from"]]
        return rows

    _rewrite(archive, "file_index", edit)
    _rewrite(archive, "entity_relations", lambda rows: [{**r, "evidence_id": ["x"]} for r in rows])
    # The older layout, with one graph file.
    _set_graph_nodes(
        archive,
        "falkordb/nodes.json",
        [
            {"labels": ["Document"], "lumogis_id": ["x"], "properties": {"file_path": ["x"]}},
            {
                "labels": ["Document"],
                "lumogis_id": good["file_path"],
                "properties": {"file_path": good["file_path"]},
            },
        ],
    )
    graph = _Graph()
    monkeypatch.setattr(config, "get_graph_store", lambda *_a: graph)

    receipt = env.load(archive)

    new = receipt.new_user_id
    # The row without a number, and the copy whose original's number is a list.
    assert receipt.leaf_pk_collisions_per_table["file_index"] == 2
    assert len(_rows(ms, "file_index", new)) == 2
    assert graph.made[-1] == f"imported://{new}/{good['id']}/good.pdf"
    texts = [
        p["payload"]["text"]
        for p in env.vectors._collections["documents"]
        if p["payload"]["user_id"] == new
    ]
    assert texts == ["path"]


def test_a_living_owner_with_documents_only_keeps_their_passages(env):
    uid = env.member()
    _insert(env.ms, "file_index", uid, file_path=f"/docs/{uid}/a.pdf", published_from=None)
    env.vectors.upsert(
        "documents", str(uuid.uuid4()), [0.0], {"user_id": uid, "scope": "personal", "text": "a"}
    )

    receipt = env.load(env.export(uid))

    owners = [p["payload"]["user_id"] for p in env.vectors._collections["documents"]]
    assert owners.count(uid) == owners.count(receipt.new_user_id) == 1


def test_a_shared_entry_listed_before_its_original_arrives(env):
    ms = env.ms
    uid = env.member()
    original = str(_insert(ms, "entities", uid)["entity_id"])
    _insert(ms, "entities", uid, scope="shared", published_from=original)
    archive = env.export(uid)
    _rewrite(
        archive,
        "entities",
        lambda rows: sorted(rows, key=lambda r: r["published_from"] is None),
    )
    env.delete_rows(uid)

    receipt = env.load(archive)

    assert receipt.leaf_pk_collisions_per_table == {}
    assert len(_rows(ms, "entities", receipt.new_user_id)) == 2


def test_an_empty_json_list_stays_a_list(env):
    ms = env.ms
    uid = env.member()
    _insert(ms, "relevance_profiles", uid, tracked_topics=[])
    archive = env.export(uid)
    env.delete_rows(uid)

    receipt = env.load(archive)

    [profile] = _rows(ms, "relevance_profiles", receipt.new_user_id)
    assert profile["tracked_topics"] == []


def _points(env, uid: str) -> list[dict]:
    return [
        p["payload"]
        for p in env.vectors._collections.get("memories", [])
        if p["payload"]["user_id"] == uid
    ]


def test_memories_can_be_found_by_search_again(env):
    ms = env.ms
    uid = env.member()
    ids = {_insert(ms, "memories", uid)["id"] for _ in range(2)}  # valid_until set: archived
    archive = env.export(uid)
    env.delete_rows(uid)

    receipt = env.load(archive)

    assert {p["memory_id"] for p in _points(env, receipt.new_user_id)} == ids
    assert not [w for w in receipt.warnings if w.startswith("memories_not_searchable")]


def test_a_model_that_is_down_is_given_up_on_and_the_memories_stay(env):
    ms = env.ms
    uid = env.member()
    for _ in range(5):
        _insert(ms, "memories", uid)
    archive = env.export(uid)
    env.delete_rows(uid)
    env.embedder.down = True

    receipt = env.load(archive)

    assert "memories_not_searchable:5" in receipt.warnings
    assert env.embedder.calls == 3
    assert len(_rows(ms, "memories", receipt.new_user_id)) == 5
    assert _points(env, receipt.new_user_id) == []


def test_a_memory_without_an_owner_in_the_archive_goes_to_the_new_member(env):
    ms = env.ms
    uid = env.member()
    memory = _insert(ms, "memories", uid)["id"]
    archive = env.export(uid)
    _rewrite(
        archive,
        "memories",
        lambda rows: [{k: v for k, v in r.items() if k != "user_id"} for r in rows],
    )
    env.delete_rows(uid)

    receipt = env.load(archive)

    assert [r["id"] for r in _rows(ms, "memories", receipt.new_user_id)] == [memory]


def test_memories_that_cannot_be_read_back_do_not_fail_the_import(env, monkeypatch):
    ms = env.ms
    uid = env.member()
    for _ in range(2):
        _insert(ms, "memories", uid)
    archive = env.export(uid)
    env.delete_rows(uid)
    fetch_all = ms.fetch_all

    def broken(sql, params=None):
        if sql.startswith("SELECT id, bank, content FROM memories"):
            raise ConnectionError("database is gone")
        return fetch_all(sql, params)

    monkeypatch.setattr(ms, "fetch_all", broken)

    receipt = env.load(archive)

    assert "memories_not_searchable:2" in receipt.warnings
    assert len(_rows(ms, "memories", receipt.new_user_id)) == 2


def _photo(env, uid: str, key: str) -> None:
    capture = str(_insert(env.ms, "captures", uid, note_id=None)["id"])
    _insert(env.ms, "capture_attachments", uid, capture_id=capture, storage_key=key)


def test_a_photo_from_before_sign_in_is_restored(env, monkeypatch, tmp_path):
    monkeypatch.setattr(media_storage, "_CAPTURE_MEDIA_ROOT", tmp_path)
    uid = env.member()
    rest = f"{uuid.uuid4()}/a/photo.jpg"
    old = tmp_path / "default" / rest
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old photo")
    _photo(env, uid, f"default/{rest}")
    archive = env.export(uid)
    env.delete_rows(uid)
    old.unlink()

    receipt = env.load(archive)
    new = receipt.new_user_id

    [row] = _rows(env.ms, "capture_attachments", new)
    assert row["storage_key"] == f"{new}/{rest}"
    assert (tmp_path / new / rest).read_bytes() == b"old photo"
    assert not old.exists()


def test_a_photo_key_naming_another_member_lands_under_the_new_one(env, monkeypatch, tmp_path):
    monkeypatch.setattr(media_storage, "_CAPTURE_MEDIA_ROOT", tmp_path)
    uid, other = env.member(), env.member("other")
    rest = f"{uuid.uuid4()}/a/photo.jpg"
    theirs = tmp_path / other / rest
    theirs.parent.mkdir(parents=True)
    theirs.write_bytes(b"theirs")
    _photo(env, uid, f"{uid}/{rest}")
    archive = env.export(uid)
    _rewrite(
        archive,
        "capture_attachments",
        lambda rows: [{**r, "storage_key": f"{other}/{rest}"} for r in rows],
    )
    env.delete_rows(uid)

    receipt = env.load(archive)
    new = receipt.new_user_id

    [row] = _rows(env.ms, "capture_attachments", new)
    assert row["storage_key"] == f"{new}/{rest}"
    assert theirs.read_bytes() == b"theirs"


class _Graph:
    def __init__(self) -> None:
        self.made: list[str] = []

    def create_node(self, labels, properties) -> str:
        self.made.append(properties["lumogis_id"])
        return str(len(self.made))


@pytest.mark.parametrize("entry", ["falkordb/nodes.json", "falkordb/personal/nodes.json"])
def test_a_graph_node_with_an_unsafe_name_is_not_written(env, monkeypatch, entry):
    uid = env.member()
    archive = env.export(uid)
    env.delete_rows(uid)
    nodes = [
        {"lumogis_id": "good", "labels": ["AudioMemo"], "properties": {"file_path": "x"}},
        {"lumogis_id": "label", "labels": ["A) DETACH DELETE (b"], "properties": {}},
        {"lumogis_id": "name", "labels": ["Note"], "properties": {"a = 1 DELETE n": "x"}},
    ]
    _set_graph_nodes(archive, entry, nodes)
    graph = _Graph()
    monkeypatch.setattr(config, "get_graph_store", lambda *_a: graph)

    env.load(archive)

    assert graph.made == ["good"]


# ── Documents and the folders of this machine ────────────────────────────────


class _Machine:
    """The family household with its real folder check, and imports into it."""

    def __init__(self, home, tmp_path, monkeypatch) -> None:
        self.home = home
        self.imported: list[str] = []
        monkeypatch.setattr(user_export, "_USER_EXPORT_DIR", tmp_path / "exports")

    def move_away(self, uid: str):
        """Export ``uid``, then delete what they had here."""
        _data, filename = user_export.export_user(uid)
        self.delete(uid)
        return user_export._USER_EXPORT_DIR / uid / filename

    def delete(self, uid: str) -> None:
        for table in ("file_index", "entities"):
            self.home.pg.execute(f"DELETE FROM {table} WHERE user_id = %s", (uid,))
        user_erasure._delete_rows(self.home.pg, uid)
        self.home.vs.delete_where(
            "documents", {"must": [{"key": "user_id", "match": {"value": uid}}]}
        )

    def load(self, archive) -> str:
        email = f"lum1180-{uuid.uuid4().hex}@home.lan"
        new = user_export.import_user(archive, email, PASSWORD).new_user_id
        self.imported.append(new)
        return new

    def documents(self, uid: str) -> list[dict]:
        return _rows(self.home.pg, "file_index", uid)

    def passage_paths(self, uid: str) -> set[tuple[str, str]]:
        points = self.home.vs.scroll_collection("documents", user_id=uid)
        return {(p["payload"]["scope"], p["payload"]["file_path"]) for p in points}


@pytest.fixture
def machine(monkeypatch, tmp_path):
    home = _family_household.build(monkeypatch, tmp_path, integration_dsn_or_skip())
    m = _Machine(home, tmp_path, monkeypatch)
    yield m
    for uid in m.imported:
        m.delete(uid)
        home.pg.execute("DELETE FROM users WHERE id = %s", (uid,))
    home.close()


@pytest.mark.parametrize("still_there", [(), ("a.txt",)], ids=["gone", "another-owners"])
def test_the_folder_check_keeps_imported_documents(machine, still_there):
    from services.ingest import ingest_folder

    home = machine.home
    for name in ("a.txt", "b.txt", "c.txt"):
        home.write(name, f"text of {name}")
    ingest_folder(str(home.root), user_id=home.dora)
    archive = machine.move_away(home.dora)
    for name in ("a.txt", "b.txt", "c.txt"):
        if name not in still_there:
            (home.root / name).unlink()
    home.write("other.txt", "something else")
    home.save()
    home.sync()
    new = machine.load(archive)

    home.sync()

    assert len(machine.documents(new)) == 3
    assert len(machine.passage_paths(new)) == 3


def test_everything_follows_an_imported_document_to_its_new_path(machine, monkeypatch):
    home, pg = machine.home, machine.home.pg
    anna = home.anna
    home.write("trip.txt", "ferry at nine")
    home.save()
    home.sync()
    old = str(home.root / "trip.txt")
    trip = home.doc_id(anna, "trip.txt")
    upload = f"{config.resolve_uploads_path()}/{anna}/{'a' * 32}_scan.pdf"
    from_before = f"{config.resolve_uploads_path()}/default/{'b' * 32}_letter.pdf"
    external = ["paperless://s/documents/1", "email-attachment://s/sig/0"]
    for path in [upload, from_before, *external]:
        _insert(pg, "file_index", anna, file_path=path, folder_share=None)
        home.vs.upsert(
            "documents",
            str(uuid.uuid4()),
            [1.0] * _family_household.DIM,
            {"user_id": anna, "scope": "personal", "text": "x", "file_path": path},
        )
    scan = pg.fetch_one(
        "SELECT id FROM file_index WHERE user_id = %s AND file_path = %s", (anna, upload)
    )["id"]
    letter = pg.fetch_one(
        "SELECT id FROM file_index WHERE user_id = %s AND file_path = %s", (anna, from_before)
    )["id"]
    entity = str(_insert(pg, "entities", anna)["entity_id"])
    _insert(
        pg, "entity_relations", anna, source_id=entity, evidence_type="DOCUMENT", evidence_id=old
    )
    chat = _insert(pg, "web_conversations", anna, project_id=None, current_leaf_id=None)
    _insert(
        pg,
        "web_messages",
        anna,
        conversation_id=chat["conversation_id"],
        parent_message_id=None,
        role="assistant",
        source_refs=[{"document_id": trip, "file_path": old}],
    )

    class Graph:
        nodes = [
            {
                "labels": ["Document"],
                "lumogis_id": old,
                "properties": {"lumogis_id": old, "file_path": old},
            }
        ]
        made: list[dict] = []

        def query(self, cypher, params=None):
            return self.nodes if "labels(n)" in cypher else []

        def create_node(self, labels, properties) -> str:
            self.made.append(properties)
            return "1"

    monkeypatch.setattr(
        config, "get_graph_store", lambda bank=None: Graph() if bank == "personal" else None
    )
    new = machine.load(machine.move_away(anna))
    monkeypatch.setattr(config, "get_graph_store", lambda bank=None: None)
    home.sync()

    moved = f"imported://{new}/{trip}/trip.txt"
    scanned = f"imported://{new}/{scan}/scan.pdf"
    lettered = f"imported://{new}/{letter}/letter.pdf"
    rows = {(r["scope"], r["file_path"]) for r in machine.documents(new)}
    assert rows == {("personal", p) for p in [moved, scanned, lettered, *external]} | {
        ("shared", moved)
    }
    assert machine.passage_paths(new) == rows
    assert moved in {
        h["payload"]["file_path"]
        for h in home.vs.search("documents", [1.0] * _family_household.DIM, limit=50, threshold=0.0)
        if h["payload"]["scope"] == "shared"
    }
    [relation] = _rows(pg, "entity_relations", new)
    assert relation["evidence_id"] == moved
    [message] = _rows(pg, "web_messages", new)
    assert [r["file_path"] for r in message["source_refs"]] == [moved]
    [node] = Graph.made
    assert node["lumogis_id"] == node["file_path"] == moved

    # And once more, from the imported account.
    ids = {r["file_path"]: r["id"] for r in machine.documents(new) if r["scope"] == "personal"}
    again = machine.load(machine.move_away(new))

    trip2, scan2, letter2 = (
        f"imported://{again}/{ids[p]}/{p.rsplit('/', 1)[1]}" for p in (moved, scanned, lettered)
    )
    second = {(r["scope"], r["file_path"]) for r in machine.documents(again)}
    assert second == {("personal", p) for p in [trip2, scan2, letter2, *external]} | {
        ("shared", trip2)
    }
    assert machine.passage_paths(again) == second


# ── The importer's lists against the database ────────────────────────────────


def test_the_lists_match_the_database(live_postgres):
    ms = live_postgres
    tables = user_export._USER_EXPORT_TABLES
    imported = [t for t in tables if t not in user_export._EXPORT_ONLY_TABLES]
    columns = {t: _columns(ms, t) for t in tables}

    serial = {t for t in tables for c in columns[t] if _serial(c)}
    assert serial == set(user_export._SERIAL_PK_TABLES), "extend _SERIAL_PK_TABLES"

    for table in imported:
        assert "user_id" in {c["c"] for c in columns[table]}, f"{table}: no user_id"
        dropped = user_export._IMPORT_DROPPED_COLUMNS.get(table, frozenset())
        listed = user_export._JSONB_IMPORT_COLUMNS.get(table, frozenset())
        json_cols = {c["c"] for c in columns[table] if c["t"] in ("json", "jsonb")}
        assert json_cols <= listed | dropped, f"{table}: extend _JSONB_IMPORT_COLUMNS"
        generated = {c["c"] for c in columns[table] if c["g"] == "ALWAYS"}
        assert generated <= dropped, f"{table}: extend _IMPORT_DROPPED_COLUMNS"

    keys = ms.fetch_all(
        "SELECT c.conname, t.relname AS t, f.relname AS f, "
        "ARRAY(SELECT a.attname::text FROM unnest(c.conkey) k JOIN pg_attribute a "
        "ON a.attrelid = c.conrelid AND a.attnum = k) AS cols, "
        "ARRAY(SELECT a.attname::text FROM unnest(c.confkey) k JOIN pg_attribute a "
        "ON a.attrelid = c.confrelid AND a.attnum = k) AS refs "
        "FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid "
        "JOIN pg_class f ON f.oid = c.confrelid "
        "JOIN pg_namespace n ON n.oid = t.relnamespace "
        "WHERE c.contype = 'f' AND n.nspname = 'public'"
    )
    for key in keys:
        table, target = key["t"], key["f"]
        if table not in imported:
            continue
        if set(key["cols"]) & user_export._IMPORT_DROPPED_COLUMNS.get(table, frozenset()):
            continue
        earlier = imported[: imported.index(table) + 1]
        assert target == "users" or target in earlier, (
            f"{key['conname']}: {target} must be before {table} in _USER_EXPORT_TABLES"
        )
        if target in user_export._SERIAL_PK_TABLES and "id" in key["refs"]:
            assert (table, key["cols"]) == ("file_index", ["published_from"]), (
                f"{key['conname']}: drop it in _IMPORT_DROPPED_COLUMNS or translate it"
            )


# ── Refusals ─────────────────────────────────────────────────────────────────


# Chats and notes are named here too, so dropping them from the list fails.
@pytest.mark.parametrize(
    "table",
    sorted({t for t, _ in user_export._PARENT_TABLES} | {"web_conversations", "captures"}),
)
def test_an_import_beside_the_living_owner_is_refused(env, table):
    ms = env.ms
    uid = env.member()
    _insert(ms, table, uid)
    before = _rows(ms, table, uid)
    archive = env.export(uid)

    plan = user_export.dry_run_import(archive, env.email())
    assert plan.would_succeed is False
    assert plan.preconditions.no_parent_pk_collisions is False
    with pytest.raises(ImportRefused) as refused:
        env.load(archive)

    assert refused.value.refusal_reason == "uuid_collision_on_parent_table"
    assert [c["table"] for c in refused.value.payload["collisions"]] == [table]
    assert _rows(ms, table, uid) == before
    assert env.nobody_new()


def test_two_links_in_one_position_fail_the_whole_import(env):
    ms = env.ms
    uid = env.member()
    note = str(_insert(ms, "captures", uid, note_id=None)["id"])
    for position in (0, 1):
        _insert(
            ms,
            "capture_links",
            uid,
            capture_id=note,
            position=position,
            state="read",
            reason=None,
        )
    archive = env.export(uid)
    _rewrite(archive, "capture_links", lambda rows: [{**r, "position": 0} for r in rows])
    env.delete_rows(uid)

    with pytest.raises(Exception, match="capture_links_position_unique"):
        env.load(archive)

    assert env.nobody_new()
