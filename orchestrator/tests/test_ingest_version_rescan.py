# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-972 — ``ingest_version`` and the admin Rescan's one-off re-read."""

from __future__ import annotations

import inspect
import logging

import pytest
from fastapi.testclient import TestClient
from models.ingest import DocElement
from models.ingest import IngestResult
from tests.helpers.ingest_harness import Harness

from services import ingest as ing

USER = "alice"


def _row(version=None, chunks=3):
    row = {"id": 7, "file_hash": "same", "chunk_count": chunks}
    if version is not None:
        row["ingest_version"] = version
    return row


def _file(tmp_path):
    p = tmp_path / "a.txt"
    p.write_text("hello world", encoding="utf-8")
    return str(p)


def _rereads(h):
    """The writes of a re-read: the whole row, by id."""
    return [w for w in h.file_index_writes() if w[0].startswith("update file_index set file_hash")]


@pytest.fixture(autouse=True)
def same_hash(monkeypatch):
    monkeypatch.setattr(ing, "_file_hash", lambda p: "same")


def test_unchanged_v1_row_reread_only_with_flag(monkeypatch, tmp_path):
    h = Harness(monkeypatch, existing=_row(1), extractors={".txt": lambda p: "hello world"})
    path = _file(tmp_path)
    assert ing.ingest_file(path, user_id=USER).skipped is True
    assert h.events == []
    res = ing.ingest_file(path, user_id=USER, reread_older=True)
    assert not res.skipped and res.chunk_count >= 1
    ((sql, params),) = [
        w for w in h.file_index_writes() if w[0].startswith("update file_index set file_hash")
    ]
    assert ing.INGEST_VERSION in params


def test_unchanged_current_row_skipped_even_with_flag(monkeypatch, tmp_path):
    current = _row(ing.INGEST_VERSION)
    Harness(monkeypatch, existing=current, extractors={".txt": lambda p: "hello world"})
    path = _file(tmp_path)
    assert ing.ingest_file(path, user_id=USER, reread_older=True).skipped is True
    # an old-shaped row without the column is version 1: re-read, no KeyError
    Harness(monkeypatch, existing=_row(None), extractors={".txt": lambda p: "hello world"})
    assert not ing.ingest_file(path, user_id=USER, reread_older=True).skipped


def test_unchanged_v2_row_reread_with_flag_after_lum1052(monkeypatch, tmp_path):
    assert ing.INGEST_VERSION > 2  # reads by 0.15.0-0.16.1 are recovered by a Rescan
    h = Harness(monkeypatch, existing=_row(2), extractors={".txt": lambda p: "hello world"})
    res = ing.ingest_file(_file(tmp_path), user_id=USER, reread_older=True)
    assert not res.skipped
    ((sql, params),) = [
        w for w in h.file_index_writes() if w[0].startswith("update file_index set file_hash")
    ]
    assert ing.INGEST_VERSION in params


def test_partial_ocr_written_below_current_version(monkeypatch, tmp_path, caplog):
    results = iter(
        [
            __import__("models.ingest", fromlist=["ExtractResult"]).ExtractResult(
                elements=[DocElement(kind="paragraph", text="page one text")],
                ocr_pages=3,
                ocr_pages_skipped=2,
            ),
            __import__("models.ingest", fromlist=["ExtractResult"]).ExtractResult(
                elements=[DocElement(kind="paragraph", text="page one text")],
                ocr_pages=5,
                ocr_pages_skipped=0,
            ),
        ]
    )
    h = Harness(monkeypatch, existing=None, extractors={".txt": lambda p: next(results)})
    path = _file(tmp_path)
    with caplog.at_level(logging.WARNING):
        ing.ingest_file(path, user_id=USER)
    ((sql, params),) = [w for w in h.file_index_writes() if w[0].startswith("insert")]
    assert params[-2:] == (1, True)  # ingest_version 1, ocr_used True
    assert sum("ingest_partial_ocr" in r.message for r in caplog.records) == 1
    # the next re-reading read, complete this time, writes the current version
    h.ms.fetch_one.return_value = _row(1)
    h.ms.execute.reset_mock()
    h.ms.fetch_one.reset_mock()
    ing.ingest_file(path, user_id=USER, reread_older=True)
    ((sql, params),) = [
        w for w in h.file_index_writes() if w[0].startswith("update file_index set file_hash")
    ]
    assert params[-3:] == (ing.INGEST_VERSION, True, 7)  # by id


