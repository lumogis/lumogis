# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The export holds the member's original files and a README (LUM-188), on a real Postgres."""
# ruff: noqa: F811 - pytest fixtures are imported by name and requested by name

from __future__ import annotations

import io
import json
import os
import uuid
import zipfile
from pathlib import Path

import pytest
from tests.integration.test_account_state_cascade_live import auth_env  # noqa: F401
from tests.integration.test_account_state_cascade_live import cast  # noqa: F401
from tests.integration.test_account_state_cascade_live import live_postgres  # noqa: F401
from tests.integration.test_user_erasure_live import stores  # noqa: F401

import config
from services import chat_attachments
from services import document_purge
from services import user_export


def _library_file(ms, stores, uid: str, name: str, body: str | None, *, folder: str = "") -> str:
    stored_name = name if folder else f"{uuid.uuid4().hex}_{name}"
    path = stores.root / (folder or f"uploads/{uid}") / stored_name
    path.parent.mkdir(parents=True, exist_ok=True)
    if body is not None:
        path.write_text(body)
    ms.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, user_id) "
        "VALUES (%s, 'h', 'txt', %s)",
        (str(path), uid),
    )
    return str(path)


def _chat_file(ms, uid: str, path: str, name: str) -> None:
    ms.execute(
        "INSERT INTO chat_attachments (id, user_id, stored_path, original_filename, "
        "stored_suffix, mime_type, kind, size_bytes) "
        "VALUES (%s, %s, %s, %s, '.txt', 'text/plain', 'document', 1)",
        (str(uuid.uuid4()), uid, path, name),
    )


@pytest.fixture
def export(cast, live_postgres, stores):
    def run(uid: str) -> tuple[zipfile.ZipFile, dict]:
        data, _name = user_export.export_user(uid)
        zf = zipfile.ZipFile(io.BytesIO(data))
        assert user_export._validate_zip_entry_names(zf.namelist()) == []
        manifest = user_export._parse_manifest(zf)
        assert user_export._validate_manifest(manifest) == []
        assert {s["name"] for s in manifest.sections} <= set(zf.namelist())
        return zf, json.loads(zf.read("manifest.json"))

    return run


def _originals(zf: zipfile.ZipFile) -> dict[str, str]:
    index = json.loads(zf.read("documents/files/index.json"))
    return {e["name"]: zf.read(e["zip_entry"]).decode() for e in index}


def test_original_files_are_in_the_export(cast, live_postgres, stores, export):
    ms = live_postgres
    uid, _ = cast.user("member")
    other, _ = cast.user("other")
    lease = _library_file(ms, stores, uid, "lease 2026.txt", "the lease")
    _chat_file(ms, uid, lease, "lease 2026.txt")  # filed in Library: one file, not two
    photo = stores.root / "uploads" / uid / "p_photo.txt"
    photo.write_text("a photo")
    _chat_file(ms, uid, str(photo), "../../photo..txt")
    _library_file(ms, stores, other, "theirs.txt", "not yours")

    zf, manifest = export(uid)

    assert _originals(zf) == {"lease 2026.txt": "the lease", "../../photo..txt": "a photo"}
    assert manifest["document_files"] == {"included_files": 2, "omissions": []}
    readme = zf.read("README.txt").decode()
    assert "documents/files/" in readme and "not in this ZIP" not in readme
    words = " ".join(readme.split())
    assert "Files attached to a mail you haven't sent yet are not included." in words
    assert "The knowledge graph's own copy, if Lumogis could read it here." in words
    assert (
        "Its entries, and the notes and documents its links come from, are in postgres/ "
        "(entities.json, entity_relations.json, entity_edges.json)." in words
    )


def test_files_left_out_are_named_with_the_reason(cast, live_postgres, stores, export, monkeypatch):
    ms = live_postgres
    uid, _ = cast.user("member")
    _library_file(ms, stores, uid, "gone.txt", None)
    _library_file(ms, stores, uid, "watched.txt", "household", folder="inbox")
    _library_file(ms, stores, uid, "huge.txt", "x" * 101)
    _library_file(ms, stores, uid, "fine.txt", "ok")
    monkeypatch.setattr(user_export, "_MAX_PER_ENTRY_BYTES", 100)

    zf, manifest = export(uid)

    assert _originals(zf) == {"fine.txt": "ok"}
    assert {o["name"]: o["reason"] for o in manifest["document_files"]["omissions"]} == {
        "gone.txt": "missing_on_disk",
        "watched.txt": "not_stored_by_lumogis",
        "huge.txt": "too_large",
    }
    assert "huge.txt: too big for this ZIP" in zf.read("README.txt").decode()


