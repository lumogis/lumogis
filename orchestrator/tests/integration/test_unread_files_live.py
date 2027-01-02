# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Files without a document are listed for their owner, on real Postgres and real files."""
# ruff: noqa: F811 - pytest fixtures are imported by name and requested by name

from __future__ import annotations

import os
import uuid
from pathlib import Path

import psycopg2
import pytest
from services.document_purge import purge_document
from services.documents import list_document_page
from tests.integration._pgguard import integration_dsn_or_skip

import config
from services import batch_queue
from services import family_sync
from services import inbox_look
from services import ingest
from services import unread_files
from tests import _family_household

pytestmark = pytest.mark.integration

MIGRATION = Path(__file__).resolve().parents[3] / "postgres" / "migrations" / "131-unread-files.sql"
ATTACK = "a forbidden phrase"


def _block_attacks(monkeypatch) -> None:
    from services import injection_sanitiser

    monkeypatch.setenv("INJECTION_ACTION", "block_ingest")
    rule = injection_sanitiser.PatternRuleRow("hi", "x", "high", ATTACK, True)
    monkeypatch.setattr(injection_sanitiser, "ensure_patterns_loaded", lambda: (rule,))


def _broken(_path: str) -> str:
    raise ValueError("cannot parse")


@pytest.fixture
def home(monkeypatch, tmp_path):
    from services import batch_handlers  # noqa: F401 - registers the upload job

    dsn = integration_dsn_or_skip()
    h = _family_household.build(monkeypatch, tmp_path, dsn)
    h.dsn = dsn
    h.workspace = (tmp_path / "workspace").resolve()
    extractors = dict(config.get_extractors())
    extractors.update({".jpg": lambda p: "", ".boom": _broken})
    monkeypatch.setattr(config, "get_extractors", lambda: extractors)
    monkeypatch.setattr(family_sync, "_services_answer", lambda: True)
    yield h
    users = [h.anna, h.ben, h.carl, h.dora]
    for table in ("unread_files", "chat_attachments", "user_batch_jobs"):
        h.pg.execute(f"DELETE FROM {table} WHERE user_id = ANY(%s)", (users,))
    h.close()


def _upload(home, who: str, name: str, text: str = "") -> str:
    path = home.workspace / "uploads" / who / f"{uuid.uuid4().hex}_{name}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return str(path)


def _read(home, who: str, path: str) -> None:
    home.do_job(who, "ingest_upload", {"stored_path": path, "file_id": uuid.uuid4().hex})


def _list(who: str) -> dict[str, str]:
    return {f.name: f.reason for f in unread_files.list_page(who, 200)[0]}


def _entry(who: str, name: str):
    return next(f for f in unread_files.list_page(who, 200)[0] if f.name == name)


def _fail_for_good(home, who: str, path: str) -> None:
    job = batch_queue.enqueue(
        user_id=who, kind="ingest_upload", payload={"stored_path": path, "file_id": "f"}
    )
    home.pg.execute(
        "UPDATE user_batch_jobs SET status = 'running', started_at = NOW() WHERE id = %s", (job,)
    )
    batch_queue.fail(job, "boom", max_attempts=1)


def _chat_file(home, who: str, path: str) -> None:
    home.pg.execute(
        "INSERT INTO chat_attachments (id, user_id, stored_path, original_filename, "
        "stored_suffix, mime_type, kind, size_bytes) "
        "VALUES (%s, %s, %s, 'p.jpg', '.jpg', 'image/jpeg', 'image', 1)",
        (str(uuid.uuid4()), who, path),
    )


def _stored(home, who: str) -> set[str]:
    rows = home.pg.fetch_all("SELECT file_path FROM unread_files WHERE user_id = %s", (who,))
    return {Path(r["file_path"]).name for r in rows}


# ── uploads ──────────────────────────────────────────────────────────────────


