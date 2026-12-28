# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The Data check against a real Postgres (LUM-970 Pass 2).

Real SQL for the store, the producers, the runner and the actions; a fake vector
store stands in for Qdrant (its failure shapes are copied in ``integrity_fakes``).
Every row is namespaced by a per-test user id and temp folder, because the producers
scan instance-wide tables that other suites share.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import pytest
from services.integrity import actions
from services.integrity import checks
from services.integrity import runner
from services.integrity import store
from tests.integration._pgguard import integration_dsn_or_skip
from tests.integrity_fakes import FakeVectorStore

import config
from services import data_folders
from services import media_storage

pytestmark = pytest.mark.integration


@pytest.fixture
def env(monkeypatch, tmp_path):
    raw = integration_dsn_or_skip()
    from adapters.postgres_store import PostgresStore

    u = urlparse(raw)
    pg = PostgresStore(
        host=u.hostname or "localhost",
        port=int(u.port or 5432),
        user=u.username or "lumogis",
        password=u.password or "",
        dbname=(u.path or "/lumogis").strip("/").split("?")[0] or "lumogis",
    )
    vs = FakeVectorStore()
    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    monkeypatch.setenv("WORKSPACE_PATH", str(ws))
    monkeypatch.setenv("LUMOGIS_INBOX_PATH", str(ws / "inbox"))
    monkeypatch.delenv("LUMOGIS_UPLOADS_PATH", raising=False)
    monkeypatch.delenv("FILESYSTEM_ROOT", raising=False)
    monkeypatch.delenv("INGEST_PATHS", raising=False)
    monkeypatch.setattr(media_storage, "_CAPTURE_MEDIA_ROOT", ws / "captures")
    monkeypatch.setattr(data_folders, "BACKUP_ROOT", tmp_path / "backups")
    # These tests use throwaway folders that were never marked; the data-folder guard
    # has its own tests (test_integrity_routes.py, test_integrity_runner.py).
    monkeypatch.setattr(data_folders, "folders_ok", lambda: True)
    monkeypatch.setitem(config._instances, "metadata_store", pg)
    monkeypatch.setitem(config._instances, "vector_store", vs)
    uid = f"it-{uuid.uuid4().hex[:8]}"
    ns = type("Env", (), {})()
    ns.pg, ns.vs, ns.ws, ns.uid = pg, vs, ws, uid
    ns.uploads = ws / "uploads" / uid
    ns.uploads.mkdir(parents=True)
    yield ns
    pg.execute("DELETE FROM file_index WHERE user_id = %s", (uid,))
    pg.execute("DELETE FROM integrity_findings WHERE path LIKE %s OR user_id = %s", (f"{ws}%", uid))
    pg.execute("DELETE FROM user_batch_jobs WHERE user_id = %s", (uid,))


def _old(path: Path) -> None:
    past = time.time() - 7200
    os.utime(path, (past, past))


def _add_doc(env, name: str, *, chunk_count: int = 2, file_hash: str = "h", present: bool = True):
    path = env.uploads / name
    if present:
        path.write_text("hello")
        _old(path)
    row = env.pg.fetch_one(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope) "
        "VALUES (%s, %s, 'txt', %s, %s, 'personal') RETURNING id",
        (str(path), file_hash, chunk_count, env.uid),
    )
    return path, int(row["id"])


def _mine(env, kind: str) -> list[dict]:
    rows = store.list_findings(kind=kind, limit=200)
    return [
        r
        for r in rows
        if r.get("user_id") == env.uid or (r.get("path") or "").startswith(str(env.ws))
    ]


