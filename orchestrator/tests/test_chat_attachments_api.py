# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — ``/api/v1/chat/attachments``: create, poll, delete, retry, on a real Postgres.

Two members (alice, bob) with auth on. The read worker is replaced by ``FakeExecutor``:
inline for the straight-line tests, queued where the order of a read against a retry or a
delete is the point. Skips (fails under ``LUMOGIS_REQUIRE_INTEGRATION_DB=1``) without Postgres.
"""

from __future__ import annotations

import errno
import io
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path

import psycopg2
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from tests._chat_attachments_db import fake_tesseract
from tests._chat_attachments_db import prepare_env
from tests._chat_attachments_db import scratch_attachments_db

import config
from services import chat_attachments as svc

URL = "/api/v1/chat/attachments"


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def executor(monkeypatch, tmp_path, store):
    return prepare_env(monkeypatch, tmp_path, store, inline=True)


@pytest.fixture
def api(monkeypatch, tmp_path, store, executor):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "chat-attachments-test-secret-do-not-use")
    import main

    # No lifespan (``with TestClient``): its shutdown closes the metadata store, which is the
    # module-scoped scratch store here, and nothing in these routes needs start-up state.
    return TestClient(main.app)


def _hdr(user: str) -> dict[str, str]:
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token(user, 'user')}"}


@pytest.fixture
def alice():
    return _hdr("alice")


@pytest.fixture
def bob():
    return _hdr("bob")


def _post(api, headers, name="a.txt", data=b"hello world", ctype="text/plain"):
    return api.post(URL, headers=headers, files={"file": (name, data, ctype)})


def _image_bytes(fmt="JPEG", size=(64, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, format=fmt)
    return buf.getvalue()


def _member_files(tmp_path: Path, user: str) -> list[Path]:
    folder = tmp_path / "uploads" / user
    return sorted(folder.iterdir()) if folder.exists() else []


def _row(store, attachment_id: str) -> dict:
    return store.fetch_one("SELECT * FROM chat_attachments WHERE id = %s::uuid", (attachment_id,))


# ── create ──────────────────────────────────────────────────────────────────────


def test_create_when_txt_then_202_reading_and_poll_gives_ready_with_text(api, alice):
    r = _post(api, alice, data=b"The warranty runs to 2028.")
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "reading"
    assert (body["filename"], body["kind"], body["size_bytes"]) == ("a.txt", "document", 26)
    got = api.get(f"{URL}/{body['attachment_id']}", headers=alice).json()
    assert got["status"] == "ready" and got["has_text"] is True and got["error"] is None


def test_create_when_filename_has_control_characters_then_stored_without_them(api, alice, tmp_path):
    # VERIFY-PLAN (LUM-1017): a NUL cannot go into Postgres TEXT or a file name; it was a 500.
    # Built by hand: httpx percent-encodes control characters in a multipart filename, but
    # a raw client can send the bytes as they are.
    body = (
        b"--b0undary\r\n"
        b'Content-Disposition: form-data; name="file"; filename="le\x00tt\x1fer.txt"\r\n'
        b"Content-Type: text/plain\r\n\r\n"
        b"Reply by 12 March.\r\n"
        b"--b0undary--\r\n"
    )
    r = api.post(
        URL,
        headers={**alice, "Content-Type": "multipart/form-data; boundary=b0undary"},
        content=body,
    )
    assert r.status_code == 202, r.text
    assert r.json()["filename"] == "letter.txt"
    stored = _member_files(tmp_path, "alice")
    assert len(stored) == 1 and stored[0].name.endswith("_letter.txt")


def test_create_when_jpeg_bytes_named_heic_then_stored_as_jpg_image(
    api, alice, tmp_path, monkeypatch
):
    fake_tesseract(monkeypatch)
    r = _post(api, alice, name="IMG_1.heic", data=_image_bytes("JPEG"), ctype="image/heic")
    assert r.status_code == 202
    body = r.json()
    assert body["kind"] == "image" and body["mime_type"] == "image/jpeg"
    files = _member_files(tmp_path, "alice")
    assert len(files) == 1 and files[0].name.endswith("_IMG_1.jpg")
    assert not [f for f in files if f.name.endswith("_upload")]  # the temp name is gone


def test_create_when_photo_has_no_text_then_ready_without_text(api, alice, monkeypatch):
    fake_tesseract(monkeypatch)
    body = _post(api, alice, name="p.png", data=_image_bytes("PNG"), ctype="image/png").json()
    got = api.get(f"{URL}/{body['attachment_id']}", headers=alice).json()
    assert got["status"] == "ready" and got["has_text"] is False


def test_create_when_unsupported_suffix_then_415_unsupported_type_and_no_file(api, alice, tmp_path):
    r = _post(api, alice, name="malware.exe", data=b"MZ", ctype="application/octet-stream")
    assert r.status_code == 415 and r.json()["detail"] == {"error": "unsupported_type"}
    assert _member_files(tmp_path, "alice") == []


def test_create_when_gif_then_415_unsupported_image_and_no_file(api, alice, tmp_path):
    r = _post(api, alice, name="a.gif", data=_image_bytes("GIF"), ctype="image/gif")
    assert r.status_code == 415 and r.json()["detail"] == {"error": "unsupported_image"}
    assert _member_files(tmp_path, "alice") == []


def test_create_when_text_bytes_named_jpg_then_415_unsupported_image(api, alice, tmp_path):
    r = _post(api, alice, name="a.jpg", data=b"not a picture", ctype="image/jpeg")
    assert r.status_code == 415 and r.json()["detail"] == {"error": "unsupported_image"}
    assert _member_files(tmp_path, "alice") == []


def test_create_when_photo_over_pixel_cap_then_413_image_too_large_and_no_file(
    api, alice, tmp_path
):
    r = _post(
        api, alice, name="big.png", data=_image_bytes("PNG", size=(10000, 5000)), ctype="image/png"
    )
    assert r.status_code == 413 and r.json()["detail"] == {"error": "image_too_large"}
    assert _member_files(tmp_path, "alice") == []


def test_create_when_photo_over_image_cap_then_413_file_too_large_and_no_file(
    api, alice, tmp_path, monkeypatch
):
    monkeypatch.setenv("LUMOGIS_CHAT_ATTACHMENT_MAX_IMAGE_MB", "1")
    noisy = Image.effect_noise((1400, 1400), 90).convert("RGB")
    buf = io.BytesIO()
    noisy.save(buf, format="PNG")
    assert len(buf.getvalue()) > 1024 * 1024
    r = _post(api, alice, name="big.png", data=buf.getvalue(), ctype="image/png")
    assert r.status_code == 413 and r.json()["detail"] == {"error": "file_too_large"}
    assert _member_files(tmp_path, "alice") == []


def test_create_when_document_over_library_cap_then_413_file_too_large(
    api, alice, tmp_path, monkeypatch
):
    monkeypatch.setattr(config, "get_inbox_max_file_bytes", lambda: 5)
    r = _post(api, alice, data=b"123456789")
    assert r.status_code == 413 and r.json()["detail"] == {"error": "file_too_large"}
    assert _member_files(tmp_path, "alice") == []


def test_create_when_zero_byte_file_then_422_file_required_and_no_file(api, alice, tmp_path):
    r = _post(api, alice, data=b"")
    assert r.status_code == 422 and r.json()["detail"] == {"error": "file_required"}
    assert _member_files(tmp_path, "alice") == []


def test_create_when_no_file_part_then_422_file_required(api, alice):
    r = api.post(URL, headers=alice, data={"x": "y"})
    assert r.status_code == 422 and r.json()["detail"] == {"error": "file_required"}


def test_create_when_not_signed_in_then_401(api):
    r = api.post(URL, files={"file": ("a.txt", b"hi", "text/plain")})
    assert r.status_code == 401


def test_create_when_20_pending_then_429_too_many_pending_on_the_21st(
    api, alice, tmp_path, monkeypatch, store, executor
):
    executor.inline = False  # rows stay "reading"
    for _ in range(svc.MAX_PENDING_PER_MEMBER):
        assert _post(api, alice).status_code == 202
    r = _post(api, alice)
    assert r.status_code == 429 and r.json()["detail"] == {"error": "too_many_pending"}
    assert len(_member_files(tmp_path, "alice")) == svc.MAX_PENDING_PER_MEMBER
    # another member is not affected
    assert _post(api, _hdr("bob")).status_code == 202


def test_create_when_pending_bytes_over_cap_then_429_and_no_file_left(
    api, alice, tmp_path, monkeypatch, executor
):
    executor.inline = False
    monkeypatch.setattr(svc, "MAX_PENDING_BYTES_PER_MEMBER", 1024 * 1024)
    assert _post(api, alice, data=b"a" * 600_000).status_code == 202
    r = _post(api, alice, data=b"b" * 600_000)
    assert r.status_code == 429 and r.json()["detail"] == {"error": "too_many_pending"}
    assert len(_member_files(tmp_path, "alice")) == 1


def test_create_when_pending_bytes_exceeded_only_after_streaming_then_429_and_file_removed(
    api, alice, tmp_path, monkeypatch, executor
):
    """The ``Content-Length`` pre-check cannot see a chunked upload; the post-stream check can."""
    executor.inline = False
    monkeypatch.setattr(svc, "MAX_PENDING_BYTES_PER_MEMBER", 1024 * 1024)
    assert _post(api, alice, data=b"a" * 600_000).status_code == 202
    # A request with no usable Content-Length: the route cannot pre-check, so the service must.
    import asyncio

    from starlette.datastructures import UploadFile

    upload = UploadFile(file=io.BytesIO(b"b" * 600_000), filename="b.txt")
    with pytest.raises(svc.TooManyPending):
        asyncio.run(svc.create(user_id="alice", file=upload, content_length=None))
    assert len(_member_files(tmp_path, "alice")) == 1


def test_create_when_disk_full_then_507_storage_full_and_no_file_left(
    api, alice, tmp_path, monkeypatch
):
    real_open = Path.open

    class _FullDisk:
        def __init__(self, fh):
            self._fh = fh

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._fh.close()
            return False

        def write(self, data):
            raise OSError(errno.ENOSPC, "No space left on device")

    def open_full(self, mode="r", *a, **k):
        fh = real_open(self, mode, *a, **k)
        return _FullDisk(fh) if "w" in mode else fh

    monkeypatch.setattr(Path, "open", open_full)
    r = _post(api, alice)
    monkeypatch.setattr(Path, "open", real_open)
    assert r.status_code == 507 and r.json()["detail"] == {"error": "storage_full"}
    assert _member_files(tmp_path, "alice") == []


def test_create_when_insert_fails_after_streaming_then_no_file_left(
    api, alice, tmp_path, monkeypatch, store
):
    real_fetch_one = store.fetch_one

    def failing(query, params=None):
        if "INSERT INTO chat_attachments" in query:
            raise psycopg2.OperationalError("connection to server was lost")
        return real_fetch_one(query, params)

    monkeypatch.setattr(store, "fetch_one", failing)
    r = _post(api, alice, name="p.png", data=_image_bytes("PNG"), ctype="image/png")
    assert r.status_code == 500 and r.json()["detail"] == {"error": "store_failed"}
    assert _member_files(tmp_path, "alice") == []
    monkeypatch.setattr(store, "fetch_one", real_fetch_one)
    assert store.fetch_one("SELECT count(*) AS n FROM chat_attachments")["n"] == 0


def test_create_when_hostile_filename_then_stored_under_member_folder_only(api, alice, tmp_path):
    r = _post(api, alice, name="../../etc/evil.txt", data=b"hi")
    assert r.status_code == 202
    assert r.json()["filename"] == "../../etc/evil.txt"[:512]  # shown as uploaded
    files = _member_files(tmp_path, "alice")
    assert len(files) == 1 and files[0].name.endswith("_evil.txt")
    assert not (tmp_path / "etc").exists()


# ── owner-only access ───────────────────────────────────────────────────────────


def test_get_delete_retry_when_another_members_id_then_404_each(api, alice, bob, store):
    aid = _post(api, alice).json()["attachment_id"]
    # failed, so that a retry by the wrong member would have something to act on
    store.execute(
        "UPDATE chat_attachments SET status = 'failed', error = 'extract_failed' "
        "WHERE id = %s::uuid",
        (aid,),
    )
    assert api.get(f"{URL}/{aid}", headers=bob).status_code == 404
    assert api.delete(f"{URL}/{aid}", headers=bob).status_code == 404
    assert api.post(f"{URL}/{aid}/retry", headers=bob).status_code == 404
    for r in (
        api.get(f"{URL}/{aid}", headers=bob),
        api.delete(f"{URL}/{aid}", headers=bob),
        api.post(f"{URL}/{aid}/retry", headers=bob),
    ):
        assert r.json()["detail"] == {"error": "attachment_not_found"}
    row = _row(store, aid)  # alice's row is untouched
    assert (row["status"], row["error"], row["read_attempt"]) == ("failed", "extract_failed", 1)


def test_get_when_unknown_uuid_then_the_same_404_as_someone_elses(api, alice):
    r = api.get(f"{URL}/{uuid.uuid4()}", headers=alice)
    assert r.status_code == 404 and r.json()["detail"] == {"error": "attachment_not_found"}


def test_get_when_not_a_uuid_then_422_invalid_attachment_id(api, alice):
    r = api.get(f"{URL}/not-a-uuid", headers=alice)
    assert r.status_code == 422 and r.json()["detail"] == {"error": "invalid_attachment_id"}


# ── delete ──────────────────────────────────────────────────────────────────────


def test_delete_when_never_sent_then_204_and_row_and_file_gone(api, alice, tmp_path, store):
    aid = _post(api, alice).json()["attachment_id"]
    assert len(_member_files(tmp_path, "alice")) == 1
    assert api.delete(f"{URL}/{aid}", headers=alice).status_code == 204
    assert _row(store, aid) is None
    assert _member_files(tmp_path, "alice") == []


def test_delete_when_sent_then_409_attachment_sent_and_file_kept(api, alice, tmp_path, store):
    aid = _post(api, alice).json()["attachment_id"]
    chat = str(uuid.uuid4())
    store.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, title) VALUES (%s, 'alice', 't')",
        (chat,),
    )
    store.execute(
        "UPDATE chat_attachments SET conversation_id = %s::uuid WHERE id = %s::uuid", (chat, aid)
    )
    r = api.delete(f"{URL}/{aid}", headers=alice)
    assert r.status_code == 409 and r.json()["detail"] == {"error": "attachment_sent"}
    assert _row(store, aid) is not None
    assert len(_member_files(tmp_path, "alice")) == 1


def test_delete_when_stored_path_is_outside_the_member_folder_then_row_goes_file_stays(
    api, alice, tmp_path, store
):
    """A bad row must never make Core delete a file outside the member's own uploads folder."""
    outside = tmp_path / "precious.txt"
    outside.write_text("do not delete")
    other_member = tmp_path / "uploads" / "bob"
    other_member.mkdir(parents=True)
    bobs = other_member / "f1_notes.txt"
    bobs.write_text("bob's")
    for stray in (outside, bobs):
        aid = str(uuid.uuid4())
        store.execute(
            "INSERT INTO chat_attachments (id, user_id, stored_path, original_filename, "
            "stored_suffix, mime_type, kind, size_bytes, status) "
            "VALUES (%s::uuid, 'alice', %s, 'x.txt', '.txt', 'text/plain', 'document', 5, 'ready')",
            (aid, str(stray)),
        )
        assert api.delete(f"{URL}/{aid}", headers=alice).status_code == 204
        assert _row(store, aid) is None
        assert stray.exists(), f"{stray} was deleted"