def test_each_upload_without_a_document_is_listed_for_its_member_only(home, monkeypatch):
    _block_attacks(monkeypatch)
    _read(home, home.anna, _upload(home, home.anna, "empty.txt"))
    _read(home, home.anna, _upload(home, home.anna, "attack.txt", ATTACK))
    _fail_for_good(home, home.anna, _upload(home, home.anna, "bad.pdf", "x"))
    assert _list(home.anna) == {
        "empty.txt": "no_text",
        "attack.txt": "blocked",
        "bad.pdf": "unreadable",
    }
    assert _list(home.ben) == {}
    entry = _entry(home.anna, "empty.txt")
    assert (entry.area, entry.folder, entry.can_delete) == ("upload", "", True)


def test_a_file_that_gets_text_leaves_and_one_that_loses_it_says_why_on_the_document(
    home, monkeypatch
):
    from auth import UserContext

    path = _upload(home, home.anna, "note.txt")
    _read(home, home.anna, path)
    Path(path).write_text("milk and eggs")
    _read(home, home.anna, path)
    assert _list(home.anna) == {} and _stored(home, home.anna) == set()

    user = UserContext(user_id=home.anna, is_authenticated=True, role="admin")

    def says() -> str | None:
        return list_document_page(user, limit=10)[0][0].error_message

    Path(path).write_text("")
    _read(home, home.anna, path)
    assert _list(home.anna) == {}
    assert says() == "Lumogis found no text in this file."

    _block_attacks(monkeypatch)
    Path(path).write_text(ATTACK)
    _read(home, home.anna, path)
    assert says().startswith("Held back:")

    monkeypatch.setattr(unread_files, "reason_for", lambda *a: 1 / 0)
    assert says() is None


def test_a_document_without_pieces_and_without_such_a_note_says_nothing(home):
    from auth import UserContext

    user = UserContext(user_id=home.anna, is_authenticated=True, role="admin")
    path = _upload(home, home.anna, "old.txt")
    home.pg.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id) "
        "VALUES (%s, 'h', '.txt', 0, %s)",
        (path, home.anna),
    )

    def says() -> str | None:
        return list_document_page(user, limit=10)[0][0].error_message

    assert says() is None
    unread_files.note(home.anna, path, "unreadable")
    assert says() is None


def test_the_same_note_again_keeps_its_time(home):
    path = _upload(home, home.anna, "a.txt")

    def noted_at(reason: str):
        unread_files.note(home.anna, path, reason)
        return home.pg.fetch_one(
            "SELECT noted_at FROM unread_files WHERE user_id = %s", (home.anna,)
        )["noted_at"]

    first = noted_at("no_text")
    assert noted_at("no_text") == first
    second = noted_at("blocked")
    assert second > first
    Path(path).write_text("longer")
    assert noted_at("blocked") > second


def test_own_uploads_come_first_and_missing_files_hide_nothing(home, monkeypatch):
    monkeypatch.setenv("INGEST_PATHS_OWNER_USER_ID", home.anna)
    unread_files.note(home.anna, _upload(home, home.anna, "mine.txt"), "no_text")
    unread_files.note(home.anna, str(home.write("older.txt", "")), "no_text")
    home.pg.execute(
        "INSERT INTO unread_files (user_id, file_path, reason) "
        "SELECT %s, %s || n, 'no_text' FROM generate_series(1, 1100) AS n",
        (home.anna, str(home.write("older.txt", "")) + ".gone-"),
    )
    unread_files.note(home.anna, str(home.write("newer.txt", "")), "no_text")
    files, has_more = unread_files.list_page(home.anna, 200)
    assert [f.name for f in files] == ["mine.txt", "newer.txt", "older.txt"]
    assert not has_more
    assert unread_files.list_page(home.anna, 2)[1]


def test_a_failed_upload_is_listed_before_the_job_says_it_failed(home, monkeypatch):
    from services import ingest_progress

    seen = []
    monkeypatch.setattr(
        ingest_progress, "mark_ingest_job_failed", lambda **_: seen.append(_list(home.anna))
    )
    _fail_for_good(home, home.anna, _upload(home, home.anna, "bad.pdf", "x"))
    assert seen == [{"bad.pdf": "unreadable"}]