def test_a_full_archive_leaves_files_out_instead_of_failing(
    cast, live_postgres, stores, export, monkeypatch
):
    ms = live_postgres
    uid, _ = cast.user("member")
    _library_file(ms, stores, uid, "a.txt", "a")
    monkeypatch.setattr(user_export, "_ZIP_RESERVE_BYTES", user_export._MAX_ARCHIVE_BYTES)

    zf, manifest = export(uid)

    assert _originals(zf) == {}
    assert manifest["document_files"]["omissions"][0]["reason"] == "archive_full"


# ── Files uploaded before sign-in existed stay in ``uploads/default/`` (LUM-31) ──


def test_files_from_before_sign_in_are_exported_and_deleted_by_their_owner(
    cast, live_postgres, stores, export
):
    ms = live_postgres
    uid, _ = cast.user("member")
    old = _library_file(ms, stores, uid, "passport.txt", "mine", folder="uploads/default")
    attached = stores.root / "uploads" / "default" / "p_photo.txt"
    attached.write_text("a photo")
    _chat_file(ms, uid, str(attached), "photo.txt")

    zf, manifest = export(uid)
    assert _originals(zf) == {"passport.txt": "mine", "photo.txt": "a photo"}
    assert manifest["document_files"]["omissions"] == []

    document = ms.fetch_one("SELECT id FROM file_index WHERE file_path = %s", (old,))
    assert document_purge.purge_document(user_id=uid, document_id=document["id"]).partial is False
    assert not Path(old).exists() and attached.exists()


def test_another_account_cannot_export_or_delete_a_file_from_before_sign_in(
    cast, live_postgres, stores, export
):
    ms = live_postgres
    owner, _ = cast.user("owner")
    other, _ = cast.user("other")
    old = _library_file(ms, stores, owner, "passport.txt", "theirs", folder="uploads/default")

    assert chat_attachments.unlink_member_files(other, [old]) == 0
    # A row of their own naming the same file (an imported archive could) gives no right.
    _chat_file(ms, other, old, "passport.txt")
    zf, manifest = export(other)
    assert _originals(zf) == {}
    assert manifest["document_files"]["omissions"][0]["reason"] == "not_stored_by_lumogis"
    assert chat_attachments.unlink_member_files(other, [old]) == 0
    assert Path(old).read_text() == "theirs"


# ── Every file in the member's folder is in the ZIP or named (an upload can have no row) ──


def test_an_upload_that_never_got_a_document_is_exported(cast, live_postgres, stores, export):
    """A scan without text, an upload that still waits and one whose reading failed."""
    uid, _ = cast.user("member")
    other, _ = cast.user("other")
    for owner, body in ((uid, "a scan"), (other, "not yours")):
        folder = stores.root / "uploads" / owner
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{uuid.uuid4().hex}_scan.pdf").write_text(body)

    zf, manifest = export(uid)

    assert _originals(zf) == {"scan.pdf": "a scan"}
    assert manifest["document_files"] == {"included_files": 1, "omissions": []}


def _on_disk(stores, rel: str, body: str) -> Path:
    path = stores.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


def _upload(stores, uid: str, name: str, body: str) -> Path:
    return _on_disk(stores, f"uploads/{uid}/{uuid.uuid4().hex}_{name}", body)


def _photo(ms, uid: str, key: str, *, capture: str | None = None) -> str:
    """An attachment row on ``capture``, or on a new note."""
    if capture is None:
        capture = str(uuid.uuid4())
        ms.execute(
            "INSERT INTO captures (id, user_id, capture_type, text) VALUES (%s, %s, 'photo', 'x')",
            (capture, uid),
        )
    ms.execute(
        "INSERT INTO capture_attachments (id, capture_id, user_id, attachment_type, "
        "storage_key, mime_type, size_bytes) "
        "VALUES (%s, %s, %s, 'image', %s, 'image/jpeg', 1)",
        (str(uuid.uuid4()), capture, uid, key),
    )
    return capture