# ── retry ───────────────────────────────────────────────────────────────────────


def test_retry_when_failed_then_202_reading_and_read_again(api, alice, store, executor):
    aid = _post(api, alice).json()["attachment_id"]
    store.execute(
        "UPDATE chat_attachments SET status = 'failed', error = 'extract_failed' "
        "WHERE id = %s::uuid",
        (aid,),
    )
    executor.inline = False
    r = api.post(f"{URL}/{aid}/retry", headers=alice)
    assert r.status_code == 202 and r.json()["status"] == "reading" and r.json()["error"] is None
    row = _row(store, aid)
    assert row["read_attempt"] == 2 and row["read_started_at"] is None
    executor.run_all()
    assert api.get(f"{URL}/{aid}", headers=alice).json()["status"] == "ready"


def test_retry_when_not_failed_then_409_not_failed(api, alice):
    aid = _post(api, alice).json()["attachment_id"]  # inline executor: already ready
    r = api.post(f"{URL}/{aid}/retry", headers=alice)
    assert r.status_code == 409 and r.json()["detail"] == {"error": "not_failed"}


def test_retry_when_storage_missing_then_409_not_retryable(api, alice, store):
    aid = _post(api, alice).json()["attachment_id"]
    store.execute(
        "UPDATE chat_attachments SET status = 'failed', error = 'storage_missing' "
        "WHERE id = %s::uuid",
        (aid,),
    )
    r = api.post(f"{URL}/{aid}/retry", headers=alice)
    assert r.status_code == 409 and r.json()["detail"] == {"error": "not_retryable"}