def test_a_new_file_with_skipped_pages_and_no_text_is_unreadable(home, monkeypatch):
    from models.ingest import ExtractResult

    extractors = dict(config.get_extractors())
    extractors[".boom"] = lambda p: ExtractResult(elements=[], ocr_pages=1, ocr_pages_skipped=1)
    monkeypatch.setattr(config, "get_extractors", lambda: extractors)
    _read(home, home.anna, _upload(home, home.anna, "scan.boom", "x"))
    assert _list(home.anna) == {"scan.boom": "unreadable"}


def test_a_picture_without_text_counts_only_when_the_member_uploaded_it(home):
    folder = home.write("holiday.jpg", "")
    ingest.ingest_file(str(folder), user_id=home.anna)
    assert _stored(home, home.anna) == set()
    _read(home, home.anna, _upload(home, home.anna, "holiday.jpg"))
    assert _list(home.anna) == {"holiday.jpg": "no_text"}


def test_a_chat_file_is_not_listed_and_cannot_be_deleted_until_the_chat_is_gone(home):
    path = _upload(home, home.anna, "photo.jpg", "x")
    _chat_file(home, home.anna, path)
    _read(home, home.anna, path)
    assert _list(home.anna) == {}
    entry_id = home.pg.fetch_one("SELECT id FROM unread_files WHERE user_id = %s", (home.anna,))[
        "id"
    ]
    with pytest.raises(unread_files.UnreadFileError) as refused:
        unread_files.delete_upload(home.anna, entry_id)
    assert (refused.value.status_code, refused.value.code) == (409, "used_in_chat")
    assert os.path.exists(path)
    home.pg.execute("DELETE FROM chat_attachments WHERE user_id = %s", (home.anna,))
    assert _list(home.anna) == {"photo.jpg": "no_text"}


def test_deleting_an_own_upload(home):
    path = _upload(home, home.anna, "empty.txt")
    _read(home, home.anna, path)
    entry = _entry(home.anna, "empty.txt")
    with pytest.raises(unread_files.UnreadFileError) as other:
        unread_files.delete_upload(home.ben, entry.id)
    assert other.value.status_code == 404
    unread_files.delete_upload(home.anna, entry.id)
    assert not os.path.exists(path)
    assert _stored(home, home.anna) == set()


def test_deleting_a_held_back_upload_forgets_its_names(home, monkeypatch):
    from services.entities import ExtractedEntity

    from services import document_purge

    _block_attacks(monkeypatch)
    monkeypatch.setattr(
        "services.entities.extract_entities",
        lambda *a, **k: [ExtractedEntity(name="Ada Lovelace", entity_type="PERSON")],
    )
    path = _upload(home, home.anna, "attack.txt", ATTACK)
    _read(home, home.anna, path)

    def names() -> list:
        return home.pg.fetch_all("SELECT name FROM entities WHERE user_id = %s", (home.anna,))

    assert _list(home.anna) == {"attack.txt": "blocked"} and names()
    entry = _entry(home.anna, "attack.txt")
    with monkeypatch.context() as graph:  # the graph is down: nothing is lost, try again
        graph.setattr(document_purge, "_run_graph_arm", lambda *a, **k: (False, ["down"]))
        with pytest.raises(unread_files.UnreadFileError) as refused:
            unread_files.delete_upload(home.anna, entry.id)
        assert refused.value.status_code == 500
        assert os.path.exists(path) and _list(home.anna) == {"attack.txt": "blocked"}
    unread_files.delete_upload(home.anna, entry.id)
    assert names() == [] and not os.path.exists(path)
    assert not home.pg.fetch_all(
        "SELECT 1 AS x FROM entity_relations WHERE user_id = %s", (home.anna,)
    )