def _wait(run_id: int, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        last = store.last_run()
        if last and last["id"] == run_id and last["status"] != "running":
            return last
        time.sleep(0.1)
    raise AssertionError("run did not finish")


def test_full_run_finds_each_kind_and_actions_work(env) -> None:
    good, _ = _add_doc(env, "1_good.txt")
    env.vs.add("documents", "p-good", {"user_id": env.uid, "file_path": str(good)})
    _gone, gone_id = _add_doc(env, "2_gone.txt", present=False)
    env.vs.add("documents", "p-gone", {"user_id": env.uid, "file_path": str(_gone)})
    _novec, novec_id = _add_doc(env, "3_novec.txt")  # no points
    stray = env.uploads / "stray.bin"
    stray.write_text("x")
    _old(stray)
    env.vs.add(
        "documents", "p-orphan", {"user_id": env.uid, "file_path": str(env.uploads / "none.txt")}
    )
    env.vs.add("conversations", "p-conv", {"session_id": str(uuid.uuid4()), "user_id": env.uid})

    run_id = runner.start_run("full", "admin", started_by="admin-1")
    last = _wait(run_id)
    assert last["status"] == "done", last

    assert [f["path"] for f in _mine(env, "file_untracked")] == [str(stray)]
    assert [f["path"] for f in _mine(env, "file_missing")] == [str(_gone)]
    assert [f["file_index_id"] for f in _mine(env, "document_no_vectors")] == [novec_id]
    orphans = {f["qdrant_point_id"] for f in _mine(env, "vectors_orphaned")}
    assert orphans == {"p-orphan", "p-conv"}
    assert _mine(env, "checksum_mismatch") == []  # an admin run skips the checksum pass
    assert last["counts"]["kinds"]["file_untracked"] >= 1

    # remove an untracked file: moved aside, never deleted, finding resolved
    finding = _mine(env, "file_untracked")[0]
    outcome = actions.apply_action(finding, "remove", "admin-1")
    assert outcome.resolved and not stray.exists()
    moved = list((env.ws / "integrity-removed").rglob("stray.bin"))
    assert len(moved) == 1 and moved[0].read_text() == "x"
    assert store.get_finding(finding["id"])["resolved_at"] is not None

    # a second run resolves what is fixed and keeps the rest
    run2 = runner.start_run("full", "admin", started_by="admin-1")
    _wait(run2)
    assert _mine(env, "file_untracked") == []
    assert len(_mine(env, "vectors_orphaned")) == 2


def test_second_start_conflicts_while_lock_is_held(env) -> None:
    handle = runner._acquire()
    try:
        with pytest.raises(runner.IntegrityCheckRunning):
            runner.start_run("full", "admin")
        with pytest.raises(runner.IntegrityCheckRunning):
            with runner.action_lock():
                pass
    finally:
        handle.__exit__(None, None, None)
    run_id = runner.start_run("full", "admin")  # free again
    _wait(run_id)


def test_checksum_pass_flags_a_changed_upload_and_resumes(env, monkeypatch) -> None:
    import hashlib

    path, doc_id = _add_doc(env, "4_hashed.txt", file_hash=hashlib.sha256(b"hello").hexdigest())
    bad, bad_id = _add_doc(env, "5_changed.txt", file_hash=hashlib.sha256(b"other").hexdigest())
    for p in (path, bad):
        env.vs.add("documents", f"p-{p.name}", {"user_id": env.uid, "file_path": str(p)})
    stats = checks.RunStats()
    # start the walk at this test's rows only
    cursor = store.ChecksumCursor(file_index_id=min(doc_id, bad_id) - 1)
    result = checks.checksum_pass(60, cursor, stats)
    mine = [d for d in result.drafts if d.user_id == env.uid]
    assert [d.path for d in mine] == [str(bad)]
    assert mine[0].detail["actual"] == hashlib.sha256(b"hello").hexdigest()
    store.upsert_findings(store.create_run("full", "admin", None), mine)
    assert [f["path"] for f in _mine(env, "checksum_mismatch")] == [str(bad)]
    # the finding offers download only
    assert actions.available_actions(_mine(env, "checksum_mismatch")[0]) == (["download"], None)


def test_summary_counts_match_open_findings(env) -> None:
    _gone, _ = _add_doc(env, "6_gone.txt", present=False)
    run_id = runner.start_run("full", "admin")
    _wait(run_id)
    counts = store.open_counts()
    assert counts["file_missing"] >= 1 and set(counts) == set(
        __import__("services.integrity", fromlist=["KINDS"]).KINDS
    )
    json.dumps(store.last_run()["counts"], default=str)


# ---------------------------------------------------------------------------
# Producer rules (the writer and deleter sweep, P2.1)
# ---------------------------------------------------------------------------


def _paths(drafts) -> list[str]:
    return sorted(d.path for d in drafts)


def _stray(env, name: str, *, age: float = 7200.0) -> Path:
    p = env.uploads / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x")
    past = time.time() - age
    os.utime(p, (past, past))
    return p


def _chat_attachment(
    env,
    path: Path | None,
    *,
    conversation_id: str | None = None,
    message_id: str | None = None,
    kind: str = "image",
) -> str:
    """Insert a ``chat_attachments`` row the way ``chat_attachments.create`` leaves it."""
    aid = str(uuid.uuid4())
    env.pg.execute(
        "INSERT INTO chat_attachments (id, user_id, conversation_id, message_id, stored_path, "
        "original_filename, stored_suffix, mime_type, kind, size_bytes, status) "
        "VALUES (%s::uuid, %s, %s::uuid, %s::uuid, %s, 'photo.jpg', '.jpg', 'image/jpeg', "
        "%s, 1, 'ready')",
        (aid, env.uid, conversation_id, message_id, None if path is None else str(path), kind),
    )
    return aid


def _chat_with_question(env) -> tuple[str, str]:
    """A chat and its question message (the bound case); returns ``(cid, mid)``."""
    cid, mid = str(uuid.uuid4()), str(uuid.uuid4())
    env.pg.execute(
        "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s::uuid, %s)",
        (cid, env.uid),
    )
    env.pg.execute(
        "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
        "VALUES (%s::uuid, %s::uuid, %s, 'user', 'what is this?')",
        (mid, cid, env.uid),
    )
    return cid, mid


def _clean_chats(env) -> None:
    env.pg.execute("DELETE FROM chat_attachments WHERE user_id = %s", (env.uid,))
    env.pg.execute("DELETE FROM web_conversations WHERE user_id = %s", (env.uid,))


def _job(env, kind: str, status: str, path: str) -> int:
    key = "stored_path" if kind == "ingest_upload" else "path"
    row = env.pg.fetch_one(
        "INSERT INTO user_batch_jobs (user_id, kind, payload, status) "
        "VALUES (%s, %s, %s::jsonb, %s) RETURNING id",
        (env.uid, kind, json.dumps({key: path}), status),
    )
    return int(row["id"])


def test_untracked_skips_dot_names_markers_tmp_and_moved_aside_trees(env) -> None:
    keep = _stray(env, "real.txt")
    _stray(env, ".DS_Store")
    _stray(env, ".cache/inner.txt")
    _stray(env, ".lumogis-folder.abc.tmp")
    _stray(env, "upload.tmp")
    _stray(env, "restore-displaced/old.txt")
    _stray(env, "integrity-removed/old.txt")
    drafts = list(checks.iter_file_untracked(checks.RunStats()))
    assert _paths([d for d in drafts if d.path.startswith(str(env.ws))]) == [str(keep)]


def test_untracked_skips_recent_files_and_tracks_inflight_jobs(env) -> None:
    fresh = _stray(env, "fresh.txt", age=60)
    old = _stray(env, "old.txt", age=3600)
    queued = _stray(env, "queued.txt")
    dead = _stray(env, "dead.txt")
    done = _stray(env, "done.txt")
    _job(env, "ingest_upload", "pending", str(queued))
    dead_id = _job(env, "ingest_upload", "dead", str(dead))
    _job(env, "ingest_upload", "done", str(done))
    drafts = {
        d.path: d
        for d in checks.iter_file_untracked(checks.RunStats())
        if d.path.startswith(str(env.ws))
    }
    assert str(fresh) not in drafts and str(queued) not in drafts
    assert set(drafts) == {str(old), str(dead), str(done)}
    assert drafts[str(dead)].detail["reason"] == "ingest_failed"
    assert drafts[str(dead)].detail["job_id"] == dead_id
    assert "reason" not in drafts[str(done)].detail


def test_untracked_counts_files_of_deleted_documents_instead_of_listing(env) -> None:
    tomb = _stray(env, "purged.txt")
    other = _stray(env, "other.txt")
    env.pg.execute(
        "INSERT INTO purged_documents (user_id, document_id, file_path) VALUES (%s, %s, %s)",
        (env.uid, 987654, str(tomb)),
    )
    try:
        stats = checks.RunStats()
        drafts = [d for d in checks.iter_file_untracked(stats) if d.path.startswith(str(env.ws))]
        assert _paths(drafts) == [str(other)]
        assert stats.deleted_document_files >= 1
    finally:
        env.pg.execute("DELETE FROM purged_documents WHERE user_id = %s", (env.uid,))


def test_untracked_tracks_capture_storage_and_audio_memo_paths(env) -> None:
    cap_root = env.ws / "captures"
    blob = cap_root / env.uid / "c1" / "a.jpg"
    blob.parent.mkdir(parents=True)
    blob.write_text("img")
    _old(blob)
    memo = _stray(env, "memo.webm")
    cap = env.pg.fetch_one(
        "INSERT INTO captures (user_id, capture_type) "
        "VALUES (%s, 'photo') RETURNING id::text AS id",
        (env.uid,),
    )
    env.pg.execute(
        "INSERT INTO capture_attachments (capture_id, user_id, attachment_type, storage_key, "
        "mime_type, size_bytes) VALUES (%s::uuid, %s, 'image', %s, 'image/jpeg', 3)",
        (cap["id"], env.uid, f"{env.uid}/c1/a.jpg"),
    )
    env.pg.execute(
        "INSERT INTO audio_memos (file_path, user_id) VALUES (%s, %s)", (str(memo), env.uid)
    )
    try:
        drafts = [
            d
            for d in checks.iter_file_untracked(checks.RunStats())
            if d.path.startswith(str(env.ws))
        ]
        assert drafts == []
    finally:
        env.pg.execute("DELETE FROM captures WHERE user_id = %s", (env.uid,))
        env.pg.execute("DELETE FROM audio_memos WHERE user_id = %s", (env.uid,))


def test_untracked_tracks_chat_attachment_files(env) -> None:
    """LUM-1051: a chat attachment file has a ``chat_attachments`` row, often no ``file_index``."""
    cid, mid = _chat_with_question(env)
    bound = _stray(env, f"{uuid.uuid4().hex}_photo.jpg")
    draft = _stray(env, f"{uuid.uuid4().hex}_draft.pdf")
    loose = _stray(env, "loose.bin")
    try:
        _chat_attachment(env, bound, conversation_id=cid, message_id=mid)
        _chat_attachment(env, draft, kind="document")
        drafts = [
            d
            for d in checks.iter_file_untracked(checks.RunStats())
            if d.path.startswith(str(env.ws))
        ]
        assert _paths(drafts) == [str(loose)]
    finally:
        _clean_chats(env)


def test_remove_refuses_a_chat_attachment_file_as_resolved(env) -> None:
    """LUM-1051: Remove on a finding from before the fix must not move the file out of its chat."""
    cid, mid = _chat_with_question(env)
    photo = _stray(env, f"{uuid.uuid4().hex}_photo.jpg")
    try:
        _chat_attachment(env, photo, conversation_id=cid, message_id=mid)
        run = store.create_run("full", "admin", None)
        store.upsert_findings(
            run,
            [
                checks.FindingDraft(
                    kind="file_untracked", area="uploads", ref=str(photo), path=str(photo)
                )
            ],
        )
        finding = next(
            f
            for f in store.list_findings(kind="file_untracked", limit=200)
            if f["path"] == str(photo)
        )
        assert checks._tracked([str(photo)]) == {str(photo)}
        with pytest.raises(actions.IntegrityActionError) as exc:
            actions.apply_action(finding, "remove", "admin-1")
        assert exc.value.status == 409 and exc.value.error == "finding_resolved"
        assert photo.is_file()
        after = store.get_finding(finding["id"])
        assert after["resolved_at"] is not None
        assert after["detail"]["resolved_by"] == "recheck"
        assert not (env.ws / "integrity-removed").exists()
    finally:
        _clean_chats(env)


def test_chat_attachment_rows_track_only_their_own_paths(env) -> None:
    """LUM-1051 negative control: a NULL ``stored_path`` or another path tracks nothing else."""
    cid, _mid = _chat_with_question(env)
    stray = _stray(env, "unrelated.bin")
    try:
        _chat_attachment(env, None, conversation_id=cid)
        _chat_attachment(env, env.uploads / "gone.jpg", conversation_id=cid)
        drafts = [
            d
            for d in checks.iter_file_untracked(checks.RunStats())
            if d.path.startswith(str(env.ws))
        ]
        assert _paths(drafts) == [str(stray)]
        assert checks._tracked([str(stray)]) == set()
    finally:
        _clean_chats(env)


def test_file_missing_lists_documents_and_captures_with_areas(env) -> None:
    gone, _ = _add_doc(env, "gone.txt", present=False)
    cap = env.pg.fetch_one(
        "INSERT INTO captures (user_id, capture_type) "
        "VALUES (%s, 'photo') RETURNING id::text AS id",
        (env.uid,),
    )
    env.pg.execute(
        "INSERT INTO capture_attachments (capture_id, user_id, attachment_type, storage_key, "
        "mime_type, size_bytes) VALUES (%s::uuid, %s, 'image', %s, 'image/jpeg', 3)",
        (cap["id"], env.uid, f"{env.uid}/nope.jpg"),
    )
    inbox_gone = env.ws / "inbox" / "cleared.txt"
    env.pg.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, user_id) "
        "VALUES (%s, 'h', 'txt', %s)",
        (str(inbox_gone), env.uid),
    )
    try:
        drafts = {
            d.path: d for d in checks.iter_file_missing(checks.RunStats()) if d.user_id == env.uid
        }
        assert drafts[str(gone)].area == "uploads"
        assert drafts[str(inbox_gone)].area == "inbox"
        cap_draft = next(d for d in drafts.values() if d.area == "captures")
        assert cap_draft.ref.startswith("capture_attachment:") and cap_draft.capture_id == cap["id"]
        assert [f for f in drafts.values() if f.area in ("inbox",)]  # informational, still listed
    finally:
        env.pg.execute("DELETE FROM captures WHERE user_id = %s", (env.uid,))