# ── a read writes only its own attempt ──────────────────────────────────────────


def test_late_read_when_attempt_was_superseded_by_a_retry_then_it_writes_nothing(
    api, alice, store, executor
):
    executor.inline = False
    aid = _post(api, alice).json()["attachment_id"]  # attempt 1 queued
    store.execute(
        "UPDATE chat_attachments SET status = 'failed', error = 'interrupted' WHERE id = %s::uuid",
        (aid,),
    )
    assert api.post(f"{URL}/{aid}/retry", headers=alice).status_code == 202  # attempt 2 queued
    first, second = executor.jobs
    executor.jobs = []
    first[0](*first[1], **first[2])  # attempt 1 finally runs
    row = _row(store, aid)
    assert (row["status"], row["read_attempt"], row["read_started_at"], row["text"]) == (
        "reading",
        2,
        None,
        None,
    )
    second[0](*second[1], **second[2])
    assert _row(store, aid)["status"] == "ready"


def test_late_read_when_row_was_deleted_then_it_writes_nothing_and_does_not_raise(
    api, alice, store, executor
):
    executor.inline = False
    aid = _post(api, alice).json()["attachment_id"]
    assert api.delete(f"{URL}/{aid}", headers=alice).status_code == 204
    executor.run_all()  # must not raise
    assert _row(store, aid) is None