def test_rescan_route_sets_reread_older(monkeypatch, tmp_path):
    from routes import data

    seen = {}
    monkeypatch.setattr(
        data,
        "enqueue_library_rescan",
        lambda **kw: seen.update(kw) or ing.LibraryRescanResult(queued=["/lib"]),
    )
    monkeypatch.setattr(data.config, "get_configured_ingest_paths", lambda: [str(tmp_path)])
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(data.router)
    r = TestClient(app).post("/ingest")
    assert r.status_code == 200, r.text
    assert seen["reread_older"] is True


def test_initial_scan_does_not_reread(monkeypatch):
    assert inspect.signature(ing.enqueue_library_rescan).parameters["reread_older"].default is False
    seen = {}
    monkeypatch.setattr(ing, "_initial_ingest_scan_enqueued", False)
    monkeypatch.setattr(ing.config, "get_ingest_paths_watch_enabled", lambda: True)
    monkeypatch.setattr(ing.config, "get_ingest_paths_owner_user_id", lambda: USER)
    monkeypatch.setattr(
        ing,
        "enqueue_library_rescan",
        lambda **kw: seen.update(kw) or ing.LibraryRescanResult(queued=["/lib"]),
    )
    assert ing.enqueue_initial_ingest_scan() is True
    assert seen == {"owner_user_id": USER}  # no reread_older: the start-up scan never re-reads
    monkeypatch.setattr(ing, "_initial_ingest_scan_enqueued", False)


def _rescan_env(monkeypatch, tmp_path, inflight_sql_sink):
    root = tmp_path / "lib"
    root.mkdir(exist_ok=True)
    monkeypatch.setattr(ing.config, "get_configured_ingest_paths", lambda: [str(root)])
    enq = []
    monkeypatch.setattr("services.batch_queue.enqueue", lambda **kw: enq.append(kw) or 1)
    monkeypatch.setattr("services.index_bootstrap.mark_scan_queued", lambda: None)
    resolved = str(root.resolve())

    class MS:
        def __init__(self, rows):
            self.rows = rows

        def fetch_all(self, sql, params):
            inflight_sql_sink.append(sql)
            if "payload->>'reread_older' = 'true'" in sql:
                return [r for r in self.rows if r.get("reread_older")]
            return self.rows

    return resolved, enq, MS


def test_reread_rescan_not_coalesced_with_plain_scan(monkeypatch, tmp_path):
    sqls = []
    resolved, enq, MS = _rescan_env(monkeypatch, tmp_path, sqls)
    # a pending start-up scan (no flag) does not swallow a re-reading Rescan
    monkeypatch.setattr(ing.config, "get_metadata_store", lambda: MS([{"path": resolved}]))
    res = ing.enqueue_library_rescan(owner_user_id=USER, reread_older=True)
    assert res.queued == [resolved] and res.already_queued == []
    assert "payload->>'reread_older' = 'true'" in sqls[-1]
    assert enq[-1]["payload"] == {"path": resolved, "reread_older": True}
    # a pending re-reading job does coalesce
    monkeypatch.setattr(
        ing.config, "get_metadata_store", lambda: MS([{"path": resolved, "reread_older": True}])
    )
    res = ing.enqueue_library_rescan(owner_user_id=USER, reread_older=True)
    assert res.already_queued == [resolved] and res.queued == []
    # without the flag the SQL is today's SQL
    ing.enqueue_library_rescan(owner_user_id=USER)
    assert "reread_older" not in sqls[-1]