def test_document_no_vectors_only_personal_with_chunks_and_not_inflight(env) -> None:
    a, a_id = _add_doc(env, "a.txt")  # personal, chunks, no points -> reported
    b, _ = _add_doc(env, "b.txt", chunk_count=0)  # no chunks -> not reported
    c, _ = _add_doc(env, "c.txt")  # queued re-ingest -> not reported
    _job(env, "ingest_upload", "running", str(c))
    drafts = [d for d in checks.iter_vector_findings(checks.RunStats()) if d.user_id == env.uid]
    reported = {d.file_index_id for d in drafts if d.kind == "document_no_vectors"}
    assert reported == {a_id}


def test_external_documents_without_a_file_index_row_are_never_orphans(env) -> None:
    # paperless / email-attachment documents ingested before LUM-724 have no row yet
    for n, path in enumerate(("paperless://x/1", "email-attachment://x/2")):
        env.vs.add("documents", f"p-ext-{n}", {"user_id": env.uid, "file_path": path})
    drafts = [d for d in checks.iter_vector_findings(checks.RunStats()) if d.user_id == env.uid]
    assert [d for d in drafts if d.kind == "vectors_orphaned"] == []
    assert (
        checks._orphan_holds("documents", {"user_id": env.uid, "file_path": "paperless://x/1"})
        is False
    )