# ── staleness ───────────────────────────────────────────────────────────────────


def test_get_when_queued_for_30_minutes_then_still_reading(api, alice, store, executor):
    executor.inline = False
    aid = _post(api, alice).json()["attachment_id"]
    store.execute(
        "UPDATE chat_attachments SET created_at = NOW() - interval '30 minutes' "
        "WHERE id = %s::uuid",
        (aid,),
    )
    got = api.get(f"{URL}/{aid}", headers=alice).json()
    assert got["status"] == "reading" and got["error"] is None


def test_get_when_read_started_16_minutes_ago_then_failed_interrupted_and_written(
    api, alice, store, executor
):
    executor.inline = False
    aid = _post(api, alice).json()["attachment_id"]
    started = datetime.now(timezone.utc) - timedelta(minutes=16)
    store.execute(
        "UPDATE chat_attachments SET read_started_at = %s WHERE id = %s::uuid", (started, aid)
    )
    got = api.get(f"{URL}/{aid}", headers=alice).json()
    assert got["status"] == "failed" and got["error"] == "interrupted"
    assert _row(store, aid)["status"] == "failed"


def test_get_when_read_started_a_minute_ago_then_still_reading(api, alice, store, executor):
    executor.inline = False
    aid = _post(api, alice).json()["attachment_id"]
    started = datetime.now(timezone.utc) - timedelta(minutes=1)
    store.execute(
        "UPDATE chat_attachments SET read_started_at = %s WHERE id = %s::uuid", (started, aid)
    )
    assert api.get(f"{URL}/{aid}", headers=alice).json()["status"] == "reading"


