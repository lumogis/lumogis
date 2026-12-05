# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — reading an attachment: caps, failures, start-up recovery, sweeps, the watchdog.

Real Postgres (skips, or fails under ``LUMOGIS_REQUIRE_INTEGRATION_DB=1``, without one) and
real files under a tmp uploads folder. The third-party seams are faked the way they fail
for real: ``pytesseract.image_to_data`` returns parallel lists (empty when nothing was read),
``pdf2image.convert_from_path`` returns a list of images.
"""

from __future__ import annotations

import io
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path

import psycopg2
import pytest
from PIL import Image
from starlette.datastructures import UploadFile
from tests._chat_attachments_db import fake_tesseract
from tests._chat_attachments_db import pg_kwargs
from tests._chat_attachments_db import prepare_env
from tests._chat_attachments_db import scratch_attachments_db
from tests.helpers.document_fixtures import PdfImagePage
from tests.helpers.document_fixtures import make_pdf

import config
from services import chat_attachments as svc


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def executor(monkeypatch, tmp_path, store):
    return prepare_env(monkeypatch, tmp_path, store, inline=True)


def _upload(name: str, data: bytes) -> UploadFile:
    return UploadFile(file=io.BytesIO(data), filename=name)


async def _create(name: str, data: bytes, user: str = "alice") -> svc.AttachmentRow:
    return await svc.create(user_id=user, file=_upload(name, data))


def _png(size=(64, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, format="PNG")
    return buf.getvalue()


def _member_files(tmp_path: Path, user: str = "alice") -> list[Path]:
    folder = tmp_path / "uploads" / user
    return sorted(folder.iterdir()) if folder.exists() else []


def _insert_row(store, tmp_path, *, user="alice", age=timedelta(0), file=True, **cols) -> tuple:
    """A row (and by default its file) inserted directly, ``age`` old."""
    aid = str(uuid.uuid4())
    path = None
    if file:
        folder = tmp_path / "uploads" / user
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{aid.replace('-', '')}_f.txt"
        path.write_text("content")
    created = datetime.now(timezone.utc) - age
    values = {
        "status": "ready",
        "conversation_id": None,
        "message_id": None,
        "filed_at": None,
        **cols,
    }
    store.execute(
        "INSERT INTO chat_attachments (id, user_id, stored_path, original_filename, stored_suffix, "
        "mime_type, kind, size_bytes, status, conversation_id, message_id, filed_at, created_at, "
        "updated_at) "
        "VALUES (%s::uuid, %s, %s, 'f.txt', '.txt', 'text/plain', 'document', 7, %s, "
        "%s::uuid, %s::uuid, %s, %s, %s)",
        (
            aid,
            user,
            str(path) if path else None,
            values["status"],
            values["conversation_id"],
            values["message_id"],
            values["filed_at"],
            created,
            created,
        ),
    )
    return aid, path


def _chat(store, user="alice") -> tuple[str, str]:
    chat, msg = str(uuid.uuid4()), str(uuid.uuid4())
    store.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, title) VALUES (%s, %s, 't')",
        (chat, user),
    )
    store.execute(
        "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
        "VALUES (%s, %s, %s, 'user', 'q')",
        (msg, chat, user),
    )
    return chat, msg


def _exists(store, aid: str) -> bool:
    return (
        store.fetch_one("SELECT 1 AS x FROM chat_attachments WHERE id = %s::uuid", (aid,))
        is not None
    )


# ── reading ─────────────────────────────────────────────────────────────────────


async def test_read_when_scanned_pdf_over_chat_page_cap_then_pages_skipped_and_ocr_used(
    executor, tmp_path, monkeypatch
):
    import pdf2image

    monkeypatch.setenv("EXTRACTOR_OCR_ENABLED", "true")
    monkeypatch.setenv("LUMOGIS_CHAT_ATTACHMENT_OCR_MAX_PAGES", "1")
    monkeypatch.setenv("EXTRACTOR_OCR_MAX_PAGES", "100")  # the Library's own cap stays higher
    seen = fake_tesseract(monkeypatch, words=["Scanned", "words"])
    monkeypatch.setattr(
        pdf2image, "convert_from_path", lambda path, **kw: [Image.new("RGB", (200, 280), "white")]
    )
    pdf = tmp_path / "scan.pdf"
    make_pdf(pdf, [PdfImagePage("one"), PdfImagePage("two"), PdfImagePage("three")])
    row = await _create("scan.pdf", pdf.read_bytes())
    got = svc.get("alice", row.id)
    assert got.status == "ready" and got.error is None
    assert got.ocr_used is True and got.ocr_pages_skipped == 2
    assert "Scanned words" in (got.text or "")
    assert len(seen) == 1  # only the first page went to Tesseract
    # the cap was scoped to the call
    assert config.get_extractor_ocr_max_pages() == 100


async def test_read_when_text_over_200000_chars_then_capped_and_flagged(executor):
    row = await _create("big.txt", ("lorem ipsum " * 25_000).encode())
    got = svc.get("alice", row.id)
    assert got.status == "ready" and got.text_truncated is True
    assert len(got.text) == svc.TEXT_MAX_CHARS


async def test_read_when_text_under_cap_then_not_flagged(executor):
    got = svc.get("alice", (await _create("a.txt", b"short")).id)
    assert got.text == "short" and got.text_truncated is False


async def test_read_when_extractor_raises_then_failed_extract_failed_and_does_not_raise(
    executor, monkeypatch
):
    def boom(path):
        raise RuntimeError("corrupt file with secret words inside")

    monkeypatch.setattr(config, "get_extractors", lambda: {".txt": boom})
    row = await _create("a.txt", b"x")
    got = svc.get("alice", row.id)
    assert (got.status, got.error, got.text) == ("failed", "extract_failed", None)


async def test_read_when_extractor_returns_nothing_then_ready_without_text(executor, monkeypatch):
    monkeypatch.setattr(config, "get_extractors", lambda: {".txt": lambda path: ""})
    got = svc.get("alice", (await _create("a.txt", b"x")).id)
    assert (got.status, got.error, got.text) == ("ready", None, None)


async def test_read_when_extractor_vanishes_before_the_read_then_failed_extract_failed(
    executor, monkeypatch
):
    executor.inline = False
    row = await _create("a.txt", b"x")
    monkeypatch.setattr(config, "get_extractors", lambda: {})  # e.g. a registry without it
    executor.run_all()  # the worker must not raise
    got = svc.get("alice", row.id)
    assert (got.status, got.error) == ("failed", "extract_failed")


async def test_read_when_ocr_disabled_then_photo_is_ready_with_no_text(
    executor, tmp_path, monkeypatch
):
    monkeypatch.setenv("EXTRACTOR_OCR_ENABLED", "false")
    seen = fake_tesseract(monkeypatch, words=["never", "read"])
    row = await _create("p.png", _png())
    got = svc.get("alice", row.id)
    assert (got.status, got.text, got.kind) == ("ready", None, "image")
    assert seen == []  # Tesseract was never called


async def test_read_when_photo_has_text_then_ocr_text_stored_from_the_oriented_copy(
    executor, monkeypatch
):
    seen = fake_tesseract(monkeypatch, words=["Warranty", "2028"])
    got = svc.get("alice", (await _create("p.png", _png((64, 48)))).id)
    assert got.text == "Warranty 2028" and got.ocr_used is True
    assert seen[0][0] == (64, 48)
    assert seen[0][1].get("timeout") == int(svc.READ_OCR_TIME_BUDGET_S)


async def test_read_when_file_vanished_then_failed_storage_missing_and_not_retryable(
    executor, tmp_path
):
    executor.inline = False
    row = await _create("a.txt", b"hello")
    for f in _member_files(tmp_path):
        f.unlink()
    executor.run_all()
    got = svc.get("alice", row.id)
    assert (got.status, got.error) == ("failed", "storage_missing")
    with pytest.raises(svc.AttachmentNotRetryable):
        svc.retry("alice", row.id)


async def test_read_when_text_has_nul_bytes_then_stored_without_them(executor, monkeypatch):
    monkeypatch.setattr(config, "get_extractors", lambda: {".txt": lambda path: "a\x00b"})
    assert svc.get("alice", (await _create("a.txt", b"x")).id).text == "ab"


async def test_read_when_attempt_is_superseded_while_reading_then_its_result_is_dropped(
    executor, store, monkeypatch
):
    """The late-write guard: a read that started, was marked stale and retried, writes nothing."""
    executor.inline = False
    row = await _create("a.txt", b"x")
    seen: list[str] = []

    def extractor(path):
        # While attempt 1 is reading: it is marked stale, and the member retries (attempt 2).
        store.execute(
            "UPDATE chat_attachments SET status = 'failed', error = 'interrupted' "
            "WHERE id = %s::uuid",
            (row.id,),
        )
        svc.retry("alice", row.id)
        seen.append("read")
        return "text from the superseded attempt"

    monkeypatch.setattr(config, "get_extractors", lambda: {".txt": extractor})
    (first, *_rest) = executor.jobs
    executor.jobs = []
    first[0](*first[1], **first[2])  # attempt 1 runs to the end
    got = svc.get("alice", row.id)
    assert seen == ["read"]
    assert (got.status, got.read_attempt, got.text, got.read_started_at) == (
        "reading",
        2,
        None,
        None,
    )


async def test_read_when_the_same_attempt_is_submitted_twice_then_it_is_read_once(
    executor, monkeypatch
):
    executor.inline = False
    row = await _create("a.txt", b"x")
    calls: list[int] = []

    def extractor(path):
        calls.append(1)
        svc._read(row.id, row.read_attempt)  # a duplicate submission arriving mid-read
        return "text"

    monkeypatch.setattr(config, "get_extractors", lambda: {".txt": extractor})
    executor.run_all()
    assert calls == [1]
    assert svc.get("alice", row.id).status == "ready"


# ── start-up and staleness ──────────────────────────────────────────────────────


async def test_mark_interrupted_on_startup_when_rows_reading_then_failed_interrupted(
    executor, store
):
    executor.inline = False
    r1 = await _create("a.txt", b"1")
    r2 = await _create("b.txt", b"2", user="bob")
    executor.inline = True
    done = await _create("c.txt", b"3")
    assert svc.mark_interrupted_on_startup() == 2
    for rid, user in ((r1.id, "alice"), (r2.id, "bob")):
        got = svc.get(user, rid)
        assert (got.status, got.error) == ("failed", "interrupted")
    assert svc.get("alice", done.id).status == "ready"
    assert svc.mark_interrupted_on_startup() == 0


# ── sweeps ──────────────────────────────────────────────────────────────────────


def test_sweep_when_unsent_older_than_24h_then_row_and_file_deleted_young_one_kept(
    executor, store, tmp_path
):
    old_id, old_file = _insert_row(store, tmp_path, age=timedelta(hours=25))
    young_id, young_file = _insert_row(store, tmp_path, age=timedelta(hours=1))
    out = svc.sweep_chat_attachments()
    assert out["unsent_deleted"] == 1 and out["files_unlinked"] == 1
    assert not _exists(store, old_id) and not old_file.exists()
    assert _exists(store, young_id) and young_file.exists()


def test_sweep_when_unbound_after_replace_then_filed_row_kept_unfiled_row_deleted(
    executor, store, tmp_path
):
    chat, _ = _chat(store)
    filed_id, filed_file = _insert_row(
        store,
        tmp_path,
        age=timedelta(hours=30),
        conversation_id=chat,
        filed_at=datetime.now(timezone.utc),
    )
    unfiled_id, unfiled_file = _insert_row(
        store, tmp_path, age=timedelta(hours=30), conversation_id=chat
    )
    recent_id, recent_file = _insert_row(
        store, tmp_path, age=timedelta(hours=2), conversation_id=chat
    )
    out = svc.sweep_chat_attachments()
    assert out["unbound_unfiled_deleted"] == 1
    assert _exists(store, filed_id) and filed_file.exists()  # its file is Library's
    assert not _exists(store, unfiled_id) and not unfiled_file.exists()
    assert _exists(store, recent_id) and recent_file.exists()


def test_sweep_when_bound_to_a_message_then_never_deleted_however_old(executor, store, tmp_path):
    chat, msg = _chat(store)
    bound_id, bound_file = _insert_row(
        store, tmp_path, age=timedelta(days=30), conversation_id=chat, message_id=msg
    )
    svc.sweep_chat_attachments()
    assert _exists(store, bound_id) and bound_file.exists()


def test_sweep_when_stored_path_is_outside_the_member_folder_then_row_goes_file_stays(
    executor, store, tmp_path
):
    outside = tmp_path / "precious.txt"
    outside.write_text("do not delete")
    aid, own = _insert_row(store, tmp_path, age=timedelta(hours=30), file=False)
    store.execute(
        "UPDATE chat_attachments SET stored_path = %s WHERE id = %s::uuid", (str(outside), aid)
    )
    out = svc.sweep_chat_attachments()
    assert out["unsent_deleted"] == 1 and out["files_unlinked"] == 0
    assert not _exists(store, aid)
    assert outside.exists()


def test_sweep_when_read_started_long_ago_then_marked_interrupted(executor, store, tmp_path):
    aid, _ = _insert_row(store, tmp_path, status="reading")
    store.execute(
        "UPDATE chat_attachments SET read_started_at = NOW() - interval '20 minutes' "
        "WHERE id = %s::uuid",
        (aid,),
    )
    queued, _ = _insert_row(store, tmp_path, status="reading")  # read_started_at NULL: waiting
    out = svc.sweep_chat_attachments()
    assert out["stale_marked"] == 1
    assert svc.get("alice", aid).error == "interrupted"
    assert svc.get("alice", queued).status == "reading"


def test_sweep_vs_bind_when_row_is_locked_and_bound_in_an_open_transaction_then_it_survives(
    executor, store, tmp_path
):
    """The sweep's DELETE waits for the lock, re-checks its WHERE and deletes nothing."""
    chat, msg = _chat(store)
    aid, afile = _insert_row(store, tmp_path, age=timedelta(hours=30))
    binder = psycopg2.connect(connect_timeout=3, **pg_kwargs(store._dsn["dbname"]))
    binder.autocommit = False
    result: dict = {}
    try:
        with binder.cursor() as cur:
            cur.execute("SELECT id FROM chat_attachments WHERE id = %s::uuid FOR UPDATE", (aid,))
            cur.execute(
                "UPDATE chat_attachments SET conversation_id = %s::uuid, message_id = %s::uuid "
                "WHERE id = %s::uuid",
                (chat, msg, aid),
            )

        def run_sweep():
            result["out"] = svc.sweep_chat_attachments()

        t = threading.Thread(target=run_sweep)
        t.start()
        time.sleep(0.5)
        assert t.is_alive(), "the sweep should be waiting for the row lock"
        binder.commit()
        t.join(timeout=10)
        assert not t.is_alive()
    finally:
        binder.close()
    assert result["out"]["unsent_deleted"] == 0
    assert _exists(store, aid) and afile.exists()