def test_an_unreadable_root_fails_the_producer_instead_of_reporting_nothing(
    env, monkeypatch
) -> None:
    real = os.scandir

    def deny(path):
        if str(path) == str(env.ws / "uploads"):
            raise PermissionError(13, "denied")
        return real(path)

    monkeypatch.setattr(os, "scandir", deny)
    with pytest.raises(PermissionError):
        list(checks.iter_file_untracked(checks.RunStats()))
    monkeypatch.setattr(os, "scandir", real)
    # a missing root (no captures yet) is simply empty
    assert [d for d in checks.iter_file_untracked(checks.RunStats()) if d.area == "captures"] == []


def test_orphans_documents_and_shared_rows_and_external_paths(env) -> None:
    kept, _ = _add_doc(env, "kept.txt")
    env.vs.add("documents", "p-kept", {"user_id": env.uid, "file_path": str(kept)})
    env.vs.add("documents", "p-none", {"user_id": env.uid, "file_path": "/nowhere/none.txt"})
    # an external logical path with a row is never flagged
    env.pg.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, user_id) "
        "VALUES (%s, 'h', 'txt', %s)",
        (f"paperless://{env.uid}/1", env.uid),
    )
    env.vs.add("documents", "p-ext", {"user_id": env.uid, "file_path": f"paperless://{env.uid}/1"})
    drafts = [d for d in checks.iter_vector_findings(checks.RunStats()) if d.user_id == env.uid]
    assert {d.qdrant_point_id for d in drafts if d.kind == "vectors_orphaned"} == {"p-none"}


def test_orphan_written_during_the_run_is_not_reported(env) -> None:
    late = env.uploads / "late.txt"
    late.write_text("x")
    env.vs.add("documents", "p-late", {"user_id": env.uid, "file_path": str(late)})
    env.vs.add("documents", "p-real-orphan", {"user_id": env.uid, "file_path": "/x/gone.txt"})
    # ingest upserts the point before it inserts the row: the row lands after the scroll
    env.vs.after_scroll["documents"] = lambda: env.pg.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id) "
        "VALUES (%s, 'h', 'txt', 1, %s)",
        (str(late), env.uid),
    )
    drafts = [d for d in checks.iter_vector_findings(checks.RunStats()) if d.user_id == env.uid]
    assert {d.qdrant_point_id for d in drafts if d.kind == "vectors_orphaned"} == {"p-real-orphan"}


def test_conversation_orphans_by_kind_and_legacy_points_are_skipped(env) -> None:
    live_session = str(uuid.uuid4())
    env.pg.execute(
        "INSERT INTO sessions (session_id, user_id) VALUES (%s::uuid, %s)", (live_session, env.uid)
    )
    try:
        env.vs.add("conversations", "c-ok", {"session_id": live_session, "user_id": env.uid})
        env.vs.add(
            "conversations", "c-session", {"session_id": str(uuid.uuid4()), "user_id": env.uid}
        )
        env.vs.add(
            "conversations",
            "c-note",
            {"session_id": "n", "note_id": str(uuid.uuid4()), "user_id": env.uid},
        )
        env.vs.add(
            "conversations",
            "c-audio",
            {"session_id": "a", "audio_id": str(uuid.uuid4()), "user_id": env.uid},
        )
        env.vs.add("conversations", "c-legacy", {"user_id": env.uid})
        stats = checks.RunStats()
        drafts = [d for d in checks.iter_vector_findings(stats) if d.user_id == env.uid]
        got = {
            d.qdrant_point_id: d.detail["source"] for d in drafts if d.kind == "vectors_orphaned"
        }
        assert got == {"c-session": "sessions", "c-note": "notes", "c-audio": "audio_memos"}
        assert stats.skipped_legacy >= 1
    finally:
        env.pg.execute("DELETE FROM sessions WHERE user_id = %s", (env.uid,))