# ── LUM-1030: a Library document attached by id ────────────────────────────────

LIBRARY = f"{URL}/library"


def _seed_doc(store, *, owner="alice", chunks=3, path=None) -> int:
    store.execute("INSERT INTO users (id) VALUES ('alice'), ('bob') ON CONFLICT DO NOTHING")
    return store.fetch_one(
        "INSERT INTO file_index (file_path, user_id, chunk_count) VALUES (%s, %s, %s) RETURNING id",
        (path or f"/uploads/{owner}/{uuid.uuid4().hex[:6]}_lease.pdf", owner, chunks),
    )["id"]


def test_R1_attach_library_201_with_a_ready_chip(api, alice, store):
    doc = _seed_doc(store)
    r = api.post(LIBRARY, headers=alice, json={"document_id": doc})
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["source"], body["status"], body["size_bytes"]) == ("library", "ready", 0)
    assert body["has_text"] is True and body["error"] is None
    assert body["filename"].endswith("_lease.pdf") and body["kind"] == "document"
    assert body["text_truncated"] is False and body["ocr_pages_skipped"] == 0


def test_R2_a_document_that_is_missing_or_not_the_members_is_404(api, alice, store):
    bobs = _seed_doc(store, owner="bob")
    for doc in (bobs, 999_999):
        r = api.post(LIBRARY, headers=alice, json={"document_id": doc})
        assert r.status_code == 404 and r.json()["detail"] == {"error": "document_not_found"}


