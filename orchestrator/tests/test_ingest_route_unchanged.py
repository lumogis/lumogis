# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — ``POST /api/v1/ingest/upload`` answers exactly as before the helper lift.

The storage helpers and the streaming loop moved to ``services/upload_storage.py``; the
status codes AND the detail strings of the Library upload must not change.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import config


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKSPACE_PATH", str(tmp_path / "workspace"))
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(tmp_path / "uploads"))
    import main

    with TestClient(main.app) as c:
        yield c


def _files(tmp_path: Path) -> list[Path]:
    root = tmp_path / "uploads"
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def test_upload_when_unsupported_extension_then_415_with_the_same_detail(client):
    r = client.post("/api/v1/ingest/upload", files={"file": ("a.exe", b"MZ", "application/x")})
    assert r.status_code == 415
    assert r.json()["detail"] == "unsupported file extension: .exe"


def test_upload_when_no_extension_then_415_names_none(client):
    r = client.post("/api/v1/ingest/upload", files={"file": ("README", b"hi", "text/plain")})
    assert r.status_code == 415 and r.json()["detail"] == "unsupported file extension: (none)"


def test_upload_when_over_cap_then_413_with_the_same_detail_and_no_partial_file(
    client, monkeypatch, tmp_path
):
    monkeypatch.setattr(config, "get_inbox_max_file_bytes", lambda: 5)
    r = client.post(
        "/api/v1/ingest/upload", files={"file": ("big.txt", b"123456789", "text/plain")}
    )
    assert r.status_code == 413
    assert r.json()["detail"] == "file exceeds maximum upload size"
    assert _files(tmp_path) == []


def test_upload_when_empty_then_422_file_is_required_and_no_file_left(client, tmp_path):
    r = client.post("/api/v1/ingest/upload", files={"file": ("empty.txt", b"", "text/plain")})
    assert r.status_code == 422 and r.json()["detail"] == "file is required"
    assert _files(tmp_path) == []


def test_upload_when_write_fails_then_500_failed_to_store_and_no_file_left(
    client, monkeypatch, tmp_path
):
    import errno

    real_open = Path.open

    class _Broken:
        def __init__(self, fh):
            self._fh = fh

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._fh.close()
            return False

        def write(self, data):
            raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(
        Path,
        "open",
        lambda self, mode="r", *a, **k: (
            _Broken(real_open(self, mode, *a, **k))
            if "w" in mode
            else real_open(self, mode, *a, **k)
        ),
    )
    r = client.post("/api/v1/ingest/upload", files={"file": ("a.txt", b"hello", "text/plain")})
    monkeypatch.setattr(Path, "open", real_open)
    assert r.status_code == 500 and r.json()["detail"] == "failed to store upload"
    assert _files(tmp_path) == []


def test_upload_when_valid_then_202_and_file_stored_under_member_with_the_same_job_payload(
    client, monkeypatch, tmp_path
):
    enqueued: list[dict] = []

    def capture(*, user_id, kind, payload, run_after=None):
        enqueued.append({"user_id": user_id, "kind": kind, "payload": payload})
        return 42

    monkeypatch.setattr("services.batch_queue.enqueue", capture)
    monkeypatch.setattr("services.ingest_progress.update_ingest_job_progress", lambda **kw: None)
    r = client.post(
        "/api/v1/ingest/upload", files={"file": ("../../note.txt", b"hello", "text/plain")}
    )
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "queued" and body["job_id"] == 42
    [stored] = _files(tmp_path)
    assert stored.name == f"{body['file_id']}_note.txt" and stored.read_bytes() == b"hello"
    [job] = enqueued
    assert job["kind"] == "ingest_upload"
    assert job["payload"] == {
        "stored_path": str(stored),
        "file_id": body["file_id"],
        "original_filename": "../../note.txt",
    }


def test_the_old_private_helper_names_still_resolve():
    from routes.api_v1 import ingest

    assert ingest._sanitize_upload_basename("../../x.pdf") == "x.pdf"
    assert callable(ingest._stored_upload_path)