# ---------------------------------------------------------------------------
# Checksum budget, resolve rules, retention, recheck
# ---------------------------------------------------------------------------


def _timed(monkeypatch):
    """A clock that advances one tick per file hashed, and the hashing it times."""
    now = {"t": 0.0}
    real = checks._sha256

    def timed(path, out_of_time):
        res = real(path, out_of_time)
        now["t"] += 1.0
        return res

    monkeypatch.setattr(checks, "_sha256", timed)
    return now


def test_checksum_budget_stops_and_resumes_from_the_cursor(env, monkeypatch) -> None:
    import hashlib

    ids = [
        _add_doc(env, f"h{n}.txt", file_hash=hashlib.sha256(b"hello").hexdigest())[1]
        for n in range(3)
    ]
    now = _timed(monkeypatch)
    start = store.ChecksumCursor(file_index_id=ids[0] - 1)

    # Budget 2 ticks: the first file always runs, the second starts at t=1 < 2, the third
    # would start at t=2 >= 2 and is left for the next run.
    stats = checks.RunStats()
    run1 = checks.checksum_pass(2, start, stats, clock=lambda: now["t"])
    assert stats.checksum_checked == 2
    assert run1.completed is False
    assert (run1.cursor.phase, run1.cursor.file_index_id) == ("file_index", ids[1])

    now["t"] = 0.0
    stats2 = checks.RunStats()
    run2 = checks.checksum_pass(2, run1.cursor, stats2, clock=lambda: now["t"])
    assert stats2.checksum_checked == 1  # only the third document is left
    # the file walk is done, so the pass moved on and (no captures of ours) finished
    assert run2.completed is True
    assert (run2.cursor.phase, run2.cursor.file_index_id) == ("file_index", 0)
    assert run2.cursor.last_full_pass_at is not None


def test_checksum_capture_phase_resumes_flags_and_completes(env, monkeypatch) -> None:
    """VERIFY-PLAN (plan test 45, capture half): the ``(created_at, id)`` cursor, a capture
    mismatch draft, and the end of the pass resetting the cursor."""
    import hashlib

    cap_root = env.ws / "captures"
    good_bytes, bad_bytes = b"good photo", b"changed photo"
    cap = env.pg.fetch_one(
        "INSERT INTO captures (user_id, capture_type) VALUES (%s, 'photo') "
        "RETURNING id::text AS id",
        (env.uid,),
    )
    ids = []
    # Far-future created_at so only these rows sit after the start cursor, whatever
    # other suites left in the shared table.
    for n, (data, stored) in enumerate(
        [
            (good_bytes, hashlib.sha256(good_bytes).hexdigest()),
            (bad_bytes, hashlib.sha256(b"original photo").hexdigest()),
        ]
    ):
        key = f"{env.uid}/c/{n}.jpg"
        blob = cap_root / key
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(data)
        row = env.pg.fetch_one(
            "INSERT INTO capture_attachments (capture_id, user_id, attachment_type, "
            "storage_key, mime_type, size_bytes, sha256, processing_status, created_at) "
            "VALUES (%s::uuid, %s, 'image', %s, 'image/jpeg', %s, %s, 'stored', "
            "TIMESTAMPTZ '2099-01-01T00:00:00Z' + %s * INTERVAL '1 second') "
            "RETURNING id::text AS id",
            (cap["id"], env.uid, key, len(data), stored, n),
        )
        ids.append(row["id"])
    try:
        now = _timed(monkeypatch)
        start = store.ChecksumCursor(
            phase="captures", capture_created_at="2098-12-31T00:00:00+00:00"
        )
        # Run 1, budget 1 tick: the first capture always finishes, the second waits.
        stats = checks.RunStats()
        run1 = checks.checksum_pass(1, start, stats, clock=lambda: now["t"])
        assert run1.completed is False and stats.checksum_checked == 1
        assert (run1.cursor.phase, run1.cursor.capture_id) == ("captures", ids[0])
        assert run1.drafts == [] and run1.checked_ok_refs == [f"capture_attachment:{ids[0]}"]

        # Run 2 resumes after the first capture, flags the changed one, reaches the end
        # of the table within its budget, so the pass is complete and the cursor resets.
        now["t"] = 0.0
        stats2 = checks.RunStats()
        run2 = checks.checksum_pass(1, run1.cursor, stats2, clock=lambda: now["t"])
        assert stats2.checksum_checked == 1
        (draft,) = run2.drafts
        assert draft.kind == "checksum_mismatch" and draft.area == "captures"
        assert draft.ref == f"capture_attachment:{ids[1]}"
        assert draft.capture_attachment_id == ids[1] and draft.capture_id == cap["id"]
        assert draft.detail["actual"] == hashlib.sha256(bad_bytes).hexdigest()
        assert run2.completed is True
        assert (run2.cursor.phase, run2.cursor.file_index_id) == ("file_index", 0)
        assert run2.cursor.last_full_pass_at is not None and run2.cursor.capture_id is None
    finally:
        env.pg.execute("DELETE FROM captures WHERE id = %s::uuid", (cap["id"],))


def test_budget_cut_mid_file_leaves_cursor_before_it(env) -> None:
    import hashlib

    small, small_id = _add_doc(env, "s0.txt", file_hash=hashlib.sha256(b"hello").hexdigest())
    big = env.uploads / "big.bin"
    payload = b"a" * (checks._BLOCK * 3)
    big.write_bytes(payload)
    _old(big)
    row = env.pg.fetch_one(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id) "
        "VALUES (%s, %s, 'bin', 1, %s) RETURNING id",
        (str(big), hashlib.sha256(payload).hexdigest(), env.uid),
    )
    big_id = int(row["id"])

    # The budget runs out after the first block of the big file: it is abandoned and
    # the cursor stays before it, so the next run hashes it from the start.
    reads = {"n": 0}

    def clock() -> float:
        reads["n"] += 1
        return 0.0 if reads["n"] <= 3 else 100.0  # start, second-file check, first block

    stats = checks.RunStats()
    res = checks.checksum_pass(
        1, store.ChecksumCursor(file_index_id=small_id - 1), stats, clock=clock
    )
    assert res.completed is False and stats.checksum_checked == 1
    assert res.cursor.file_index_id == small_id < big_id

    # A first file larger than the whole budget is hashed to the end.
    stats2 = checks.RunStats()
    res2 = checks.checksum_pass(
        0, store.ChecksumCursor(file_index_id=small_id), stats2, clock=lambda: 1000.0
    )
    assert stats2.checksum_checked == 1
    assert res2.completed is True  # nothing after it: the pass finished