def test_a_document_deleted_while_it_is_read_again_is_not_called_not_read(home, monkeypatch):
    monkeypatch.setenv("INGEST_PATHS_OWNER_USER_ID", home.anna)
    path = home.write("a.txt", "one two three")
    ingest.ingest_file(str(path), user_id=home.anna)
    doc = home.doc_id(home.anna, "a.txt")
    _block_attacks(monkeypatch)
    path.write_text(ATTACK)
    real = ingest._ingest_chunked_text

    def delete_meanwhile(**kw):
        purge_document(user_id=home.anna, document_id=doc)
        return real(**kw)

    monkeypatch.setattr(ingest, "_ingest_chunked_text", delete_meanwhile)
    ingest.ingest_file(str(path), user_id=home.anna)
    assert path.exists() and _list(home.anna) == {}


def test_delete_is_refused_outside_the_uploads_and_for_a_document(home):
    outside = home.write("keep.txt", "")
    unread_files.note(home.anna, str(outside), "no_text")
    inside = _upload(home, home.anna, "later.txt", "now with text")
    unread_files.note(home.anna, inside, "no_text")
    home.pg.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id) "
        "VALUES (%s, 'h', '.txt', 1, %s)",
        (inside, home.anna),
    )
    codes = {}
    for row in home.pg.fetch_all(
        "SELECT id, file_path FROM unread_files WHERE user_id = %s", (home.anna,)
    ):
        with pytest.raises(unread_files.UnreadFileError) as refused:
            unread_files.delete_upload(home.anna, row["id"])
        codes[row["file_path"]] = refused.value.code
    assert codes == {str(outside): "not_an_upload", inside: "is_a_document"}
    assert outside.exists() and os.path.exists(inside)


def test_a_file_that_cannot_be_deleted_keeps_its_entry(home, monkeypatch):
    path = _upload(home, home.anna, "empty.txt")
    _read(home, home.anna, path)
    entry = _entry(home.anna, "empty.txt")
    monkeypatch.setattr("services.chat_attachments.unlink_member_files", lambda *a: 0)
    with pytest.raises(unread_files.UnreadFileError) as refused:
        unread_files.delete_upload(home.anna, entry.id)
    assert refused.value.status_code == 500
    assert _list(home.anna) == {"empty.txt": "no_text"}


def test_a_note_that_fails_does_not_stop_a_read(home, monkeypatch):
    real = home.pg.execute

    def execute(query, params=None):
        if "unread_files" in query:
            return real("SELECT 1 FROM no_such_table")
        return real(query, params)

    # Undone before the fixture cleans up with the same store.
    with monkeypatch.context() as broken:
        broken.setattr(home.pg, "execute", execute)
        path = home.write("ok.txt", "some words")
        assert ingest.ingest_file(str(path), user_id=home.anna).chunk_count == 1
        assert home.doc_id(home.anna, "ok.txt")
        empty = home.write("empty.txt", "")
        assert ingest.ingest_file(str(empty), user_id=home.anna).no_text


def test_a_delete_whose_note_fails_takes_nothing_away(home, monkeypatch):
    path = _upload(home, home.anna, "a.txt", "one two three")  # the purge may delete this file
    _read(home, home.anna, path)

    def documents() -> list[int]:
        rows = home.pg.fetch_all("SELECT id FROM file_index WHERE user_id = %s", (home.anna,))
        return [r["id"] for r in rows]

    (doc,) = documents()
    real = home.pg.execute

    def execute(query, params=None):
        if query.startswith("DELETE FROM unread_files"):
            return real("SELECT 1 FROM no_such_table")
        return real(query, params)

    # Undone before the fixture cleans up with the same store.
    with monkeypatch.context() as broken:
        broken.setattr(home.pg, "execute", execute)
        result = purge_document(user_id=home.anna, document_id=doc)
        assert not result.postgres_deleted
        assert documents() == [doc]
        assert list(home.found(home.anna).values()) == ["one two three"]
        assert os.path.exists(path)


# ── library folders ──────────────────────────────────────────────────────────