# ── the watchdog: a hung read must not stall the household ──────────────────────


@pytest.fixture
def real_worker(monkeypatch, tmp_path, store):
    """The real single-thread worker, with a ``.txt`` extractor that hangs on ``hang*`` names."""
    prepare_env(monkeypatch, tmp_path, store, inline=True)
    release = threading.Event()
    started: list[str] = []
    finished: list[str] = []

    def extractor(path):
        name = Path(path).name.split("_", 1)[1]
        started.append(name)
        if "hang" in name:
            release.wait(timeout=20)
        finished.append(name)
        return "read ok"

    monkeypatch.setattr(config, "get_extractors", lambda: {".txt": extractor})
    # VERIFY-PLAN (LUM-1017): was timedelta(0). With 0 the poll's stale rule also marked the
    # queued row "interrupted" the instant the fresh reader claimed it, so its result was
    # dropped (seen in a tier-2 run). A short positive value plus ``_stale_wait`` keeps only
    # the hung read stale, as with the real 5 min.
    monkeypatch.setattr(svc, "READING_STALE_AFTER", _TEST_STALE)
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-reader")
    monkeypatch.setattr(svc, "_EXECUTOR", executor)
    yield release, started, finished
    release.set()
    svc._EXECUTOR.shutdown(wait=True)
    executor.shutdown(wait=True)


