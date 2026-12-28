# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``POST /settings/prune`` refuses while a data folder is not mounted (LUM-970).

With a lost mount every indexed file looks gone, so an unguarded prune would delete
the household's whole index in one call. The route is a plain function, called
directly here; who may call it is covered by ``test_auth_phase2.py``.
"""

from __future__ import annotations

import json

import pytest
from models.api_v1 import AdminDiagnosticsWarning
from models.api_v1 import DataFolderStatusItem
from routes import admin

import config
from services import data_folders


class _Store:
    def __init__(self, rows):
        self.rows = rows
        self.executed: list[tuple[str, tuple | None]] = []
        self.settings: dict[str, str] = {"pending_prune": "true"}

    def fetch_all(self, query, params=None):
        return list(self.rows)

    def fetch_one(self, query, params=None):
        return None

    def execute(self, query, params=None):
        self.executed.append((query, params))


class _Vectors:
    def __init__(self):
        self.deleted: list[tuple] = []

    def delete_where(self, collection, flt):
        self.deleted.append((collection, flt))


def _item(status: str = "ok") -> DataFolderStatusItem:
    return DataFolderStatusItem(
        id="uploads",
        label="Uploaded documents",
        path="/workspace/uploads",
        status=status,
        host_hint="WORKSPACE_HOST_DIR",
    )  # type: ignore[arg-type]


@pytest.fixture
def stores(monkeypatch):
    store = _Store([{"file_path": "/workspace/uploads/u/gone.txt", "chunk_count": 3}])
    vs = _Vectors()
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setitem(config._instances, "vector_store", vs)
    puts: list[dict] = []
    monkeypatch.setattr(admin, "put_settings", lambda _s, values: puts.append(values))
    return store, vs, puts


@pytest.mark.parametrize(
    "live",
    [
        ([_item("missing")], []),
        ([_item("ok")], [AdminDiagnosticsWarning(code="library_folder_missing", message="x")]),
        ([_item("ok")], [AdminDiagnosticsWarning(code="data_folder_problem", message="x")]),
        ([], []),  # fail-soft: the check itself failed
    ],
    ids=["folder-missing", "library-empty", "problem-warning", "check-failed"],
)
def test_prune_refuses_while_folder_not_ok(stores, monkeypatch, live) -> None:
    store, vs, puts = stores
    monkeypatch.setattr(data_folders, "live_status", lambda: live)
    resp = admin.prune_index()
    assert resp.status_code == 409
    body = json.loads(resp.body)
    assert body["error"] == "data_folder_problem"
    assert "nothing was removed" in body["message"]
    assert vs.deleted == [] and store.executed == []
    assert puts == []  # pending_prune stays set so the dashboard retries


def test_prune_runs_when_all_ok(stores, monkeypatch) -> None:
    store, vs, puts = stores
    monkeypatch.setattr(data_folders, "live_status", lambda: ([_item("ok")], []))
    result = admin.prune_index()
    assert result == {"pruned_files": 1, "pruned_chunks": 3}
    assert len(vs.deleted) == 1
    assert any("DELETE FROM file_index" in q for q, _ in store.executed)
    assert puts == [{"pending_prune": "", "ingest_paths": ""}]


def test_prune_keeps_paperless_mail_and_imported_documents(stores, monkeypatch) -> None:
    """They never had a file here, so a missing file says nothing about them."""
    store, vs, _puts = stores
    store.rows = [
        {"file_path": "paperless://s/documents/1", "chunk_count": 1},
        {"file_path": "email-attachment://s/sig/0", "chunk_count": 1},
        {"file_path": "imported://7/scan.pdf", "chunk_count": 1},
        {"file_path": "/workspace/uploads/u/gone.txt", "chunk_count": 3},
    ]
    monkeypatch.setattr(data_folders, "live_status", lambda: ([_item("ok")], []))

    assert admin.prune_index() == {"pruned_files": 1, "pruned_chunks": 3}

    deleted = [f["must"][0]["match"]["value"] for _c, f in vs.deleted]
    assert deleted == ["/workspace/uploads/u/gone.txt"]