def _everything(zf: zipfile.ZipFile) -> bytes:
    return b"".join(zf.read(n) for n in zf.namelist())


def test_a_photo_without_text_goes_through_upload_reading_and_export(
    cast, live_postgres, stores, export, monkeypatch
):
    from services import ingest

    uid, _ = cast.user("member")
    path = _upload(stores, uid, "scan.txt", "   \n  ")
    monkeypatch.setattr(config, "get_embedder", lambda: None)

    assert ingest.ingest_file(str(path), user_id=uid).chunk_count == 0
    rows = live_postgres.fetch_all("SELECT 1 FROM file_index WHERE user_id = %s", (uid,))
    assert rows == []

    zf, _ = export(uid)
    assert _originals(zf) == {"scan.txt": "   \n  "}


def test_an_upload_without_a_document_that_does_not_fit_is_named(
    cast, live_postgres, stores, export, monkeypatch
):
    uid, _ = cast.user("member")
    _upload(stores, uid, "film.mp4", "x" * 101)
    monkeypatch.setattr(user_export, "_MAX_PER_ENTRY_BYTES", 100)

    zf, manifest = export(uid)

    assert _originals(zf) == {}
    assert [(o["name"], o["reason"]) for o in manifest["document_files"]["omissions"]] == [
        ("film.mp4", "too_large")
    ]
    assert "film.mp4: too big for this ZIP" in zf.read("README.txt").decode()


def test_a_file_an_admin_moved_aside_is_exported(cast, live_postgres, stores, export):
    from services.integrity import actions

    uid, _ = cast.user("member")
    other, _ = cast.user("other")
    for owner, body in ((uid, "set aside"), (other, "not yours")):
        path = _upload(stores, owner, "scan.pdf", body)
        actions._move_aside({"area": "uploads", "path": str(path), "user_id": owner})
        assert not path.exists()

    zf, manifest = export(uid)

    assert _originals(zf) == {"scan.pdf": "set aside"}
    assert manifest["document_files"]["omissions"] == []
    assert b"not yours" not in _everything(zf)


def test_a_photo_of_a_note_without_a_row_is_exported_and_one_with_a_row_is_there_once(
    cast, live_postgres, stores, export
):
    uid, _ = cast.user("member")
    _on_disk(stores, f"captures/{uid}/filed.jpg", "filed")
    _on_disk(stores, f"captures/{uid}/loose.jpg", "loose")
    _photo(live_postgres, uid, f"{uid}/filed.jpg")

    zf, _ = export(uid)

    assert zf.read(f"captures/media/{uid}/filed.jpg") == b"filed"
    assert _originals(zf) == {"loose.jpg": "loose"}


def test_a_file_dated_before_1980_does_not_fail_the_export(cast, live_postgres, stores, export):
    """A ZIP cannot hold such a date; a wrong server clock or a restore can leave one."""
    uid, _ = cast.user("member")
    os.utime(_upload(stores, uid, "old.txt", "old"), (0, 0))

    zf, manifest = export(uid)

    assert _originals(zf) == {"old.txt": "old"}
    assert manifest["document_files"]["omissions"] == []


def test_a_link_out_of_the_folder_is_named_and_not_copied(cast, live_postgres, stores, export):
    uid, _ = cast.user("member")
    other, _ = cast.user("other")
    theirs = _upload(stores, other, "theirs.txt", "not yours")
    link = stores.root / "uploads" / uid / "link.txt"
    link.parent.mkdir(parents=True)
    link.symlink_to(theirs)

    zf, manifest = export(uid)

    assert [(o["name"], o["reason"]) for o in manifest["document_files"]["omissions"]] == [
        ("link.txt", "not_stored_by_lumogis")
    ]
    assert b"not yours" not in _everything(zf)