_TEST_STALE = timedelta(milliseconds=300)


def _stale_wait() -> None:
    """Let the hung read run past ``READING_STALE_AFTER`` before the watchdog looks."""
    time.sleep(_TEST_STALE.total_seconds() + 0.2)


def _wait_until(predicate, timeout=15.0):
    # VERIFY-PLAN (LUM-1017): 5 s timed out in the full suite on a loaded host (5 of 30
    # runs in one batch, 0 of 50 in quieter ones); a pass returns as soon as it holds.
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


def _running_hang(started: list[str], name: str):
    """The hung read is inside the extractor, not only picked up by the worker.

    VERIFY-PLAN (LUM-1017): waiting for ``_current`` alone raced: the watchdog could fire
    before the worker claimed the row, so the hung file was never read and the test timed
    out waiting for it to finish (1 run in 5 under load).
    """
    return lambda: svc._current is not None and name in started


async def test_watchdog_when_a_read_hangs_then_it_is_interrupted_and_queued_rows_still_read(
    real_worker,
):
    release, started, finished = real_worker
    hung = await _create("hang1.txt", b"x")
    queued = await _create("ok1.txt", b"y")
    _wait_until(_running_hang(started, "hang1.txt"))
    _stale_wait()
    assert svc.get("alice", queued.id).read_started_at is None  # waiting behind the hung read

    polled = svc.get_for_poll("alice", queued.id)  # the Web's poll runs the watchdog
    _wait_until(lambda: svc.get("alice", queued.id).status == "ready")
    assert polled.id == queued.id
    stuck = svc.get("alice", hung.id)
    assert (stuck.status, stuck.error) == ("failed", "interrupted")

    release.set()  # the abandoned thread finally returns: its late write matches no row
    _wait_until(lambda: "hang1.txt" in finished)
    time.sleep(0.2)  # let the (dropped) write reach the database
    after = svc.get("alice", hung.id)
    assert (after.status, after.error, after.text) == ("failed", "interrupted", None)