def test_ingest_folder_handler_passes_flag(monkeypatch, tmp_path):
    import importlib

    mod = importlib.import_module("services.batch_handlers.ingest_folder")
    calls = []
    monkeypatch.setattr(mod, "ingest_folder", lambda path, **kw: calls.append(kw))
    monkeypatch.setattr(mod.config, "get_configured_ingest_paths", lambda: [str(tmp_path)])
    monkeypatch.setattr(mod.config, "get_ingest_paths_owner_user_id", lambda: "")
    mod.handle(
        user_id=USER,
        payload=mod.IngestFolderPayload(path=str(tmp_path), reread_older=True),
        job_id=1,
    )
    mod.handle(user_id=USER, payload=mod.IngestFolderPayload(path=str(tmp_path)), job_id=2)
    assert [c["reread_older"] for c in calls] == [True, False]
    assert mod.IngestFolderPayload.model_validate({"path": "/x"}).reread_older is False


def test_ingest_folder_reprojects_shared_after_reread(monkeypatch, tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    (root / "a.txt").write_text("x", encoding="utf-8")
    (root / "b.txt").write_text("y", encoding="utf-8")
    monkeypatch.setattr(ing.config, "get_extractors", lambda: {".txt": lambda p: "x"})
    monkeypatch.setattr(ing.config, "get_embedder", lambda: object())
    for name in ("begin_folder_scan", "report_folder_scan_progress", "complete_folder_scan"):
        monkeypatch.setattr(f"services.index_bootstrap.{name}", lambda **k: None)
    monkeypatch.setattr(ing._PerformanceGuard, "wait_if_needed", lambda self: None)
    calls = []

    def fake(path, **kw):
        if str(path).endswith("a.txt"):
            return IngestResult(
                file_path=str(path), chunk_count=1, removed_document_entity_ids=["e1"]
            )
        return IngestResult(file_path=str(path), chunk_count=0, skipped=True)

    monkeypatch.setattr(ing, "_ingest_file_safe", fake)
    monkeypatch.setattr(
        "services.projection.reproject_shared_on_reingest",
        lambda uid, fp, **kw: calls.append((uid, fp, kw)),
    )
    stats = ing.ingest_folder(str(root), user_id=USER)
    assert [(c[0], c[1].endswith("a.txt"), c[2]) for c in calls] == [
        (USER, True, {"removed_entity_ids": ["e1"]})
    ]
    assert stats.ingested == 1
    # a reproject that raises must not end the scan
    monkeypatch.setattr(
        "services.projection.reproject_shared_on_reingest",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert ing.ingest_folder(str(root), user_id=USER).ingested == 1


def test_count_tokens_is_resolved_once_per_scan(monkeypatch, tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    for n in "abc":
        (root / f"{n}.txt").write_text(n, encoding="utf-8")
    monkeypatch.setattr(ing.config, "get_extractors", lambda: {".txt": lambda p: "x"})
    monkeypatch.setattr(ing.config, "get_embedder", lambda: object())
    for name in ("begin_folder_scan", "report_folder_scan_progress", "complete_folder_scan"):
        monkeypatch.setattr(f"services.index_bootstrap.{name}", lambda **k: None)
    monkeypatch.setattr(ing._PerformanceGuard, "wait_if_needed", lambda self: None)
    resolved = []
    counter = lambda s: 1  # noqa: E731
    monkeypatch.setattr(ing, "resolve_token_counter", lambda e: resolved.append(e) or counter)
    seen = []
    monkeypatch.setattr(
        ing,
        "_ingest_file_safe",
        lambda path, **kw: (
            seen.append(kw["count_tokens"])
            or IngestResult(file_path=str(path), chunk_count=0, skipped=True)
        ),
    )
    ing.ingest_folder(str(root), user_id=USER)
    assert len(resolved) == 1 and seen == [counter] * 3