def test_resolve_unseen_resolves_only_covered_kinds_and_failed_producer_keeps_findings(env) -> None:
    orphan_ref = "qdrant:documents:p-keep"
    run_a = store.create_run("full", "admin", None)
    store.upsert_findings(
        run_a,
        [
            checks.FindingDraft(
                kind="vectors_orphaned",
                area="documents",
                ref=orphan_ref,
                qdrant_collection="documents",
                qdrant_point_id="p-keep",
                user_id=env.uid,
            ),
            checks.FindingDraft(
                kind="file_untracked",
                area="uploads",
                ref=str(env.uploads / "gone-now.txt"),
                path=str(env.uploads / "gone-now.txt"),
            ),
            checks.FindingDraft(
                kind="checksum_mismatch",
                area="uploads",
                ref=str(env.uploads / "cs.txt"),
                path=str(env.uploads / "cs.txt"),
                user_id=env.uid,
            ),
        ],
    )
    env.vs.fail_iter = RuntimeError("qdrant is down")
    run_id = runner.start_run("full", "admin")
    last = _wait(run_id)
    assert last["status"] == "failed" and "vectors" in (last["error"] or "")
    open_refs = {f["ref"] for f in store.list_findings(limit=200)}
    assert orphan_ref in open_refs  # producer failed: its findings stay open
    assert str(env.uploads / "gone-now.txt") not in open_refs  # file walk completed: resolved
    assert str(env.uploads / "cs.txt") in open_refs  # checksum kind not covered by a full run


def test_upsert_is_idempotent_and_reopens_a_resolved_finding(env) -> None:
    draft = checks.FindingDraft(
        kind="file_untracked",
        area="uploads",
        ref=str(env.uploads / "r.txt"),
        path=str(env.uploads / "r.txt"),
    )
    run = store.create_run("full", "admin", None)
    store.upsert_findings(run, [draft])
    store.upsert_findings(run, [draft])
    rows = [
        f for f in store.list_findings(kind="file_untracked", limit=200) if f["ref"] == draft.ref
    ]
    assert len(rows) == 1
    store.mark_resolved(rows[0]["id"])
    store.upsert_findings(run, [draft])
    assert store.get_finding(rows[0]["id"])["resolved_at"] is None


def test_prune_old_removes_only_old_resolved_findings(env) -> None:
    run = store.create_run("full", "admin", None)
    mk = lambda name: checks.FindingDraft(  # noqa: E731
        kind="file_untracked",
        area="uploads",
        ref=str(env.uploads / name),
        path=str(env.uploads / name),
    )
    store.upsert_findings(run, [mk("old.txt"), mk("recent.txt"), mk("open.txt")])
    ids = {f["ref"]: f["id"] for f in store.list_findings(kind="file_untracked", limit=200)}
    old, recent, openf = (ids[str(env.uploads / n)] for n in ("old.txt", "recent.txt", "open.txt"))
    env.pg.execute(
        "UPDATE integrity_findings SET resolved_at = now() - interval '91 days' WHERE id = %s",
        (old,),
    )
    env.pg.execute(
        "UPDATE integrity_findings SET resolved_at = now() - interval '10 days' WHERE id = %s",
        (recent,),
    )
    env.pg.execute(
        "UPDATE integrity_findings SET first_seen_at = now() - interval '200 days' WHERE id = %s",
        (openf,),
    )
    store.prune_old()
    assert store.get_finding(old) is None
    assert store.get_finding(recent) is not None and store.get_finding(openf) is not None


def test_recheck_resolves_fixed_findings_and_keeps_open_ones(env) -> None:
    still = _stray(env, "still.txt")
    fixed = _stray(env, "fixed.txt")
    run = store.create_run("full", "admin", None)
    store.upsert_findings(
        run,
        [
            checks.FindingDraft(kind="file_untracked", area="uploads", ref=str(p), path=str(p))
            for p in (still, fixed)
        ],
    )
    ids = {
        f["path"]: f["id"]
        for f in store.list_findings(kind="file_untracked", limit=200)
        if f["path"] in (str(still), str(fixed))
    }
    fixed.unlink()
    run_id = runner.start_run("recheck", "admin", list(ids.values()), started_by="a")
    _wait(run_id)
    assert store.get_finding(ids[str(fixed)])["resolved_at"] is not None
    assert store.get_finding(ids[str(still)])["resolved_at"] is None


def test_resolve_unseen_keeps_findings_under_a_skipped_library_root(env) -> None:
    """VERIFY-PLAN: an unmounted library root was skipped, so its findings stay open."""
    lib = env.ws / "lib"
    other = env.ws / "elsewhere"
    run_a = store.create_run("full", "admin", None)
    drafts = [
        checks.FindingDraft(
            kind="file_missing", area="library", ref=str(p), path=str(p), user_id=env.uid
        )
        for p in (lib / "a.pdf", other / "b.pdf")
    ]
    store.upsert_findings(run_a, drafts)
    run_b = store.create_run("full", "admin", None)
    store.resolve_unseen(run_b, ["file_missing"], keep_missing_like=[data_folders.like_prefix(lib)])
    by_path = {f["path"]: f for f in _mine(env, "file_missing")}
    assert str(lib / "a.pdf") in by_path  # still open
    assert str(other / "b.pdf") not in by_path  # resolved