async def test_watchdog_when_replacements_are_used_up_then_queued_rows_are_interrupted(
    real_worker, monkeypatch
):
    release, started, finished = real_worker
    for i in range(svc.MAX_READER_REPLACEMENTS):
        await _create(f"hang{i}.txt", b"x")
        queued = await _create(f"ok{i}.txt", b"y")
        _wait_until(_running_hang(started, f"hang{i}.txt"))
        _stale_wait()
        svc.check_reader()
        _wait_until(lambda q=queued: svc.get("alice", q.id).status == "ready")
    assert svc._replacements == svc.MAX_READER_REPLACEMENTS

    last_hung = await _create("hang9.txt", b"x")
    last_queued = await _create("ok9.txt", b"y")
    _wait_until(_running_hang(started, "hang9.txt"))
    _stale_wait()
    svc.check_reader()
    assert svc.get("alice", last_hung.id).error == "interrupted"
    got = svc.get("alice", last_queued.id)
    assert (got.status, got.error) == ("failed", "interrupted")  # retry after a restart
    assert svc._replacements == svc.MAX_READER_REPLACEMENTS  # no further thread was started

    # VERIFY-PLAN (LUM-1017): an upload after that is not left "Reading…" until a restart.
    later = await _create("later.txt", b"z")
    got = svc.get("alice", later.id)
    assert (got.status, got.error) == ("failed", "interrupted")