def test_R3_a_document_without_chunks_is_409(api, alice, store):
    doc = _seed_doc(store, chunks=0)
    r = api.post(LIBRARY, headers=alice, json={"document_id": doc})
    assert r.status_code == 409 and r.json()["detail"] == {"error": "document_not_indexed"}


def test_R4_twenty_pending_rows_make_the_21st_a_429(api, alice, store):
    doc = _seed_doc(store)
    for _ in range(20):
        assert api.post(LIBRARY, headers=alice, json={"document_id": doc}).status_code == 201
    r = api.post(LIBRARY, headers=alice, json={"document_id": doc})
    assert r.status_code == 429 and r.json()["detail"] == {"error": "too_many_pending"}


@pytest.mark.parametrize(
    "body",
    [
        {"document_id": 0},
        {"document_id": -1},
        {"document_id": "7"},
        {"document_id": 2**31},
        {"document_id": 7, "x": 1},
        {},
    ],
)
def test_R5_a_bad_body_is_422(api, alice, body):
    assert api.post(LIBRARY, headers=alice, json=body).status_code == 422


def test_R6_attach_library_when_not_signed_in_is_401(api):
    assert api.post(LIBRARY, json={"document_id": 1}).status_code == 401


def test_R7_a_library_row_polls_deletes_and_does_not_retry(api, alice, store, tmp_path):
    doc = _seed_doc(store)
    aid = api.post(LIBRARY, headers=alice, json={"document_id": doc}).json()["attachment_id"]
    polled = api.get(f"{URL}/{aid}", headers=alice)
    assert polled.status_code == 200 and polled.json()["source"] == "library"
    assert api.post(f"{URL}/{aid}/retry", headers=alice).status_code == 409
    assert api.delete(f"{URL}/{aid}", headers=alice).status_code == 204
    assert _row(store, aid) is None