def test_orphan_recheck_without_retrieve_payloads_confirms_the_source_row(env, monkeypatch) -> None:
    """VERIFY-PLAN: with no ``retrieve_payloads`` the re-check used to answer "holds",
    so ``remove`` could delete a point whose ``file_index`` row exists again."""
    path, _fid = _add_doc(env, "back.txt")
    monkeypatch.delattr(type(env.vs), "retrieve_payloads")
    base = {
        "kind": "vectors_orphaned",
        "qdrant_collection": "documents",
        "qdrant_point_id": str(uuid.uuid4()),
        "user_id": env.uid,
        "detail": {"source": "file_index", "source_id": "0"},
    }
    live = dict(base, id=1, path=str(path))  # its row is back
    gone = dict(base, id=2, path=str(env.uploads / "never-indexed.txt"))
    assert checks.recheck_many([live, gone]) == {1: False, 2: True}


def test_untracked_ignores_the_inbox(env) -> None:
    """Plan test 37 (added at verify): inbox files wait for ingest by design."""
    inbox = env.ws / "inbox"
    inbox.mkdir(exist_ok=True)
    waiting = inbox / "waiting.pdf"
    waiting.write_text("x")
    _old(waiting)
    keep = _stray(env, "real.txt")
    drafts = list(checks.iter_file_untracked(checks.RunStats()))
    assert _paths([d for d in drafts if d.path.startswith(str(env.ws))]) == [str(keep)]


def test_checksum_skips_unusable_hashes_and_hand_managed_areas(env, monkeypatch) -> None:
    """Plan test 44 (added at verify): only 64-hex hashes of uploads are compared;
    empty and text-derived hashes, the inbox and other workspace files are not."""
    import hashlib

    good = hashlib.sha256(b"hello").hexdigest()
    _path, upload_id = _add_doc(env, "u.txt", file_hash=good)
    _add_doc(env, "empty.txt", file_hash="")
    _add_doc(env, "text.txt", file_hash="not-a-sha")
    _add_doc(env, "upper.txt", file_hash=good.upper())
    ids = [upload_id]
    for sub in ("inbox", "notes"):  # inbox and workspace_other: households edit these
        p = env.ws / sub / "edited.txt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("edited since indexing")
        row = env.pg.fetch_one(
            "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id) "
            "VALUES (%s, %s, 'txt', 1, %s) RETURNING id",
            (str(p), good, env.uid),
        )
        ids.append(int(row["id"]))
    stats = checks.RunStats()
    res = checks.checksum_pass(60, store.ChecksumCursor(file_index_id=upload_id - 1), stats)
    mine = [d for d in res.drafts if d.user_id == env.uid]
    assert mine == []  # the inbox and notes files differ but are never compared
    assert stats.checksum_checked >= 1
    assert str(env.uploads / "u.txt") in res.checked_ok_refs
    assert not any(
        r.endswith(("empty.txt", "text.txt", "upper.txt", "edited.txt"))
        for r in res.checked_ok_refs
    )


# ---------------------------------------------------------------------------
# Shared text left behind by an earlier un-share
# ---------------------------------------------------------------------------


def _shared_chunks(env, path, source_id: int, prefix: str = "s", n: int = 3) -> list[str]:
    ids = [f"{prefix}-{env.uid}-{i}" for i in range(n)]
    for pid in ids:
        env.vs.add(
            "documents",
            pid,
            {
                "user_id": env.uid,
                "file_path": str(path),
                "scope": "shared",
                "published_from": source_id,
            },
        )
    return ids


def _private_chunk(env, path) -> str:
    pid = f"private-{env.uid}"
    env.vs.add("documents", pid, {"user_id": env.uid, "file_path": str(path), "scope": "personal"})
    return pid


def _shared_row(env, path, source_id: int) -> None:
    env.pg.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope, "
        "published_from) VALUES (%s, 'h', 'txt', 3, %s, 'shared', %s)",
        (str(path), env.uid, source_id),
    )


def _document_drafts(env) -> list:
    return [d for d in checks.iter_vector_findings(checks.RunStats()) if d.user_id == env.uid]


def _leftover_finding(env):
    run = store.create_run("full", "admin", None)
    store.upsert_findings(run, _document_drafts(env))
    (finding,) = _mine(env, "vectors_orphaned")
    return finding


def test_leftover_shared_text_is_one_finding_per_document(env) -> None:
    path, doc_id = _add_doc(env, "left.txt", chunk_count=1)
    _private_chunk(env, path)
    ids = _shared_chunks(env, path, doc_id)
    (draft,) = _document_drafts(env)
    assert draft.kind == "vectors_orphaned"
    assert (draft.ref, draft.qdrant_point_id) == (f"qdrant:documents:{min(ids)}", min(ids))
    assert draft.qdrant_collection == "documents" and draft.path == str(path)
    assert draft.detail == {
        "source": "file_index",
        "source_id": str(path),
        "shared_copy": True,
        "published_from": doc_id,
        "points": 3,
    }


def test_leftover_shared_text_is_found_without_any_row(env) -> None:
    ids = _shared_chunks(env, env.uploads / "purged.txt", 987654)
    (draft,) = _document_drafts(env)
    assert draft.detail["points"] == len(ids) and draft.detail["shared_copy"] is True


@pytest.mark.parametrize("case", ["same", "old_id", "other_path", "external", "in_flight"])
def test_shared_text_that_is_still_shared_is_never_listed(env, case) -> None:
    path, doc_id = _add_doc(env, "live.txt", chunk_count=1)
    _private_chunk(env, path)
    point_path, point_source = path, doc_id
    if case == "same":
        _shared_row(env, path, doc_id)
    elif case == "old_id":  # a deleted member's row is its own source, its points not yet
        _shared_row(env, path, doc_id)
        env.pg.execute(
            "UPDATE file_index SET published_from = id WHERE user_id = %s AND scope = 'shared'",
            (env.uid,),
        )
    elif case == "other_path":  # no row at all for the points' path
        _shared_row(env, path, doc_id)
        point_path = env.uploads / "renamed.txt"
    elif case == "external":
        point_path = f"paperless://{env.uid}/9"
    else:
        point_path = env.uploads / "queued.txt"
        _job(env, "ingest_upload", "running", str(point_path))
    _shared_chunks(env, point_path, point_source)
    assert [d for d in _document_drafts(env) if d.kind == "vectors_orphaned"] == []