def test_a_stored_file_is_there_once_when_the_uploads_path_is_a_link(
    cast, live_postgres, stores, export
):
    uid, _ = cast.user("member")
    real = _upload(stores, uid, "lease.txt", "the lease")
    alias = stores.root / "alias"
    alias.symlink_to(stores.root / "uploads")
    live_postgres.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, user_id) "
        "VALUES (%s, 'h', 'txt', %s)",
        (str(alias / uid / real.name), uid),
    )

    zf, manifest = export(uid)

    assert manifest["document_files"] == {"included_files": 1, "omissions": []}


def _with_scroll(stores, monkeypatch) -> None:
    """The in-memory vector store cannot be read out, which every export here would name."""
    monkeypatch.setattr(stores.vectors, "scroll_collection", lambda *_a, **_k: [], raising=False)


def test_a_part_that_could_not_be_read_is_named(cast, live_postgres, stores, export, monkeypatch):
    ms = live_postgres
    uid, _ = cast.user("member")
    attached = _upload(stores, uid, "chat.txt", "attached")
    _chat_file(ms, uid, str(attached), "chat.txt")
    _with_scroll(stores, monkeypatch)

    zf, manifest = export(uid)
    assert manifest["warnings"] == []
    assert "Parts that could not be read" not in zf.read("README.txt").decode()

    fetch_all = ms.fetch_all

    def failing(query, params=()):
        if "FROM chat_attachments" in query or "FROM notes " in query:
            raise ConnectionError("SELECT secret detail")
        return fetch_all(query, params)

    monkeypatch.setattr(ms, "fetch_all", failing)

    zf, manifest = export(uid)

    assert _originals(zf) == {"chat.txt": "attached"}
    assert {"documents:files:ConnectionError", "postgres:notes:ConnectionError"} <= set(
        manifest["warnings"]
    )
    readme = zf.read("README.txt").decode()
    assert "  postgres/notes\n" in readme and "  documents/files\n" in readme
    assert "ConnectionError" not in readme and "SELECT" not in readme