def test_library_files_are_their_owners_and_private_names_stay_private(home, monkeypatch):
    monkeypatch.setenv("LUMOGIS_INBOX_MAX_FILE_MB", "1")
    home.write("Taxes/empty.txt", "")
    home.write("Taxes/big.txt", "x" * (2 * 1024 * 1024))
    home.write("Taxes/bad.boom", "x")
    home.write("Taxes/photo.jpg", "")
    home.save()
    for _ in range(3):
        home.sync()
    assert _list(home.anna) == {
        "empty.txt": "no_text",
        "big.txt": "too_large",
        "bad.boom": "unreadable",
    }
    entry = _entry(home.anna, "big.txt")
    assert (entry.area, entry.folder, entry.can_delete) == ("library", "Taxes", False)
    assert _list(home.ben) == {} and _list(home.dora) == {}

    home.save(home.dora, only_me=["Taxes"])
    assert _list(home.anna) == {}
    for _ in range(3):
        home.sync()
    assert _list(home.dora) == {
        "empty.txt": "no_text",
        "big.txt": "too_large",
        "bad.boom": "unreadable",
    }


def test_a_new_library_owner_ends_the_old_ones_view(home):
    path = home.write("empty.txt", "")
    home.save()
    home.sync()
    assert _list(home.anna) == {"empty.txt": "no_text"}
    home.pg.execute("UPDATE library_spaces SET owner_user_id = %s", (home.dora,))
    assert _list(home.anna) == {}
    assert path.exists()


def test_while_the_family_folder_is_undecided_only_the_library_owner_sees(home, monkeypatch):
    monkeypatch.setenv("INGEST_PATHS_OWNER_USER_ID", home.anna)
    path = home.write("empty.txt", "")
    unread_files.note(home.anna, str(path), "no_text")
    unread_files.note(home.ben, str(path), "no_text")
    assert _list(home.anna) == {"empty.txt": "no_text"}
    assert _list(home.ben) == {}


def test_without_a_configured_owner_the_admin_who_rescanned_sees_their_files(home):
    path = home.write("empty.txt", "")
    unread_files.note(home.anna, str(path), "no_text")
    assert _list(home.anna) == {"empty.txt": "no_text"}
    assert _list(home.dora) == {}


def test_a_file_the_folder_watcher_finds_too_large_is_listed(home, monkeypatch):
    monkeypatch.setenv("INGEST_PATHS_OWNER_USER_ID", home.anna)
    monkeypatch.setenv("LUMOGIS_INBOX_MAX_FILE_MB", "1")
    for name in ("big.txt", "film.unknown"):
        path = home.write(name, "x" * (2 * 1024 * 1024))
        home.do_job(home.anna, "ingest_watch_file", {"path": str(path)})
    assert _list(home.anna) == {"big.txt": "too_large"}


def test_a_file_that_is_gone_is_hidden_until_it_is_back(home, monkeypatch):
    monkeypatch.setenv("INGEST_PATHS_OWNER_USER_ID", home.anna)
    path = home.write("empty.txt", "")
    unread_files.note(home.anna, str(path), "no_text")
    path.rename(path.with_suffix(".away"))
    assert _list(home.anna) == {}
    path.with_suffix(".away").rename(path)
    assert _list(home.anna) == {"empty.txt": "no_text"}


# ── inbox ────────────────────────────────────────────────────────────────────


@pytest.fixture
def inbox(home, monkeypatch):
    folder = home.workspace / "inbox"
    folder.mkdir()
    monkeypatch.setenv("INBOX_OWNER_USER_ID", home.anna)
    monkeypatch.setenv("LUMOGIS_INBOX_PATH", str(folder))
    monkeypatch.setenv("LUMOGIS_INBOX_MAX_FILE_MB", "1")
    return folder


def _from_inbox(home, inbox: Path, name: str, text: str) -> Path:
    path = inbox / name
    path.write_text(text)
    ingest._ingest_file_safe(path, user_id=home.anna, containment_root=inbox, source="watcher")
    return path


