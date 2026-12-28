# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-972 — a failed read never leaves a document with fewer searchable points.

New points are written first and stale ones pruned after the last upsert; a library
file is never quarantined; httpx errors are transient; a re-reading scan advances.
"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from adapters.qdrant_store import QdrantStore
from models.ingest import DocElement
from models.ingest import IngestResult
from PIL import Image
from services.chunking import Chunk
from services.point_ids import document_chunk_point_id
from tests._fakes import _matches_qdrant_filter
from tests.helpers.document_fixtures import require_module
from tests.helpers.ingest_harness import Harness

from services import inbox_look
from services import ingest as ing

USER = "alice"
EXISTING_V1 = {"id": 7, "file_hash": "same", "chunk_count": 3, "ingest_version": 1}


def _txt(tmp_path, text="hello world", name="a.txt"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


def _chunks(n):
    return [
        Chunk(
            text=f"chunk {i}",
            embed_text=f"chunk {i}",
            page_start=None,
            page_end=None,
            heading_path=(),
        )
        for i in range(n)
    ]


def _patch_chunks(monkeypatch, n):
    monkeypatch.setattr(ing, "chunk_elements", lambda els, count, **kw: _chunks(n))


def _same_hash(monkeypatch, path):
    monkeypatch.setattr(ing, "_file_hash", lambda p: "same")


def test_reread_extract_failure_keeps_old_points_and_row(monkeypatch, tmp_path):
    def boom(_p):
        raise ValueError("unreadable")

    h = Harness(monkeypatch, existing=dict(EXISTING_V1), extractors={".txt": boom})
    path = _txt(tmp_path)
    _same_hash(monkeypatch, path)
    with pytest.raises(ValueError):
        ing.ingest_file(path, user_id=USER, reread_older=True)
    assert h.events == []  # nothing deleted, nothing written
    assert h.file_index_writes() == []


def test_embed_failure_keeps_old_points(monkeypatch, tmp_path):
    h = Harness(monkeypatch, existing=dict(EXISTING_V1), extractors={".txt": lambda p: "hello"})
    path = _txt(tmp_path)
    _same_hash(monkeypatch, path)
    _patch_chunks(monkeypatch, 70)
    calls = {"n": 0}

    def fail(texts):
        calls["n"] += 1
        return httpx.ConnectError("down") if calls["n"] == 2 else None

    h.emb.fail = fail
    with pytest.raises(httpx.ConnectError):
        ing.ingest_file(path, user_id=USER, reread_older=True)
    assert not any(e[0] in ("upsert", "delete", "delete_where") for e in h.events)


def test_embed_timeout_halves_batch(monkeypatch, tmp_path):
    h = Harness(monkeypatch, existing=None, extractors={".txt": lambda p: "hello"})
    path = _txt(tmp_path)
    _patch_chunks(monkeypatch, 32)
    h.emb.fail = lambda texts: httpx.ReadTimeout("slow") if len(texts) > 8 else None
    res = ing.ingest_file(path, user_id=USER)
    assert res.chunk_count == 32
    assert [len(b) for b in h.emb.batches] == [32, 16, 8, 8, 16, 8, 8]
    # a text that times out alone is re-raised and nothing is written
    h2 = Harness(monkeypatch, existing=None, extractors={".txt": lambda p: "hello"})
    _patch_chunks(monkeypatch, 3)
    h2.emb.fail = lambda texts: httpx.ReadTimeout("slow")
    with pytest.raises(httpx.ReadTimeout):
        ing.ingest_file(path, user_id=USER)
    assert not any(e[0] == "upsert" for e in h2.events)


def test_upsert_runs_before_prune(monkeypatch, tmp_path):
    h = Harness(
        monkeypatch,
        existing={"file_hash": "old", "chunk_count": 2},
        extractors={".txt": lambda p: "x"},
    )
    path = _txt(tmp_path)
    _patch_chunks(monkeypatch, 2)
    ing.ingest_file(path, user_id=USER)
    kinds = [e[0] for e in h.events]
    last_upsert = max(i for i, k in enumerate(kinds) if k == "upsert")
    first_delete = min(i for i, k in enumerate(kinds) if k.startswith("delete"))
    assert kinds.index("embed") < kinds.index("upsert") and last_upsert < first_delete
    assert kinds.count("delete_where") == 3

    # external documents and email attachments use the same order
    h = Harness(monkeypatch, existing=None)
    monkeypatch.setattr(ing, "chunk_elements", lambda els, count, **kw: _chunks(2))
    ing.ingest_email_attachment(
        user_id=USER,
        source_id="s",
        signal_id="sig",
        part_index=0,
        filename="a.txt",
        content="hello there",
        prior_chunk_count=4,
    )
    kinds = [e[0] for e in h.events]
    assert max(i for i, k in enumerate(kinds) if k == "upsert") < min(
        i for i, k in enumerate(kinds) if k.startswith("delete")
    )
    # VERIFY-PLAN LUM-972: the legacy-id fallback deletes the indices not written (2, 3)
    assert kinds.count("delete") == 2

    # VERIFY-PLAN LUM-972: the external-document path (paperless) had no order test
    h = Harness(monkeypatch, existing=None)
    monkeypatch.setattr(ing, "chunk_elements", lambda els, count, **kw: _chunks(2))
    ing.ingest_external_document(
        user_id=USER,
        source_id="src",
        external_kind="paperless",
        external_document_id="42",
        content="hello there",
        poll_watermark="2026-11-24T00:00:00Z",
        stored_source_poll_cursor=None,
    )
    kinds = [e[0] for e in h.events]
    assert kinds.count("upsert") == 2
    assert max(i for i, k in enumerate(kinds) if k == "upsert") < min(
        i for i, k in enumerate(kinds) if k.startswith("delete")
    )


def _seed_old_points(h, path, n=5, scope="personal"):
    for i in range(n):
        h.vs.upsert(
            "documents",
            document_chunk_point_id(USER, path, i),
            [0.0],
            {
                "file_path": path,
                "chunk_index": i,
                "user_id": USER,
                "scope": scope,
                "text": f"old {i}",
            },
        )
    h.events.clear()
    h.vs.upserts = 0


def test_upsert_failure_keeps_document_searchable(monkeypatch, tmp_path):
    h = Harness(
        monkeypatch,
        existing={"file_hash": "old", "chunk_count": 5},
        extractors={".txt": lambda p: "x"},
    )
    path = _txt(tmp_path)
    _seed_old_points(h, path, 5)
    _patch_chunks(monkeypatch, 4)
    h.vs.fail_upsert_on = 3
    with pytest.raises(RuntimeError):
        ing.ingest_file(path, user_id=USER)
    assert not any(e[0].startswith("delete") for e in h.events)
    texts = {p["payload"]["chunk_index"]: p["payload"]["text"] for p in h.vs.points()}
    assert texts == {0: "chunk 0", 1: "chunk 1", 2: "old 2", 3: "old 3", 4: "old 4"}
    assert not [w for w in h.file_index_writes() if w[0].startswith("insert")]
    # a second read succeeds: exactly 4 points, all new
    h.vs.fail_upsert_on = None
    ing.ingest_file(path, user_id=USER)
    texts = sorted(p["payload"]["text"] for p in h.vs.points())
    assert texts == ["chunk 0", "chunk 1", "chunk 2", "chunk 3"]


def test_prune_removes_stale_and_shared_points(monkeypatch, tmp_path):
    h = Harness(
        monkeypatch,
        existing={"file_hash": "old", "chunk_count": 6},
        extractors={".txt": lambda p: "x"},
    )
    path = _txt(tmp_path)
    _seed_old_points(h, path, 6)
    h.vs.upsert(
        "documents",
        "shared-1",
        [0.0],
        {"file_path": path, "chunk_index": 0, "user_id": USER, "scope": "shared"},
    )
    h.vs.upsert(
        "documents",
        "other",
        [0.0],
        {"file_path": "/other.txt", "chunk_index": 1, "user_id": USER, "scope": "personal"},
    )
    _patch_chunks(monkeypatch, 3)
    # chunk 1 is blocked-high
    real = ing.sanitise_at_ingest

    def san(text, **kw):
        out = real(text, **kw)
        if text == "chunk 1":
            out = dict(out, blocked_high=True)
        return out

    monkeypatch.setattr(ing, "sanitise_at_ingest", san)
    ing.ingest_file(path, user_id=USER)
    left = {(p["id"], p["payload"]["chunk_index"], p["payload"]["scope"]) for p in h.vs.points()}
    ids = {i for i, _, _ in left}
    assert (
        document_chunk_point_id(USER, path, 0) in ids
        and document_chunk_point_id(USER, path, 2) in ids
    )
    assert document_chunk_point_id(USER, path, 1) not in ids
    assert not any(i == document_chunk_point_id(USER, path, k) for i in ids for k in (3, 4, 5))
    assert "shared-1" not in ids  # the shared copy goes (reproject rebuilds it)
    assert "other" in ids  # another document is untouched
    fresh = [p for p in h.vs.points() if p["payload"].get("text", "").startswith("chunk")]
    assert {p["payload"]["chunk_index"] for p in fresh} == {0, 2}


def test_filter_must_not_and_empty_must_refused():
    from qdrant_client.models import Filter

    f = QdrantStore._build_filter(
        {
            "must": [{"key": "user_id", "match": {"value": "a"}}],
            "must_not": [{"key": "chunk_index", "match": {"any": [0, 1]}}],
        }
    )
    assert isinstance(f, Filter) and f.must_not and len(f.must) == 1
    with pytest.raises(ValueError):
        QdrantStore._build_filter({"must_not": [{"key": "scope", "match": {"value": "personal"}}]})
    with pytest.raises(ValueError):
        QdrantStore._build_filter(
            {"must": [], "must_not": [{"key": "scope", "match": {"value": "x"}}]}
        )
    # the in-memory fake behaves the same way
    payload = {"user_id": "a", "chunk_index": 2}
    flt = {
        "must": [{"key": "user_id", "match": {"value": "a"}}],
        "must_not": [{"key": "chunk_index", "match": {"any": [0, 1]}}],
    }
    assert _matches_qdrant_filter(payload, flt)
    assert not _matches_qdrant_filter({"user_id": "a", "chunk_index": 1}, flt)
    with pytest.raises(ValueError):
        _matches_qdrant_filter(
            payload, {"must_not": [{"key": "chunk_index", "match": {"any": [2]}}]}
        )


def test_changed_file_now_empty_clears_and_updates(monkeypatch, tmp_path):
    h = Harness(
        monkeypatch,
        existing={"file_hash": "old", "chunk_count": 2},
        extractors={".txt": lambda p: ""},
    )
    path = _txt(tmp_path, "")
    res = ing.ingest_file(path, user_id=USER)
    assert res.chunk_count == 0 and not res.skipped
    assert any(e[0] == "delete_where" for e in h.events)
    ((sql, params),) = h.file_index_writes()
    assert "ingest_version = %s" in sql and ing.INGEST_VERSION in params


def test_embed_batches_of_32(monkeypatch, tmp_path):
    h = Harness(monkeypatch, existing=None, extractors={".txt": lambda p: "x"})
    _patch_chunks(monkeypatch, 70)
    ing.ingest_file(_txt(tmp_path), user_id=USER)
    assert [len(b) for b in h.emb.batches] == [32, 32, 6]


def _lib(tmp_path, names=("a.txt", "b.txt")):
    root = tmp_path / "lib"
    root.mkdir()
    for n in names:
        (root / n).write_text("content " + n, encoding="utf-8")
    return root


def test_folder_failure_never_quarantines(monkeypatch, tmp_path):
    root = _lib(tmp_path)

    def extract(p):
        if p.endswith("a.txt"):
            raise ValueError("corrupt")
        return "fine text"

    Harness(monkeypatch, existing=None, extractors={".txt": extract})
    quarantined = []
    monkeypatch.setattr(ing, "_quarantine_inbox_file", lambda *a, **k: quarantined.append(a))
    monkeypatch.setattr(ing, "wait_for_stable_file", lambda *a, **k: True)
    monkeypatch.setattr("services.index_bootstrap.begin_folder_scan", lambda **k: None)
    monkeypatch.setattr("services.index_bootstrap.report_folder_scan_progress", lambda **k: None)
    monkeypatch.setattr("services.index_bootstrap.complete_folder_scan", lambda **k: None)
    monkeypatch.setattr("services.projection.reproject_shared_on_reingest", lambda *a, **k: None)
    stats = ing.ingest_folder(str(root), user_id=USER)
    assert quarantined == []
    assert (root / "a.txt").exists()
    assert stats.errors == 1 and stats.ingested == 1


def test_inbox_failure_still_quarantines(monkeypatch, tmp_path):
    root = tmp_path / "inbox"
    root.mkdir()
    f = root / "bad.txt"
    f.write_text("x", encoding="utf-8")
    quarantined = []
    monkeypatch.setattr(ing, "_quarantine_inbox_file", lambda *a, **k: quarantined.append(k))
    monkeypatch.setattr(ing, "wait_for_stable_file", lambda *a, **k: True)
    monkeypatch.setattr(ing, "ingest_file", MagicMock(side_effect=ValueError("corrupt")))
    monkeypatch.setattr(inbox_look, "QUARANTINE_AFTER_S", 0)
    for n in (0, 0, 1):  # only the third failure moves the file (LUM-1189)
        assert (
            ing._ingest_file_safe(str(f), user_id=USER, containment_root=root, source="poll")
            is None
        )
        assert len(quarantined) == n


def _oversized_png(root):
    """A 50 MP PNG, over the image pixel cap (LUM-1053)."""
    root.mkdir()
    p = root / "huge.png"
    Image.new("L", (10000, 5000)).save(p, format="PNG")
    return p


def test_folder_rescan_when_image_over_pixel_cap_then_counted_error_and_next_file_ingested(
    monkeypatch, tmp_path
):
    require_module("pytesseract")
    from adapters import ocr_extractor

    root = tmp_path / "lib"
    huge = _oversized_png(root)
    (root / "b.txt").write_text("content b", encoding="utf-8")
    Harness(
        monkeypatch,
        existing=None,
        extractors={".png": ocr_extractor.extract_ocr, ".txt": lambda p: "fine text"},
    )
    quarantined = []
    monkeypatch.setattr(ing, "_quarantine_inbox_file", lambda *a, **k: quarantined.append(a))
    monkeypatch.setattr(ing, "wait_for_stable_file", lambda *a, **k: True)
    monkeypatch.setattr("services.index_bootstrap.begin_folder_scan", lambda **k: None)
    monkeypatch.setattr("services.index_bootstrap.report_folder_scan_progress", lambda **k: None)
    monkeypatch.setattr("services.index_bootstrap.complete_folder_scan", lambda **k: None)
    monkeypatch.setattr("services.projection.reproject_shared_on_reingest", lambda *a, **k: None)
    loads = []
    orig = Image.Image.load
    monkeypatch.setattr(
        Image.Image, "load", lambda self, *a, **k: (loads.append(1), orig(self, *a, **k))[1]
    )
    stats = ing.ingest_folder(str(root), user_id=USER)
    assert stats.errors == 1 and stats.ingested == 1
    assert quarantined == []
    assert huge.exists()
    assert loads == []


def test_inbox_when_image_over_pixel_cap_then_quarantined_with_plain_reason(monkeypatch, tmp_path):
    require_module("pytesseract")
    from adapters import ocr_extractor

    root = tmp_path / "inbox"
    huge = _oversized_png(root)
    Harness(monkeypatch, existing=None, extractors={".png": ocr_extractor.extract_ocr})
    quarantined = []
    monkeypatch.setattr(ing, "_quarantine_inbox_file", lambda *a, **k: quarantined.append(k))
    monkeypatch.setattr(ing, "wait_for_stable_file", lambda *a, **k: True)
    monkeypatch.setattr(inbox_look, "QUARANTINE_AFTER_S", 0)
    for _ in range(3):
        res = ing._ingest_file_safe(str(huge), user_id=USER, containment_root=root, source="poll")
        assert res is None
    (call,) = quarantined
    assert call["reason"].startswith("ImageTooLarge: image is 10000 by 5000 pixels")


def test_httpx_errors_are_transient():
    assert ing._is_transient_ingest_error(httpx.ReadTimeout("x"))
    assert ing._is_transient_ingest_error(httpx.ConnectError("x"))
    assert not ing._is_transient_ingest_error(ValueError("x"))


# --- the re-reading chain -----------------------------------------------------------


class _Clock:
    now = 0.0


@pytest.fixture()
def chain(monkeypatch, tmp_path):
    """A fake clock, the real throttle, and a recorder for continuation jobs."""
    clock = _Clock()
    clock.now = 0.0
    monkeypatch.setattr(ing.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(ing.time, "sleep", lambda s: setattr(clock, "now", clock.now + s))
    monkeypatch.setattr(ing.psutil, "cpu_percent", lambda interval=0.5: 10.0)
    jobs = []
    monkeypatch.setattr("services.batch_queue.enqueue", lambda **kw: jobs.append(kw) or len(jobs))
    scan = {"begin": 0, "complete": 0, "progress": []}
    monkeypatch.setattr(
        "services.index_bootstrap.begin_folder_scan",
        lambda **k: scan.__setitem__("begin", scan["begin"] + 1),
    )
    monkeypatch.setattr(
        "services.index_bootstrap.complete_folder_scan",
        lambda **k: scan.__setitem__("complete", scan["complete"] + 1),
    )
    monkeypatch.setattr(
        "services.index_bootstrap.report_folder_scan_progress",
        lambda **k: scan["progress"].append(k),
    )
    monkeypatch.setattr("services.projection.reproject_shared_on_reingest", lambda *a, **k: None)
    monkeypatch.setattr(ing.config, "get_extractors", lambda: {".txt": lambda p: "x"})
    monkeypatch.setattr(ing.config, "get_embedder", lambda: MagicMock())
    return clock, jobs, scan


def _make_tree(tmp_path, n):
    root = tmp_path / "lib"
    for i in range(n):
        d = root / f"d{i % 5}" / f"s{i % 3}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"f{i:03d}.txt").write_text("x", encoding="utf-8")
    return root


def test_reread_chain_covers_library_and_ends(monkeypatch, tmp_path, chain, caplog):
    clock, jobs, scan = chain
    root = _make_tree(tmp_path, 250)
    versions = {}  # file -> ingest_version; 50 files are already current
    all_files = sorted(str(p) for p in root.rglob("*.txt"))
    for i, f in enumerate(all_files):
        versions[f] = 2 if i % 5 == 0 else 1
    reads = []
    skips = []
    seq = []  # "read" / "skip" / "guard", in call order

    def fake_safe(
        path, *, user_id, containment_root, source, reread_older=False, count_tokens=None
    ):
        assert reread_older
        path = str(path)
        if versions[path] >= 2:
            skips.append(path)
            seq.append("skip")
            return IngestResult(file_path=path, chunk_count=0, skipped=True)
        reads.append(path)
        seq.append("read")
        versions[path] = 2
        clock.now += 7.0
        return IngestResult(file_path=path, chunk_count=1)

    monkeypatch.setattr(ing, "_ingest_file_safe", fake_safe)
    guard_calls = []
    real_wait = ing._PerformanceGuard.wait_if_needed
    monkeypatch.setattr(
        ing._PerformanceGuard,
        "wait_if_needed",
        lambda self: (guard_calls.append(1), seq.append("guard"), real_wait(self))[2],
    )
    with caplog.at_level(logging.INFO):
        ing.ingest_folder(str(root), user_id=USER, reread_older=True)
        slices = 1
        while jobs:
            payload = jobs.pop(0)["payload"]
            assert payload["reread_older"] is True and payload["path"] == str(root.resolve())
            assert not Path(payload["resume_after"]).is_absolute()
            ing.ingest_folder(
                payload["path"],
                user_id=USER,
                reread_older=True,
                resume_after=payload["resume_after"],
            )
            slices += 1
            assert slices <= 250
    assert sorted(reads) == sorted(f for f in all_files if f not in set(skips))
    assert len(reads) == len(set(reads)) == 200
    assert slices > 1
    assert any("ingest_folder_reread_done" in r.message for r in caplog.records)
    assert scan["begin"] == 1 and scan["complete"] == 1
    # VERIFY-PLAN LUM-972: the throttle runs only right after a file that was read, so the
    # 50 current (v2) files are skipped without paying for it.
    assert guard_calls
    assert all(seq[i - 1] == "read" for i, e in enumerate(seq) if e == "guard")


def test_guard_only_before_read_files(monkeypatch, tmp_path, chain):
    clock, jobs, scan = chain
    root = _make_tree(tmp_path, 30)
    waits = []
    monkeypatch.setattr(ing._PerformanceGuard, "wait_if_needed", lambda self: waits.append(1))
    skipped = lambda path, **k: IngestResult(file_path=str(path), chunk_count=0, skipped=True)  # noqa: E731
    monkeypatch.setattr(ing, "_ingest_file_safe", skipped)
    ing.ingest_folder(str(root), user_id=USER)
    assert waits == []  # 30 hash-skipped files never wait
    state = {"n": 0}

    def alternate(path, **k):
        state["n"] += 1
        return IngestResult(file_path=str(path), chunk_count=1, skipped=state["n"] % 6 != 0)

    monkeypatch.setattr(ing, "_ingest_file_safe", alternate)
    ing.ingest_folder(str(root), user_id=USER)
    assert len(waits) == 4  # reads at files 6,12,18,24,30: only the file after each read waits


def test_resume_cursor_skips_without_hashing(monkeypatch, tmp_path, chain):
    root = tmp_path / "lib"
    for rel in ("a/x.txt", "b/c.txt", "b/d.txt", "e.txt"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x", encoding="utf-8")
    seen = []
    monkeypatch.setattr(
        ing,
        "_ingest_file_safe",
        lambda path, **k: (
            seen.append(Path(path).relative_to(root.resolve()).as_posix())
            or IngestResult(file_path=str(path), chunk_count=0, skipped=True)
        ),
    )
    ing.ingest_folder(str(root), user_id=USER, resume_after="b/c.txt")
    assert seen == ["b/d.txt", "e.txt"]
    seen.clear()
    ing.ingest_folder(str(root), user_id=USER, resume_after="b/cx.txt")  # a deleted cursor file
    assert seen == ["b/d.txt", "e.txt"]
    from services.batch_handlers.ingest_folder import IngestFolderPayload

    for bad in ("../x", "/etc", "a/../b"):
        with pytest.raises(ValueError):
            IngestFolderPayload(path="/lib", resume_after=bad)
    assert IngestFolderPayload(path="/lib").reread_older is False


def test_reread_chain_with_ollama_down_ends(monkeypatch, tmp_path, chain, caplog):
    clock, jobs, scan = chain
    root = _make_tree(tmp_path, 12)

    def down(path, **k):
        clock.now += 100.0
        ing._transient_ingest_failures += 1  # what _ingest_file_safe does on a transient error
        return None  # file left in place

    monkeypatch.setattr(ing, "_ingest_file_safe", down)
    with caplog.at_level(logging.INFO):
        ing.ingest_folder(str(root), user_id=USER, reread_older=True)
        n = 1
        while jobs:
            p = jobs.pop(0)["payload"]
            ing.ingest_folder(
                p["path"], user_id=USER, reread_older=True, resume_after=p["resume_after"]
            )
            n += 1
            assert n <= 12
    assert any("transient=" in r.message and r.levelno == logging.WARNING for r in caplog.records)


def test_first_scan_is_sliced_and_its_continuation_stays_plain(monkeypatch, tmp_path, chain):
    clock, jobs, scan = chain
    root = _make_tree(tmp_path, 3)

    def slow(path, **k):
        clock.now += 1000.0
        return IngestResult(file_path=str(path), chunk_count=1)

    monkeypatch.setattr(ing, "_ingest_file_safe", slow)
    stats = ing.ingest_folder(str(root), user_id=USER)
    assert stats.ingested == 1
    (job,) = jobs
    assert job["payload"]["reread_older"] is False and job["payload"]["resume_after"]


def test_none_results_that_are_not_transient_do_not_warn(monkeypatch, tmp_path, chain, caplog):
    clock, jobs, scan = chain
    root = _make_tree(tmp_path, 3)
    monkeypatch.setattr(ing, "_ingest_file_safe", lambda path, **k: None)  # e.g. oversized files
    with caplog.at_level(logging.INFO):
        ing.ingest_folder(str(root), user_id=USER, reread_older=True)
    assert not any(
        r.levelno == logging.WARNING and "transient" in r.message for r in caplog.records
    )


def test_failed_and_unread_files_keep_the_throttle_on(monkeypatch, tmp_path, chain):
    """A file that failed after extraction (OCR already ran) must not let the next one
    skip the throttle."""
    clock, jobs, scan = chain
    root = _make_tree(tmp_path, 4)
    waits = []
    monkeypatch.setattr(ing._PerformanceGuard, "wait_if_needed", lambda self: waits.append(1))
    outcomes = iter([RuntimeError("boom"), None, RuntimeError("boom"), None])

    def fake(path, **k):
        o = next(outcomes)
        if isinstance(o, Exception):
            raise o
        return o

    monkeypatch.setattr(ing, "_ingest_file_safe", fake)
    ing.ingest_folder(str(root), user_id=USER)
    assert len(waits) == 3  # every file after the first waits


def test_partial_ocr_never_replaces_a_complete_old_index(monkeypatch, tmp_path):
    from models.ingest import ExtractResult

    def partial(p):
        return ExtractResult(
            elements=[DocElement(kind="paragraph", text="page one only")],
            ocr_pages=1,
            ocr_pages_skipped=9,
        )

    # unchanged file, re-read under a page cap: the old index stays
    h = Harness(monkeypatch, existing=dict(EXISTING_V1), extractors={".txt": partial})
    path = _txt(tmp_path)
    _same_hash(monkeypatch, path)
    res = ing.ingest_file(path, user_id=USER, reread_older=True)
    assert res.skipped is True
    assert h.events == [] and h.file_index_writes() == []
    # every page failed (nothing read): the document does not leave search
    h = Harness(
        monkeypatch,
        existing={"file_hash": "old", "chunk_count": 3, "ingest_version": 1},
        extractors={".txt": lambda p: ExtractResult(elements=[], ocr_pages=0, ocr_pages_skipped=9)},
    )
    res = ing.ingest_file(path, user_id=USER)
    assert res.skipped is True
    assert h.events == [] and h.file_index_writes() == []
    # a CHANGED file with some readable pages is still indexed, below the current version
    h = Harness(
        monkeypatch,
        existing={"id": 7, "file_hash": "old", "chunk_count": 3, "ingest_version": 2},
        extractors={".txt": partial},
    )
    res = ing.ingest_file(path, user_id=USER)
    assert not res.skipped and res.chunk_count >= 1
    ((sql, params),) = h.file_index_writes()
    assert sql.startswith("update file_index set file_hash")  # by id: a re-read
    assert params[-3:] == (1, True, 7)


# ── a failed extraction never drops a document's links (LUM-977 step 4) ──────


def test_document_reingest_failure_keeps_links(monkeypatch, caplog):
    from services import document_entity_cascade
    from services import entities as entity_service
    from services import ingest

    touched: list[str] = []
    seen: dict = {}

    def _fails(text, *, user_id=None, strict=False):
        seen["strict"] = strict
        raise entity_service.EntityExtractionFailed("entity extraction: model call failed")

    monkeypatch.setattr(entity_service, "extract_entities", _fails)
    monkeypatch.setattr(entity_service, "store_entities", lambda *a, **k: touched.append("store"))
    monkeypatch.setattr(
        document_entity_cascade,
        "prune_stale_document_entity_relations",
        lambda *a, **k: touched.append("prune"),
    )
    monkeypatch.setattr(ingest.hooks, "fire_background", lambda *a, **k: None)

    removed = ingest._emit_document_ingested_and_entities(
        logical_path="/data/a.pdf", chunk_count_written=1, user_id="alice", text="secret words"
    )

    assert removed == [] and touched == []
    assert seen == {"strict": True}
    assert "secret words" not in caplog.text


def test_document_cut_off_extraction_stores_but_never_prunes(monkeypatch, caplog):
    from services import document_entity_cascade
    from services import entities as entity_service
    from services import ingest

    kept = [object()]
    stored: list = []
    pruned: list = []

    def _cut_off(text, *, user_id=None, strict=False):
        raise entity_service.EntityExtractionCutOff(kept)

    monkeypatch.setattr(entity_service, "extract_entities", _cut_off)
    monkeypatch.setattr(
        entity_service, "store_entities", lambda found, **k: stored.append((found, k)) or ["e1"]
    )
    monkeypatch.setattr(
        document_entity_cascade,
        "prune_stale_document_entity_relations",
        lambda *a, **k: pruned.append(a),
    )
    monkeypatch.setattr(ingest.hooks, "fire_background", lambda *a, **k: None)

    removed = ingest._emit_document_ingested_and_entities(
        logical_path="/data/a.pdf", chunk_count_written=1, user_id="alice", text="secret words"
    )

    assert removed == [] and pruned == []
    assert [found for found, _ in stored] == [kept]
    assert stored[0][1]["evidence_id"] == "/data/a.pdf" and stored[0][1]["user_id"] == "alice"
    assert "secret words" not in caplog.text


def test_reread_of_a_document_from_before_sign_in_leaves_one_point_per_chunk(monkeypatch, tmp_path):
    """The points moved to the account but kept the ids of the ``default`` user (LUM-31)."""
    h = Harness(monkeypatch, existing=dict(EXISTING_V1), extractors={".txt": lambda p: "hello"})
    path = _txt(tmp_path)
    _same_hash(monkeypatch, path)
    _patch_chunks(monkeypatch, 3)
    for i in range(3):
        h.vs.upsert(
            "documents",
            document_chunk_point_id("default", path, i),
            [0.0, 1.0],
            {"file_path": path, "chunk_index": i, "user_id": USER, "scope": "personal"},
        )

    ing.ingest_file(path, user_id=USER, reread_older=True)

    assert sorted(p["id"] for p in h.vs.points()) == sorted(
        document_chunk_point_id(USER, path, i) for i in range(3)
    )