def test_an_upload_folder_that_cannot_be_listed_is_named(
    cast, live_postgres, stores, export, monkeypatch
):
    uid, _ = cast.user("member")
    _with_scroll(stores, monkeypatch)
    _on_disk(stores, "integrity-removed/.DS_Store", "stray")

    zf, manifest = export(uid)  # no folder of their own yet
    assert manifest["warnings"] == []

    _upload(stores, uid, "scan.pdf", "a scan")
    folder = stores.root / "uploads" / uid
    scandir = os.scandir

    def refused(path="."):
        if Path(path) == folder:
            raise PermissionError(13, "refused", str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", refused)

    zf, manifest = export(uid)

    assert manifest["warnings"] == ["documents:files:PermissionError"]
    assert "  documents/files\n" in zf.read("README.txt").decode()


def test_a_data_check_folder_that_cannot_be_listed_leaves_the_uploads_in(
    cast, live_postgres, stores, export, monkeypatch
):
    uid, _ = cast.user("member")
    _with_scroll(stores, monkeypatch)
    _upload(stores, uid, "scan.pdf", "a scan")
    _on_disk(stores, f"captures/{uid}/loose.jpg", "loose")  # a note file without a row
    aside = stores.root / "integrity-removed"
    aside.mkdir()
    iterdir = Path.iterdir

    def refused(path):
        if path == aside:
            raise PermissionError(13, "refused", str(path))
        return iterdir(path)

    monkeypatch.setattr(Path, "iterdir", refused)

    zf, manifest = export(uid)

    assert _originals(zf) == {"scan.pdf": "a scan", "loose.jpg": "loose"}
    assert manifest["warnings"] == ["documents:files:PermissionError"]


def test_a_photo_of_a_note_that_is_missing_is_named_in_the_readme(
    cast, live_postgres, stores, export
):
    uid, _ = cast.user("member")
    _photo(live_postgres, uid, f"{uid}/lost.jpg")

    zf, _ = export(uid)

    readme = zf.read("README.txt").decode()
    assert f"captures/media/{uid}/lost.jpg: the file was no longer there" in readme


# ── Photos and recordings of notes never fail the download (LUM-1157) ──


def _media(stores, ms, uid: str, name: str, body: bytes, *, capture: str | None = None) -> str:
    """A note file on disk with its row; returns the storage key."""
    path = stores.root / "captures" / uid / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    _photo(ms, uid, f"{uid}/{name}", capture=capture)
    return f"{uid}/{name}"


def _media_in_zip(zf: zipfile.ZipFile, manifest: dict) -> list[str]:
    """The storage keys in the ZIP; the index and both counts have to say the same."""
    prefix = "captures/media/"
    in_zip = sorted(
        n.removeprefix(prefix)
        for n in zf.namelist()
        if n.startswith(prefix) and n != f"{prefix}index.json"
    )
    index = json.loads(zf.read(f"{prefix}index.json"))
    assert sorted(e["storage_key"] for e in index) == in_zip
    assert all(e["size_bytes"] == zf.getinfo(e["zip_entry"]).file_size for e in index)
    [section] = [s for s in manifest["sections"] if s["name"] == f"{prefix}index.json"]
    assert section["row_count"] == manifest["capture_media"]["included_files"] == len(in_zip)
    return in_zip


def _media_left_out(manifest: dict) -> dict[str, str]:
    return {o["storage_key"]: o["reason"] for o in manifest["capture_media"]["omissions"]}


def test_too_many_photos_are_left_out_and_named_instead_of_failing(
    cast, live_postgres, stores, export, monkeypatch
):
    uid, _ = cast.user("member")
    size = 1024 * 1024
    big = [_media(stores, live_postgres, uid, f"{n}.jpg", os.urandom(size)) for n in range(4)]
    tiny = _media(stores, live_postgres, uid, "tiny.jpg", b"tiny")
    monkeypatch.setattr(user_export, "_ZIP_RESERVE_BYTES", size // 2)
    monkeypatch.setattr(user_export, "_MAX_ARCHIVE_BYTES", 3 * size)

    zf, manifest = export(uid)

    in_zip = _media_in_zip(zf, manifest)
    assert tiny in in_zip and len(set(in_zip) & set(big)) == 2
    left_out = sorted(set(big) - set(in_zip))
    assert _media_left_out(manifest) == dict.fromkeys(left_out, "archive_full")
    readme = zf.read("README.txt").decode()
    for key in left_out:
        assert f"captures/media/{key}: the ZIP was full" in readme
    assert _originals(zf) == {}
    audit = live_postgres.fetch_one(
        "SELECT result_summary FROM audit_log WHERE user_id = %s AND action_name = %s",
        (uid, "__user_export__.completed"),
    )
    summary = audit["result_summary"]
    summary = json.loads(summary) if isinstance(summary, str) else summary
    assert summary["capture_media_left_out"] == 2


@pytest.mark.parametrize(
    ("method", "reason"), [("read_bytes", "read_failed"), ("stat", "stat_failed")]
)
def test_a_photo_that_cannot_be_read_does_not_fail_the_export(
    cast, live_postgres, stores, export, monkeypatch, method, reason
):
    uid, _ = cast.user("member")
    bad = _media(stores, live_postgres, uid, "bad.jpg", b"bad")
    good = _media(stores, live_postgres, uid, "good.jpg", b"good")
    broken = stores.root / "captures" / bad
    real = getattr(Path, method)

    def refused(path, *args, **kwargs):  # permissions would not stop root
        if path == broken:
            raise PermissionError(13, "refused", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, method, refused)

    zf, manifest = export(uid)

    assert _media_in_zip(zf, manifest) == [good]
    assert zf.read(f"captures/media/{good}") == b"good"
    assert _media_left_out(manifest) == {bad: reason}
    assert f"captures/media/{bad}: it could not be read" in zf.read("README.txt").decode()
    assert _originals(zf) == {}


def test_a_photo_still_being_written_is_named(cast, live_postgres, stores, export, monkeypatch):
    uid, _ = cast.user("member")
    grows = _media(stores, live_postgres, uid, "grows.jpg", b"half")
    path = stores.root / "captures" / grows
    read_bytes = Path.read_bytes
    monkeypatch.setattr(
        Path, "read_bytes", lambda p: b"half and the rest" if p == path else read_bytes(p)
    )

    zf, manifest = export(uid)

    assert _media_in_zip(zf, manifest) == []
    assert _media_left_out(manifest) == {grows: "read_failed"}


def test_note_files_that_are_no_files_are_named(cast, live_postgres, stores, export):
    uid, _ = cast.user("member")
    good = _media(stores, live_postgres, uid, "good.txt", b"good " * 1000)
    folder = stores.root / "captures" / uid
    (folder / "loop.jpg").symlink_to(folder / "loop.jpg")
    os.mkfifo(folder / "pipe.jpg")  # opening it would wait for ever
    for name in ("loop.jpg", "pipe.jpg"):
        _photo(live_postgres, uid, f"{uid}/{name}")

    zf, manifest = export(uid)

    assert _media_in_zip(zf, manifest) == [good]
    entry = zf.getinfo(f"captures/media/{good}")
    assert entry.compress_size < entry.file_size
    left_out = _media_left_out(manifest)
    # Newer Python versions follow the link only when the file is looked at.
    assert left_out.pop(f"{uid}/loop.jpg") in ("bad_storage_key", "stat_failed")
    assert left_out == {f"{uid}/pipe.jpg": "missing_on_disk"}


def test_a_photo_that_disappears_while_the_zip_is_made_is_named(
    cast, live_postgres, stores, export, monkeypatch
):
    uid, _ = cast.user("member")
    gone = _media(stores, live_postgres, uid, "gone.jpg", b"gone")
    plan = user_export._plan_capture_media_export

    def then_delete(*args, **kwargs):
        planned = plan(*args, **kwargs)
        (stores.root / "captures" / gone).unlink()
        return planned

    monkeypatch.setattr(user_export, "_plan_capture_media_export", then_delete)

    zf, manifest = export(uid)

    assert _media_in_zip(zf, manifest) == []
    assert _media_left_out(manifest) == {gone: "missing_on_disk"}
    assert f"captures/media/{gone}: the file was no longer there" in zf.read("README.txt").decode()


def test_an_export_with_a_photo_left_out_can_be_imported(cast, live_postgres, stores, monkeypatch):
    ms = live_postgres
    uid, _ = cast.user("member")
    capture = str(uuid.uuid4())
    ms.execute(
        "INSERT INTO captures (id, user_id, capture_type, text) VALUES (%s, %s, 'photo', 'x')",
        (capture, uid),
    )
    _media(stores, ms, uid, "kept.jpg", b"kept", capture=capture)
    _media(stores, ms, uid, "lost.jpg", b"lost", capture=capture)
    broken = stores.root / "captures" / uid / "lost.jpg"
    read_bytes = Path.read_bytes

    def refused(path):
        if path == broken:
            raise PermissionError(13, "refused", str(path))
        return read_bytes(path)

    with monkeypatch.context() as m:
        m.setattr(Path, "read_bytes", refused)
        _data, filename = user_export.export_user(uid)
    # Rows that are still there would be skipped as duplicates.
    ms.execute("DELETE FROM capture_attachments WHERE user_id = %s", (uid,))
    ms.execute("DELETE FROM captures WHERE user_id = %s", (uid,))
    monkeypatch.setattr(config, "get_embedder", lambda: None)

    receipt = user_export.import_user(
        user_export._USER_EXPORT_DIR / uid / filename,
        f"lum1157-{cast.suffix}@home.lan",
        "correct-horse-battery-1",
    )
    new = receipt.new_user_id
    cast.ids.append(new)
    try:
        rows = ms.fetch_all(
            "SELECT capture_id::text AS capture_id, storage_key FROM capture_attachments "
            "WHERE user_id = %s ORDER BY storage_key",
            (new,),
        )
        assert [(r["capture_id"], r["storage_key"]) for r in rows] == [
            (capture, f"{new}/kept.jpg"),
            (capture, f"{new}/lost.jpg"),
        ]
        assert (stores.root / "captures" / new / "kept.jpg").read_bytes() == b"kept"
        assert not (stores.root / "captures" / new / "lost.jpg").exists()
    finally:
        ms.execute("DELETE FROM capture_attachments WHERE user_id = %s", (new,))
        ms.execute("DELETE FROM captures WHERE user_id = %s", (new,))
