# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/admin/integrity`` routes and actions (LUM-970 Pass 2), hermetic.

The report store is replaced by an in-memory stand-in and the owner services
(``purge_document``, ``reingest_document``, ``delete_capture_attachment``) by
spies; the real SQL of the store and producers runs in
``tests/integration/test_integrity_postgres.py``. Who may call the routes (401 and
403) is pinned in ``test_auth_phase2.py``.
"""

from __future__ import annotations

import csv
import io
from contextlib import contextmanager
from datetime import datetime
from datetime import timezone
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from services.integrity import actions
from services.integrity import checks
from services.integrity import export
from services.integrity import runner
from services.integrity import store
from services.memory_purge import PurgeResult
from tests.integrity_fakes import FakeVectorStore

import config
from services import captures
from services import data_folders
from services import document_purge
from services import documents
from services import media_storage

NOW = datetime(2026, 11, 24, 4, 30, tzinfo=timezone.utc)


class FakeReport:
    """In-memory stand-in for ``services.integrity.store``."""

    def __init__(self) -> None:
        self.findings: dict[int, dict] = {}
        self.run: dict | None = None
        self.running = False
        self.patches: list[tuple[int, dict]] = []

    def add(self, **kw) -> dict:
        n = len(self.findings) + 1
        row = {
            "id": n,
            "kind": "file_untracked",
            "area": "uploads",
            "ref": f"ref-{n}",
            "path": None,
            "file_index_id": None,
            "capture_attachment_id": None,
            "capture_id": None,
            "qdrant_collection": None,
            "qdrant_point_id": None,
            "user_id": "u1",
            "detail": {},
            "first_seen_at": NOW,
            "last_seen_at": NOW,
            "last_run_id": 1,
            "resolved_at": None,
        }
        row.update(kw)
        self.findings[n] = row
        return row

    # -- store API
    def get_finding(self, fid):
        return self.findings.get(fid)

    def list_findings(self, *, kind=None, area=None, status="open", limit=50, cursor=None):
        rows = sorted(self.findings.values(), key=lambda r: -r["id"])
        rows = [r for r in rows if (r["resolved_at"] is None) == (status == "open")]
        if kind:
            rows = [r for r in rows if r["kind"] == kind]
        if area:
            rows = [r for r in rows if r["area"] == area]
        if cursor is not None:
            rows = [r for r in rows if r["id"] < cursor]
        return rows[:limit]

    def mark_resolved(self, fid, patch=None):
        self.findings[fid]["resolved_at"] = NOW
        self.findings[fid]["detail"] = {**self.findings[fid]["detail"], **(patch or {})}

    def patch_detail(self, fid, patch):
        self.patches.append((fid, patch))
        self.findings[fid]["detail"] = {**self.findings[fid]["detail"], **patch}

    def open_counts(self):
        out = {
            k: 0
            for k in (
                "file_untracked",
                "file_missing",
                "document_no_vectors",
                "vectors_orphaned",
                "checksum_mismatch",
            )
        }
        for r in self.findings.values():
            if r["resolved_at"] is None:
                out[r["kind"]] += 1
        return out

    def last_run(self):
        return self.run

    def is_running(self):
        return self.running

    def get_checksum_cursor(self):
        return store.ChecksumCursor()


class RouteStore:
    """Metadata store for the few lookups the actions make at action time."""

    def __init__(self) -> None:
        self.file_rows: dict[int, dict] = {}
        self.attachments: dict[str, dict] = {}

    def fetch_one(self, query, params=None):
        q = " ".join(query.split())
        if "FROM file_index WHERE id = %s AND scope = 'personal'" in q:
            r = self.file_rows.get(int(params[0]))
            return r if r and r.get("scope", "personal") == "personal" else None
        if "FROM capture_attachments WHERE id::text = %s" in q:
            a = self.attachments.get(str(params[0]))
            return a
        return None

    def fetch_all(self, query, params=None):
        q = " ".join(query.split())
        if "FROM file_index WHERE id = ANY(%s) AND scope = 'personal'" in q:
            return [
                r
                for i, r in self.file_rows.items()
                if i in params[0] and r.get("scope", "personal") == "personal"
            ]
        return []

    def execute(self, query, params=None):  # pragma: no cover - actions never write here
        raise AssertionError(query)


class Calls:
    def __init__(self) -> None:
        self.purged: list[dict] = []
        self.reingested: list[tuple] = []
        self.deleted_attachments: list[dict] = []
        self.audits: list = []
        self.audit_ok = True


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    rep, ms, vs, calls = FakeReport(), RouteStore(), FakeVectorStore(), Calls()
    ws = (tmp_path / "ws").resolve()
    (ws / "uploads" / "u1").mkdir(parents=True)
    monkeypatch.setenv("WORKSPACE_PATH", str(ws))
    monkeypatch.delenv("LUMOGIS_UPLOADS_PATH", raising=False)
    monkeypatch.setattr(media_storage, "_CAPTURE_MEDIA_ROOT", ws / "captures")
    monkeypatch.setattr(data_folders, "BACKUP_ROOT", tmp_path / "backups")
    for name in (
        "get_finding",
        "list_findings",
        "mark_resolved",
        "patch_detail",
        "open_counts",
        "last_run",
        "is_running",
        "get_checksum_cursor",
    ):
        monkeypatch.setattr(store, name, getattr(rep, name))
    monkeypatch.setattr(data_folders, "folders_ok", lambda: True)
    holds = {"value": True}
    monkeypatch.setattr(checks, "recheck_many", lambda fs: {f["id"]: holds["value"] for f in fs})

    def audit(entry, reverse_token=None):
        calls.audits.append(entry)
        return len(calls.audits) if calls.audit_ok else None

    monkeypatch.setattr(actions, "write_audit", audit)
    monkeypatch.setattr(export, "write_audit", audit)

    def purge(*, user_id, document_id, keep_file=False):
        calls.purged.append({"user_id": user_id, "id": document_id, "keep_file": keep_file})
        return PurgeResult(
            postgres_deleted=True,
            qdrant_deleted=True,
            graph_deleted=True,
            qdrant_entities_deleted=True,
        )

    monkeypatch.setattr(document_purge, "purge_document", purge)

    class Queued:
        job_id = 42

    def reingest(user_id, document_id, *, force=False):
        calls.reingested.append((user_id, document_id, force))
        return Queued()

    monkeypatch.setattr(documents, "reingest_document", reingest)

    def delete_attachment(ms_, *, user_id, capture_id, attachment_id):
        calls.deleted_attachments.append(
            {"user_id": user_id, "capture_id": capture_id, "attachment_id": attachment_id}
        )

    monkeypatch.setattr(captures, "delete_capture_attachment", delete_attachment)

    started: list = []

    def start_run(mode, trigger, finding_ids=None, *, with_checksum=False, started_by=None):
        started.append((mode, trigger, finding_ids, with_checksum, started_by))
        return 42

    @contextmanager
    def free_lock():
        yield

    monkeypatch.setattr(runner, "start_run", start_run)
    monkeypatch.setattr(runner, "action_lock", free_lock)
    import main

    with TestClient(main.app) as client:
        # After start-up (its checks ping the stores): the routes read these lazily.
        monkeypatch.setitem(config._instances, "metadata_store", ms)
        monkeypatch.setitem(config._instances, "vector_store", vs)
        yield type(
            "E",
            (),
            dict(
                client=client,
                rep=rep,
                ms=ms,
                vs=vs,
                calls=calls,
                ws=ws,
                started=started,
                holds=holds,
                monkeypatch=monkeypatch,
            ),
        )


def _post_action(env, fid, action, confirm=True):
    return env.client.post(
        f"/api/v1/admin/integrity/findings/{fid}/actions/{action}", json={"confirm": confirm}
    )


def _untracked(env, name="stray.txt") -> dict:
    p = env.ws / "uploads" / "u1" / name
    p.write_text("data")
    return env.rep.add(path=str(p), ref=str(p))


# -- summary and list --------------------------------------------------------


def test_summary_admin_200_shape_lists_every_kind(env) -> None:
    env.rep.add(kind="file_missing", area="uploads")
    r = env.client.get("/api/v1/admin/integrity")
    assert r.status_code == 200
    body = r.json()
    assert set(body["open_counts"]) == {
        "file_untracked",
        "file_missing",
        "document_no_vectors",
        "vectors_orphaned",
        "checksum_mismatch",
    }
    assert body["open_counts"]["file_missing"] == 1 and body["open_counts"]["file_untracked"] == 0
    assert body["schedule"] == "30 4 * * *" and body["running"] is False
    assert body["last_run"] is None


def test_summary_is_503_when_the_database_fails(env) -> None:
    env.monkeypatch.setattr(store, "open_counts", lambda: (_ for _ in ()).throw(RuntimeError("db")))
    r = env.client.get("/api/v1/admin/integrity")
    assert r.status_code == 503 and r.json() == {"error": "integrity_unavailable"}


def test_findings_paging_and_filters(env) -> None:
    for n in range(120):
        env.rep.add(kind="file_untracked" if n % 2 else "file_missing")
    r = env.client.get("/api/v1/admin/integrity/findings", params={"limit": 50})
    body = r.json()
    assert r.status_code == 200 and len(body["findings"]) == 50
    cursor = body["next_cursor"]
    assert cursor == body["findings"][-1]["id"]
    page2 = env.client.get(
        "/api/v1/admin/integrity/findings", params={"limit": 50, "cursor": cursor}
    ).json()
    assert page2["findings"][0]["id"] < cursor
    only = env.client.get(
        "/api/v1/admin/integrity/findings", params={"kind": "file_missing", "limit": 200}
    ).json()
    assert len(only["findings"]) == 60 and {f["kind"] for f in only["findings"]} == {"file_missing"}
    assert (
        env.client.get("/api/v1/admin/integrity/findings", params={"kind": "nope"}).status_code
        == 422
    )
    assert (
        env.client.get("/api/v1/admin/integrity/findings", params={"limit": 201}).status_code == 422
    )
    assert (
        env.client.get("/api/v1/admin/integrity/findings", params={"status": "x"}).status_code
        == 422
    )


def test_inbox_and_library_findings_are_informational(env) -> None:
    env.rep.add(
        kind="file_missing",
        area="inbox",
        detail={"rows": [{"table": "file_index", "id": "1", "scope": "personal"}]},
    )
    env.rep.add(
        kind="file_missing",
        area="uploads",
        detail={"rows": [{"table": "file_index", "id": "2", "scope": "personal"}]},
    )
    got = {
        f["area"]: f for f in env.client.get("/api/v1/admin/integrity/findings").json()["findings"]
    }
    assert got["inbox"]["informational"] is True and got["uploads"]["informational"] is False


def test_missing_capture_of_a_note_offers_remove(env) -> None:
    """LUM-977: every capture is a note, and its attachments can be removed."""
    env.ms.attachments["a1"] = {"id": "a1", "capture_id": "cap-1", "user_id": "u1"}
    removed: list[dict] = []
    env.monkeypatch.setattr(
        captures, "delete_capture_attachment", lambda ms_, **kw: removed.append(kw)
    )
    f = env.rep.add(
        kind="file_missing",
        area="captures",
        detail={
            "rows": [
                {"table": "capture_attachments", "id": "a1", "capture_id": "cap-1", "user_id": "u1"}
            ]
        },
    )
    listed = env.client.get("/api/v1/admin/integrity/findings").json()["findings"][0]
    assert listed["actions"] == ["remove"]
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 200
    assert removed == [{"user_id": "u1", "capture_id": "cap-1", "attachment_id": "a1"}]
    assert env.calls.deleted_attachments == []


def test_missing_document_with_only_a_shared_row_offers_no_remove(env) -> None:
    env.rep.add(
        kind="file_missing",
        detail={"rows": [{"table": "file_index", "id": "7", "scope": "shared"}]},
    )
    listed = env.client.get("/api/v1/admin/integrity/findings").json()["findings"][0]
    assert listed["actions"] == [] and "unpublish" in listed["actions_note"]


def test_checksum_mismatch_offers_download_only(env) -> None:
    f = env.rep.add(kind="checksum_mismatch", path="/x", file_index_id=1)
    assert env.client.get("/api/v1/admin/integrity/findings").json()["findings"][0]["actions"] == [
        "download"
    ]
    assert _post_action(env, f["id"], "reingest").status_code == 409
    assert _post_action(env, f["id"], "remove").status_code == 409


# -- runs --------------------------------------------------------------------


def test_post_run_202_and_started_by_the_admin(env) -> None:
    r = env.client.post("/api/v1/admin/integrity/runs", json={"mode": "full"})
    assert r.status_code == 202 and r.json() == {"run_id": 42}
    assert env.started[0][:2] == ("full", "admin") and env.started[0][3] is False


def test_post_run_409_when_running_and_503_on_database_error(env) -> None:
    def busy(*a, **k):
        raise runner.IntegrityCheckRunning()

    env.monkeypatch.setattr(runner, "start_run", busy)
    r = env.client.post("/api/v1/admin/integrity/runs", json={"mode": "full"})
    assert r.status_code == 409 and r.json() == {"error": "integrity_check_running"}

    def down(*a, **k):
        raise RuntimeError("database is down")

    env.monkeypatch.setattr(runner, "start_run", down)
    r = env.client.post("/api/v1/admin/integrity/runs", json={"mode": "full"})
    assert r.status_code == 503 and r.json() == {"error": "integrity_unavailable"}


@pytest.mark.parametrize(
    "body",
    [
        {"mode": "recheck"},
        {"mode": "recheck", "finding_ids": []},
        {"mode": "recheck", "finding_ids": list(range(201))},
        {"mode": "full", "finding_ids": [1]},
        {"mode": "full", "extra": 1},
        {"mode": "nope"},
    ],
)
def test_post_run_validation(env, body) -> None:
    assert env.client.post("/api/v1/admin/integrity/runs", json=body).status_code == 422
    assert env.started == []


# -- actions -----------------------------------------------------------------


def test_action_requires_confirm_true(env) -> None:
    f = _untracked(env)
    assert (
        env.client.post(f"/api/v1/admin/integrity/findings/{f['id']}/actions/remove").status_code
        == 422
    )
    r = _post_action(env, f["id"], "remove", confirm=False)
    assert r.status_code == 400 and r.json() == {"error": "confirm_required"}
    # VERIFY-PLAN: a truthy non-boolean is not a confirmation (StrictBool)
    for loose in ("yes", 1, "true"):
        r = _post_action(env, f["id"], "remove", confirm=loose)
        assert r.status_code == 422, loose
    assert Path(f["path"]).exists() and env.calls.audits == []


def test_unknown_and_download_actions_are_422(env) -> None:
    f = _untracked(env)
    assert _post_action(env, f["id"], "download").status_code == 422
    assert _post_action(env, f["id"], "explode").status_code == 422


def test_action_not_applicable_for_kind_and_unknown_finding(env) -> None:
    f = _untracked(env)
    r = _post_action(env, f["id"], "reingest")
    assert r.status_code == 409 and r.json()["error"] == "action_not_applicable"
    assert _post_action(env, 999, "remove").json() == {"error": "finding_not_found"}


def test_action_on_resolved_finding_is_409(env) -> None:
    f = _untracked(env)
    env.rep.mark_resolved(f["id"])
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 409 and r.json()["error"] == "finding_resolved"


def test_remove_untracked_moves_aside_never_deletes_and_audits(env) -> None:
    f = _untracked(env)
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 200, r.text
    assert not Path(f["path"]).exists()
    moved = list((env.ws / "integrity-removed").rglob("stray.txt"))
    assert len(moved) == 1 and moved[0].read_text() == "data"
    assert moved[0].relative_to(env.ws / "integrity-removed").parts[1:] == (
        "uploads",
        "u1",
        "stray.txt",
    )
    assert (
        r.json()["finding"]["resolved_at"] is not None and "integrity-removed" in r.json()["result"]
    )
    assert [a.action_name for a in env.calls.audits] == ["integrity.remove", "integrity.remove"]
    assert env.calls.audits[0].result_summary == "requested"


def test_remove_untracked_name_clash_adds_a_suffix(env) -> None:
    first = _untracked(env)
    assert _post_action(env, first["id"], "remove").status_code == 200
    second = _untracked(env)  # same name again
    assert _post_action(env, second["id"], "remove").status_code == 200
    names = sorted(p.name for p in (env.ws / "integrity-removed").rglob("stray.txt*"))
    assert names == ["stray.txt", "stray.txt.1"]


def test_remove_untracked_refuses_a_symlink_that_escapes_the_area(env, tmp_path) -> None:
    secret = tmp_path / "outside.txt"
    secret.write_text("secret")
    link = env.ws / "uploads" / "u1" / "link"
    link.symlink_to(secret)
    f = env.rep.add(path=str(link), ref=str(link))
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 409 and r.json()["error"] == "path_outside_data_folders"
    assert link.is_symlink() and secret.read_text() == "secret"


def test_remove_missing_document_calls_purge_as_the_row_owner(env) -> None:
    env.ms.file_rows[5] = {"id": 5, "user_id": "owner-from-row", "scope": "personal"}
    f = env.rep.add(
        kind="file_missing",
        user_id="someone-else",
        path="/gone",
        detail={"rows": [{"table": "file_index", "id": "5", "scope": "personal"}]},
    )
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 200
    assert env.calls.purged == [{"user_id": "owner-from-row", "id": 5, "keep_file": True}]


def test_remove_missing_capture_maps_the_services_error(env) -> None:
    env.ms.attachments["a1"] = {"id": "a1", "capture_id": "c1", "user_id": "u1"}
    env.monkeypatch.setattr(
        captures,
        "delete_capture_attachment",
        lambda *a, **k: (_ for _ in ()).throw(
            HTTPException(404, detail={"error": "capture_not_found"})
        ),
    )
    f = env.rep.add(
        kind="file_missing",
        area="captures",
        detail={
            "rows": [
                {"table": "capture_attachments", "id": "a1", "capture_id": "c1", "user_id": "u1"}
            ]
        },
    )
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 404 and r.json()["error"] == "capture_not_found"
    assert env.rep.findings[f["id"]]["resolved_at"] is None


def test_grouped_capture_remove_partial_keeps_the_finding_open(env) -> None:
    for a in ("a1", "a2"):
        env.ms.attachments[a] = {"id": a, "capture_id": "c1", "user_id": "u1"}

    def second_fails(ms_, *, user_id, capture_id, attachment_id):
        if attachment_id == "a2":
            raise HTTPException(404, detail={"error": "attachment_not_found"})
        env.calls.deleted_attachments.append({"attachment_id": attachment_id})

    env.monkeypatch.setattr(captures, "delete_capture_attachment", second_fails)
    rows = [
        {"table": "capture_attachments", "id": a, "capture_id": "c1", "user_id": "u1"}
        for a in ("a1", "a2")
    ]
    f = env.rep.add(kind="file_missing", area="captures", detail={"rows": rows})
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 404 and "removed 1 of 2" in r.json()["result"]
    kept = env.rep.findings[f["id"]]
    assert kept["resolved_at"] is None and [x["id"] for x in kept["detail"]["rows"]] == ["a2"]


def test_reingest_no_vectors_calls_the_service_with_force_and_keeps_it_open(env) -> None:
    env.ms.file_rows[9] = {"id": 9, "user_id": "owner", "scope": "personal"}
    f = env.rep.add(kind="document_no_vectors", file_index_id=9, area="uploads")
    r = _post_action(env, f["id"], "reingest")
    assert r.status_code == 200 and r.json()["result"] == "re-index queued (job 42)"
    assert env.calls.reingested == [("owner", 9, True)]
    assert env.rep.findings[f["id"]]["resolved_at"] is None
    assert env.rep.findings[f["id"]]["detail"]["action"]["name"] == "reingest"


def test_reingest_of_a_missing_file_maps_to_source_unavailable(env) -> None:
    env.ms.file_rows[9] = {"id": 9, "user_id": "owner", "scope": "personal"}

    def gone(*a, **k):
        raise documents.SourceUnavailableError("/x")

    env.monkeypatch.setattr(documents, "reingest_document", gone)
    f = env.rep.add(kind="document_no_vectors", file_index_id=9)
    r = _post_action(env, f["id"], "reingest")
    assert r.status_code == 409 and r.json()["error"] == "source_unavailable"


def test_remove_no_vectors_result_says_the_file_stays(env) -> None:
    env.ms.file_rows[9] = {"id": 9, "user_id": "owner", "scope": "personal"}
    f = env.rep.add(kind="document_no_vectors", file_index_id=9)
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 200 and "stays on disk" in r.json()["result"]
    assert env.calls.purged == [{"user_id": "owner", "id": 9, "keep_file": True}]


def test_remove_orphan_point_rechecks_then_deletes(env) -> None:
    f = env.rep.add(
        kind="vectors_orphaned",
        area="documents",
        qdrant_collection="documents",
        qdrant_point_id="p1",
    )
    env.vs.add("documents", "p1", {"user_id": "u1"})
    env.holds["value"] = False  # no longer an orphan
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 409 and r.json()["error"] == "finding_resolved"
    assert env.vs.deleted == [] and env.rep.findings[f["id"]]["resolved_at"] is not None
    g = env.rep.add(
        kind="vectors_orphaned",
        area="documents",
        qdrant_collection="documents",
        qdrant_point_id="p1",
    )
    env.holds["value"] = True
    assert _post_action(env, g["id"], "remove").status_code == 200
    assert env.vs.deleted == [("documents", "p1")]


def test_remove_missing_is_refused_while_a_data_folder_is_not_in_place(env) -> None:
    env.monkeypatch.setattr(data_folders, "folders_ok", lambda: False)
    env.ms.file_rows[5] = {"id": 5, "user_id": "u1", "scope": "personal"}
    f = env.rep.add(
        kind="file_missing",
        detail={"rows": [{"table": "file_index", "id": "5", "scope": "personal"}]},
    )
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 409 and r.json()["error"] == "data_folder_problem"
    assert env.calls.purged == [] and env.calls.audits == []
    # moving a stray file aside does not depend on a mount
    assert _post_action(env, _untracked(env)["id"], "remove").status_code == 200


def test_partial_purge_keeps_the_finding_open_and_says_so(env) -> None:
    env.ms.file_rows[9] = {"id": 9, "user_id": "owner", "scope": "personal"}

    partial = PurgeResult(postgres_deleted=True, errors=["qdrant: timeout"])
    env.monkeypatch.setattr(document_purge, "purge_document", lambda **k: partial)
    f = env.rep.add(kind="document_no_vectors", file_index_id=9)
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 502 and r.json()["error"] == "purge_partial"
    assert "qdrant: timeout" in r.json()["result"]
    assert env.rep.findings[f["id"]]["resolved_at"] is None


def test_purge_that_removed_nothing_says_so_and_keeps_the_finding_open(env) -> None:
    env.ms.file_rows[9] = {"id": 9, "user_id": "owner", "scope": "personal"}
    failed = PurgeResult(errors=["postgres: could not connect to db-host"])
    env.monkeypatch.setattr(document_purge, "purge_document", lambda **k: failed)
    f = env.rep.add(kind="document_no_vectors", file_index_id=9)
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 503 and r.json()["error"] == "purge_failed"
    assert r.json()["result"] == "The document was not removed. Try again."
    assert env.rep.findings[f["id"]]["resolved_at"] is None


def test_purge_of_an_already_purged_document_is_resolved_not_a_500(env) -> None:
    env.ms.file_rows[9] = {"id": 9, "user_id": "owner", "scope": "personal"}
    env.monkeypatch.setattr(
        document_purge,
        "purge_document",
        lambda **k: (_ for _ in ()).throw(document_purge.DocumentNotFoundError(9)),
    )
    f = env.rep.add(kind="document_no_vectors", file_index_id=9)
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 409 and r.json()["error"] == "finding_resolved"


def test_action_while_a_run_is_running_is_409(env) -> None:
    @contextmanager
    def busy():
        raise runner.IntegrityCheckRunning()
        yield  # pragma: no cover

    env.monkeypatch.setattr(runner, "action_lock", busy)
    f = _untracked(env)
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 409 and r.json()["error"] == "integrity_check_running"
    assert Path(f["path"]).exists()


def test_action_fails_closed_when_the_audit_cannot_be_written(env) -> None:
    env.calls.audit_ok = False
    f = _untracked(env)
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 503 and r.json() == {"error": "audit_unavailable"}
    assert Path(f["path"]).exists() and env.rep.findings[f["id"]]["resolved_at"] is None
    d = env.client.get(f"/api/v1/admin/integrity/findings/{f['id']}/download")
    assert d.status_code == 503 and d.json() == {"error": "audit_unavailable"}


def test_unexpected_service_error_is_500_and_leaves_the_finding(env) -> None:
    env.ms.file_rows[9] = {"id": 9, "user_id": "owner", "scope": "personal"}
    env.monkeypatch.setattr(
        document_purge, "purge_document", lambda **k: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    f = env.rep.add(kind="document_no_vectors", file_index_id=9)
    r = _post_action(env, f["id"], "remove")
    assert r.status_code == 500 and r.json() == {"error": "action_failed"}
    assert env.rep.findings[f["id"]]["resolved_at"] is None
    assert env.calls.audits[-1].result_summary == "failed: RuntimeError"


# -- download ------------------------------------------------------------------


def test_download_streams_the_file_as_an_attachment_and_audits(env) -> None:
    f = _untracked(env)
    r = env.client.get(f"/api/v1/admin/integrity/findings/{f['id']}/download")
    assert r.status_code == 200 and r.content == b"data"
    assert "attachment" in r.headers["content-disposition"]
    assert [a.action_name for a in env.calls.audits] == ["integrity.download"]


def test_download_refuses_a_symlink_escape(env, tmp_path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    link = env.ws / "uploads" / "u1" / "link"
    link.symlink_to(outside)
    f = env.rep.add(path=str(link), ref=str(link))
    r = env.client.get(f"/api/v1/admin/integrity/findings/{f['id']}/download")
    assert r.status_code == 409 and r.json() == {"error": "path_outside_data_folders"}
    assert env.calls.audits == []


def test_download_refuses_a_path_inside_the_workspace_but_outside_its_area(env) -> None:
    export = env.ws / "backups" / "users" / "u2" / "export.zip"
    export.parent.mkdir(parents=True)
    export.write_text("zip")
    f = env.rep.add(area="uploads", path=str(export), ref=str(export))
    r = env.client.get(f"/api/v1/admin/integrity/findings/{f['id']}/download")
    assert r.status_code == 409 and r.json() == {"error": "path_outside_data_folders"}


def test_download_missing_file_is_404(env) -> None:
    f = env.rep.add(path=str(env.ws / "uploads" / "u1" / "nope.txt"))
    r = env.client.get(f"/api/v1/admin/integrity/findings/{f['id']}/download")
    assert r.status_code == 404 and r.json() == {"error": "file_not_found"}
    assert env.client.get("/api/v1/admin/integrity/findings/999/download").status_code == 404


def test_download_not_offered_for_a_missing_file_finding(env) -> None:
    f = env.rep.add(
        kind="file_missing",
        detail={"rows": [{"table": "file_index", "id": "1", "scope": "personal"}]},
    )
    r = env.client.get(f"/api/v1/admin/integrity/findings/{f['id']}/download")
    assert r.status_code == 409 and r.json() == {"error": "action_not_applicable"}


def test_checksum_download_works_and_is_the_only_action(env) -> None:
    p = env.ws / "uploads" / "u1" / "changed.txt"
    p.write_text("new bytes")
    f = env.rep.add(kind="checksum_mismatch", path=str(p), file_index_id=1)
    r = env.client.get(f"/api/v1/admin/integrity/findings/{f['id']}/download")
    assert r.status_code == 200 and r.content == b"new bytes"


# -- CSV export (LUM-1058) -------------------------------------------------

CSV_URL = "/api/v1/admin/integrity/findings.csv"


def _csv_rows(resp) -> list[list[str]]:
    return list(csv.reader(io.StringIO(resp.content.decode("utf-8-sig"))))


def test_csv_export_when_findings_then_utf8_csv_newest_first(env) -> None:
    env.rep.add(kind="file_untracked", area="uploads", path="/ws/uploads/Café.pdf")
    env.rep.add(kind="file_missing", area="inbox", path="/ws/inbox/a,b\nc.pdf")
    env.rep.add(kind="checksum_mismatch", area="uploads", path="report=final.pdf")
    r = env.client.get(CSV_URL)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert r.content.startswith(b"\xef\xbb\xbf")
    rows = _csv_rows(r)
    assert tuple(rows[0]) == export.CSV_COLUMNS
    assert [row[0] for row in rows[1:]] == ["3", "2", "1"]
    by_id = {row[0]: dict(zip(rows[0], row)) for row in rows[1:]}
    assert by_id["2"]["informational"] == "true" and by_id["1"]["informational"] == "false"
    assert by_id["1"]["path"] == "/ws/uploads/Café.pdf"
    assert by_id["2"]["path"] == "/ws/inbox/a,b\nc.pdf"
    assert by_id["3"]["path"] == "report=final.pdf"  # no leading formula character
    assert by_id["1"]["resolved_at"] == "" and by_id["1"]["first_seen_at"].startswith("2026-11-24")


def test_csv_export_when_filters_then_only_matching_rows(env) -> None:
    env.rep.add(kind="file_missing", area="uploads")
    env.rep.add(kind="file_untracked", area="inbox")
    resolved = env.rep.add(kind="file_missing", area="uploads")
    resolved["resolved_at"] = NOW
    assert [
        r[0] for r in _csv_rows(env.client.get(CSV_URL, params={"kind": "file_missing"}))[1:]
    ] == ["1"]
    assert [
        r[0] for r in _csv_rows(env.client.get(CSV_URL, params={"status": "resolved"}))[1:]
    ] == ["3"]
    assert [r[0] for r in _csv_rows(env.client.get(CSV_URL, params={"area": "inbox"}))[1:]] == ["2"]


@pytest.mark.parametrize("lead", ["=", "+", "-", "@", "\t", "\r"])
def test_csv_export_when_path_starts_like_a_formula_then_prefixed(env, lead) -> None:
    env.rep.add(path=f'{lead}HYPERLINK("http://x")')
    cell = _csv_rows(env.client.get(CSV_URL))[1][3]
    assert cell == f'\'{lead}HYPERLINK("http://x")'


def test_csv_export_when_detail_then_sorted_compact_json(env) -> None:
    env.rep.add(detail={"b": 1, "a": "x"})
    assert _csv_rows(env.client.get(CSV_URL))[1][-1] == '{"a": "x", "b": 1}'


def test_csv_export_headers_name_the_file_and_forbid_caching(env) -> None:
    for _ in range(3):
        env.rep.add()
    r = env.client.get(CSV_URL)
    today = datetime.now(timezone.utc).date()
    assert r.headers["content-disposition"] == (
        f'attachment; filename="lumogis-data-check-{today:%Y-%m-%d}.csv"'
    )
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-lumogis-export-rows"] == "3"
    assert "x-lumogis-export-truncated" not in r.headers


def test_csv_export_when_area_is_not_a_plain_name_then_422_and_no_audit(env) -> None:
    assert env.client.get(CSV_URL, params={"area": "up\nloads"}).status_code == 422
    assert env.client.get(CSV_URL, params={"area": "a" * 33}).status_code == 422
    assert env.client.get(CSV_URL, params={"kind": "nope"}).status_code == 422
    assert env.calls.audits == []
    assert env.client.get(CSV_URL, params={"area": "workspace_other"}).status_code == 200


def test_csv_export_writes_one_audit_row_before_the_file(env) -> None:
    for _ in range(3):
        env.rep.add()
    env.client.get(CSV_URL)
    (entry,) = env.calls.audits
    assert entry.action_name == "integrity.export"
    assert entry.user_id
    assert "rows=3" in entry.input_summary and "status=open" in entry.input_summary


def test_csv_export_when_audit_fails_then_503_and_no_csv(env) -> None:
    env.rep.add(path="/ws/secret-name.pdf")
    env.calls.audit_ok = False
    r = env.client.get(CSV_URL)
    assert r.status_code == 503 and r.json() == {"error": "audit_unavailable"}
    assert b"secret-name" not in r.content and "text/csv" not in r.headers["content-type"]


def test_csv_export_when_the_database_fails_then_503_and_no_audit(env) -> None:
    env.monkeypatch.setattr(
        store, "list_findings", lambda **kw: (_ for _ in ()).throw(RuntimeError("db"))
    )
    r = env.client.get(CSV_URL)
    assert r.status_code == 503 and r.json() == {"error": "integrity_unavailable"}
    assert env.calls.audits == []


def test_csv_export_when_more_than_the_cap_then_cut_newest_first_and_said_so(env) -> None:
    env.monkeypatch.setattr(export, "MAX_EXPORT_ROWS", 5)
    env.monkeypatch.setattr(export, "_PAGE", 2)
    seen: list = []
    real = env.rep.list_findings

    def spy(**kw):
        seen.append(kw["cursor"])
        return real(**kw)

    env.monkeypatch.setattr(store, "list_findings", spy)
    for _ in range(7):
        env.rep.add()
    r = env.client.get(CSV_URL)
    assert [row[0] for row in _csv_rows(r)[1:]] == ["7", "6", "5", "4", "3"]
    assert r.headers["x-lumogis-export-truncated"] == "5"
    assert r.headers["x-lumogis-export-rows"] == "5"
    assert r.headers["content-disposition"].endswith('-newest-5.csv"')
    assert seen == [None, 6, 4]


def test_csv_export_when_no_findings_then_header_only_and_rows_zero_in_audit(env) -> None:
    r = env.client.get(CSV_URL)
    assert r.status_code == 200 and len(_csv_rows(r)) == 1
    assert "rows=0" in env.calls.audits[0].input_summary


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("=1+1", "'=1+1"),
        ("+1", "'+1"),
        ("-1", "'-1"),
        ("@sum", "'@sum"),
        ("\tx", "'\tx"),
        ("\rx", "'\rx"),
        ("", ""),
        ("a=b", "a=b"),
        ("'already", "'already"),
        ("\uff11", "\uff11"),
    ],
)
def test_escape_cell_exact_outputs(raw, want) -> None:
    assert export.escape_cell(raw) == want