def test_remove_takes_all_leftover_shared_text_and_nothing_else(env) -> None:
    path, doc_id = _add_doc(env, "left.txt", chunk_count=1)
    private = _private_chunk(env, path)
    _shared_chunks(env, path, doc_id)
    # a chunk of another scope that names the same source is not shared text
    env.vs.add(
        "documents",
        f"system-{env.uid}",
        {
            "user_id": env.uid,
            "file_path": str(path),
            "scope": "system",
            "published_from": doc_id,
        },
    )
    finding = _leftover_finding(env)

    outcome = actions.apply_action(finding, "remove", "admin-1")

    assert outcome.resolved
    assert outcome.result == (
        "The shared text was removed from search. The document itself was not changed."
    )
    assert set(env.vs.collections["documents"]) == {private, f"system-{env.uid}"}
    assert env.pg.fetch_one("SELECT 1 AS x FROM file_index WHERE id = %s", (doc_id,))
    assert env.pg.fetch_one("SELECT 1 AS x FROM audit_log WHERE id = %s", (outcome.audit_id,))
    assert store.get_finding(finding["id"])["resolved_at"] is not None


def test_remove_keeps_shared_text_of_another_source_on_the_same_path(env) -> None:
    """The live copy's row has another path, so only its source id says it is live."""
    _live, live_id = _add_doc(env, "live.txt", chunk_count=1)
    _shared_row(env, _live, live_id)
    path = env.uploads / "both.txt"
    kept = _shared_chunks(env, path, live_id, prefix="kept")
    _shared_chunks(env, path, 987654, prefix="dead")
    finding = _leftover_finding(env)
    assert finding["detail"]["published_from"] == 987654

    actions.apply_action(finding, "remove", "admin-1")

    assert set(env.vs.collections["documents"]) == set(kept)


def test_remove_after_sharing_again_removes_nothing(env) -> None:
    path, doc_id = _add_doc(env, "again.txt", chunk_count=1)
    ids = _shared_chunks(env, path, doc_id)
    finding = _leftover_finding(env)
    _shared_row(env, path, doc_id)

    with pytest.raises(actions.IntegrityActionError) as exc:
        actions.apply_action(finding, "remove", "admin-1")

    assert (exc.value.status, exc.value.error) == (409, "finding_resolved")
    assert set(env.vs.collections["documents"]) == set(ids)


def test_remove_looks_again_under_the_document_lock(env, monkeypatch) -> None:
    """A share can finish between the re-check and the delete."""
    import contextlib

    path, doc_id = _add_doc(env, "race.txt", chunk_count=1)
    ids = _shared_chunks(env, path, doc_id)
    finding = _leftover_finding(env)
    locked = []

    @contextlib.contextmanager
    def lock(document_id, *, required=False):
        locked.append((document_id, required))
        _shared_row(env, path, doc_id)
        yield

    monkeypatch.setattr("services.share_lock.share_document_lock", lock)
    monkeypatch.setattr(actions, "share_document_lock", lock, raising=False)
    with pytest.raises(actions.IntegrityActionError) as exc:
        actions.apply_action(finding, "remove", "admin-1")
    assert exc.value.status == 409 and locked == [(doc_id, True)]
    assert set(env.vs.collections["documents"]) == set(ids)


def test_remove_that_leaves_text_behind_keeps_the_finding_open(env, monkeypatch) -> None:
    path, doc_id = _add_doc(env, "stuck.txt", chunk_count=1)
    _shared_chunks(env, path, doc_id)
    finding = _leftover_finding(env)
    monkeypatch.setattr(env.vs, "delete_where", lambda *a: None)
    with pytest.raises(actions.IntegrityActionError) as exc:
        actions.apply_action(finding, "remove", "admin-1")
    assert (exc.value.status, exc.value.error) == (502, "action_failed")
    assert store.get_finding(finding["id"])["resolved_at"] is None


@pytest.mark.parametrize("can_read_points", [True, False])
def test_recheck_of_leftover_shared_text(env, monkeypatch, can_read_points) -> None:
    path, doc_id = _add_doc(env, "re.txt", chunk_count=1)
    _shared_chunks(env, path, doc_id)
    finding = _leftover_finding(env)
    if not can_read_points:
        monkeypatch.setattr(env.vs, "retrieve_payloads", None)
    assert checks.recheck_many([finding]) == {finding["id"]: True}
    # a row found by id only: the fallback must carry published_from
    _shared_row(env, env.uploads / "elsewhere.txt", doc_id)
    assert checks.recheck_many([finding]) == {finding["id"]: False}


@pytest.mark.parametrize("can_read_points", [True, False])
def test_recheck_keeps_shared_text_that_was_only_partly_removed(
    env, monkeypatch, can_read_points
) -> None:
    path, doc_id = _add_doc(env, "half.txt", chunk_count=1)
    private = _private_chunk(env, path)
    ids = _shared_chunks(env, path, doc_id)
    finding = _leftover_finding(env)
    if not can_read_points:
        monkeypatch.setattr(env.vs, "retrieve_payloads", None)
    # the point the finding is re-checked by is gone, two others are not
    env.vs.delete("documents", finding["qdrant_point_id"])
    assert checks.recheck_many([finding]) == {finding["id"]: True}
    for pid in ids:
        env.vs.delete("documents", pid)
    assert checks.recheck_many([finding]) == {finding["id"]: False}
    assert private in env.vs.collections["documents"]