def test_inbox_files_and_a_quarantined_one_under_its_new_place(home, inbox, monkeypatch):
    _from_inbox(home, inbox, "big.txt", "x" * (2 * 1024 * 1024))
    unread_files.note(home.anna, str(inbox / "bad.boom"), "no_text")  # an older note
    monkeypatch.setattr(inbox_look, "failed_too_often", lambda *a: True)
    old = _from_inbox(home, inbox, "bad.boom", "x")
    assert not old.exists()
    assert _list(home.anna) == {"big.txt": "too_large", "bad.boom": "unreadable"}
    assert _entry(home.anna, "bad.boom").area == "quarantine"
    assert str(old) not in {
        r["file_path"] for r in home.pg.fetch_all("SELECT file_path FROM unread_files")
    }
    # Another inbox owner: the old one sees no inbox names any more.
    monkeypatch.setenv("INBOX_OWNER_USER_ID", home.dora)
    assert _list(home.anna) == {}


def test_a_deleted_inbox_document_without_text_does_not_come_back(home, inbox):
    path = _from_inbox(home, inbox, "doc.txt", "words")
    path.write_text("")
    ingest.ingest_file(str(path), user_id=home.anna)
    row = home.pg.fetch_one("SELECT id FROM file_index WHERE file_path = %s", (str(path),))
    assert purge_document(user_id=home.anna, document_id=row["id"], keep_file=True).postgres_deleted
    assert path.exists()
    assert _list(home.anna) == {}


def test_a_document_deleted_while_it_is_read_leaves_no_note(home, inbox, monkeypatch):
    path = _from_inbox(home, inbox, "gone.txt", "words")
    path.write_text("other words")
    row = home.pg.fetch_one("SELECT id FROM file_index WHERE file_path = %s", (str(path),))

    def deleted_meanwhile(file_path, *, user_id, **_):
        purge_document(user_id=user_id, document_id=row["id"], keep_file=True)
        unread_files.note(user_id, file_path, "blocked")

    monkeypatch.setattr(ingest, "_ingest_file_safe", deleted_meanwhile)
    assert inbox_look._read(str(path), user_id=home.anna, source="inbox_poll") == ("done", True)
    assert _stored(home, home.anna) == set()


# ── uploads from before ──────────────────────────────────────────────────────


def test_the_migration_lists_old_uploads_without_a_document(home):
    def job(name: str, status: str, said: str | None, who: str | None = None) -> str:
        path = _upload(home, who or home.anna, name, "x")
        home.pg.execute(
            "INSERT INTO user_batch_jobs (user_id, kind, payload, status, progress_message, "
            "finished_at) VALUES (%s, 'ingest_upload', "
            "jsonb_build_object('stored_path', %s::text), "
            "%s, %s, '2026-03-02T10:00:00Z')",
            (who or home.anna, path, status, said),
        )
        return path

    job("textless.pdf", "done", "No text could be read, so it isn't in your Library")
    job("dead.pdf", "dead", "boom")
    job("waiting.pdf", "pending", None)
    indexed = job("indexed.pdf", "done", None)
    deleted = job("deleted.pdf", "done", None)
    home.pg.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, user_id) "
        "VALUES (%s, 'h', '.pdf', %s)",
        (indexed, home.anna),
    )
    home.pg.execute(
        "INSERT INTO purged_documents (user_id, document_id, file_path, chunk_count) "
        "VALUES (%s, 987654, %s, 0)",
        (home.anna, deleted),
    )
    home.pg.execute(
        "INSERT INTO user_batch_jobs (user_id, kind, payload, status) "
        "VALUES ('gone-' || %s, 'ingest_upload', '{\"stored_path\": \"/x\"}', 'done')",
        (home.anna,),
    )
    conn = psycopg2.connect(home.dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(MIGRATION.read_text())
    conn.close()
    assert _list(home.anna) == {"textless.pdf": "no_text", "dead.pdf": "unreadable"}
    assert _entry(home.anna, "dead.pdf").noted_at.date().isoformat() == "2026-03-02"
    assert not home.pg.fetch_all(
        "SELECT 1 AS x FROM unread_files WHERE user_id = %s", ("gone-" + home.anna,)
    )
    home.pg.execute("DELETE FROM user_batch_jobs WHERE user_id = %s", ("gone-" + home.anna,))
