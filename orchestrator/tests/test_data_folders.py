# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Mount check and shared folder helpers (LUM-970 Pass 1).

The metadata store is an in-memory fake that models ``data_folder_marks``,
``file_index`` and ``capture_attachments`` closely enough for the queries
``services.data_folders`` runs. ``tests/conftest.py`` stubs ``enforce_data_folders``
for every other suite and opts this file out by name.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import uuid
from pathlib import Path

import pytest

import config
from services import backup_status
from services import data_folders as df
from services import media_storage


class FakeStore:
    """Models the three tables the mount check reads or writes."""

    def __init__(self) -> None:
        self.marks: dict[str, dict] = {}
        self.file_rows: list[dict] = []  # id, file_path, user_id, scope
        self.captures: list[dict] = []  # id, capture_id, user_id, storage_key
        self.writes: list[tuple[str, tuple]] = []
        self.fail = False

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _prefix(pattern: str) -> str:
        return re.sub(r"\\(.)", r"\1", pattern)[:-1]  # unescape, drop trailing '%'

    def add_file(self, path: Path | str, *, scope: str = "personal") -> None:
        self.file_rows.append(
            {"id": len(self.file_rows) + 1, "file_path": str(path), "user_id": "u", "scope": scope}
        )

    def add_capture(self, storage_key: str) -> None:
        n = len(self.captures) + 1
        self.captures.append(
            {"id": f"a{n}", "capture_id": f"c{n}", "user_id": "u", "storage_key": storage_key}
        )

    # -- store API ---------------------------------------------------------
    def ping(self) -> bool:
        return True

    def fetch_all(self, query: str, params: tuple | None = None) -> list[dict]:
        if self.fail:
            raise RuntimeError("database unavailable")
        params = params or ()
        if "FROM data_folder_marks" in query:
            return [dict(m, folder_id=k) for k, m in self.marks.items()]
        if "FROM capture_attachments" in query:
            rows = list(reversed(self.captures))
            if "LIMIT" in query:
                rows = rows[: int(params[-1])]
            return rows
        assert "FROM file_index" in query, query
        if "NOT LIKE" in query:
            inc = self._prefix(params[0])
            exc = [self._prefix(params[1]), self._prefix(params[2])]
            rows = [
                r
                for r in self.file_rows
                if r["file_path"].startswith(inc)
                and not any(r["file_path"].startswith(e) for e in exc)
            ]
            return [{"file_path": r["file_path"]} for r in reversed(rows)][: int(params[3])]
        if "ORDER BY id DESC LIMIT" in query:
            pre = self._prefix(params[0])
            rows = [r for r in self.file_rows if r["file_path"].startswith(pre)]
            return [{"file_path": r["file_path"]} for r in reversed(rows)][: int(params[1])]
        prefixes = [self._prefix(p) for p in params]
        return [r for r in self.file_rows if any(r["file_path"].startswith(p) for p in prefixes)]

    def fetch_one(self, query: str, params: tuple | None = None) -> dict | None:
        if self.fail:
            raise RuntimeError("database unavailable")
        pre = self._prefix((params or ("%",))[0])
        hit = any(r["file_path"].startswith(pre) for r in self.file_rows)
        return {"one": 1} if hit else None

    def execute(self, query: str, params: tuple | None = None) -> None:
        if self.fail:
            raise RuntimeError("database unavailable")
        params = params or ()
        self.writes.append((query, params))
        if query.startswith("INSERT INTO data_folder_marks"):
            folder_id, mark_id, path = params
            prev = self.marks.get(folder_id, {})
            self.marks[folder_id] = {
                "mark_id": mark_id,
                "path": path,
                "reset_at": "now"
                if "reset_at" in query.split("VALUES")[0]
                else prev.get("reset_at"),
            }
        elif query.startswith("UPDATE data_folder_marks SET path"):
            self.marks[params[1]]["path"] = params[0]
        elif query.startswith("DELETE FROM data_folder_marks"):
            self.marks.pop(params[0], None)
        else:  # pragma: no cover
            raise AssertionError(query)


class Env:
    def __init__(self, tmp: Path, store: FakeStore) -> None:
        self.tmp = tmp
        self.store = store
        self.ws = (tmp / "ws").resolve()
        self.uploads = self.ws / "uploads"
        self.captures = self.ws / "captures"
        self.backups = (tmp / "backups").resolve()

    def marker(self, folder: Path) -> Path:
        return folder / df.MARKER_NAME

    def read(self, folder: Path) -> dict:
        return json.loads(self.marker(folder).read_text())

    def ids(self) -> list[str]:
        return [f.id for f in df.data_folders()]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Env:
    for name in (
        "LUMOGIS_UPLOADS_PATH",
        "LUMOGIS_INBOX_PATH",
        "CAPTURE_MEDIA_ROOT",
        "LUMOGIS_DATA_DIR",
        "LUMOGIS_MOUNT_CHECK_RESET",
        "INGEST_PATHS",
        "FILESYSTEM_ROOT",
    ):
        monkeypatch.delenv(name, raising=False)
    e = Env(tmp_path, FakeStore())
    e.ws.mkdir()
    monkeypatch.setenv("WORKSPACE_PATH", str(e.ws))
    monkeypatch.setenv("LUMOGIS_INBOX_PATH", str(e.ws / "inbox"))
    monkeypatch.setattr(media_storage, "_CAPTURE_MEDIA_ROOT", e.captures)
    monkeypatch.setattr(df, "BACKUP_ROOT", e.backups)
    monkeypatch.setitem(config._instances, "metadata_store", e.store)
    monkeypatch.setattr(df, "_BOOT_RESULTS", None)
    return e


def _statuses(results) -> dict[str, str]:
    return {r.folder.id: r.status for r in results}


def _mark_all(env: Env) -> None:
    assert set(_statuses(df.check_data_folders(apply=True)).values()) == {"marked_now"}


# -- the list ---------------------------------------------------------------


def test_default_list_has_workspace_uploads_captures_backups_not_inbox(env: Env) -> None:
    assert env.ids() == ["workspace", "uploads", "captures", "backups"]


def test_inbox_listed_when_relocated_outside_workspace(env: Env, monkeypatch) -> None:
    monkeypatch.setenv("LUMOGIS_INBOX_PATH", str(env.tmp / "elsewhere" / "inbox"))
    folders = {f.id: f for f in df.data_folders()}
    assert list(folders) == ["workspace", "uploads", "captures", "inbox", "backups"]
    assert "LUMOGIS_INBOX_PATH" in folders["inbox"].host_hint


def test_list_deduplicates_by_resolved_path(env: Env, monkeypatch) -> None:
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(env.ws))
    folders = df.data_folders()
    assert [f.id for f in folders] == ["workspace", "captures", "backups"]
    ws = folders[0]
    assert ws.host_hint == "WORKSPACE_HOST_DIR"
    assert "uploads" in ws.label
    assert len({f.path for f in folders}) == len(folders)


def test_host_hint_names_the_variable_that_places_the_folder(env: Env, monkeypatch) -> None:
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(env.tmp / "elsewhere"))
    hints = {f.id: f.host_hint for f in df.data_folders()}
    assert hints["workspace"] == "WORKSPACE_HOST_DIR"
    assert hints["backups"] == "BACKUP_HOST_DIR"
    assert hints["uploads"].startswith("LUMOGIS_UPLOADS_PATH")
    assert hints["captures"] == "WORKSPACE_HOST_DIR"


# -- first marks and healthy boots -------------------------------------------


def test_fresh_install_marks_every_folder(env: Env) -> None:
    results = df.check_data_folders(apply=True)
    assert {r.status for r in results} == {"marked_now"}
    for folder in df.data_folders():
        marker = env.read(folder.path)
        assert marker["folder"] == folder.id
        assert env.store.marks[folder.id]["mark_id"] == marker["mark_id"]
        assert oct(env.marker(folder.path).stat().st_mode & 0o777) == "0o644"


def test_second_boot_is_ok(env: Env) -> None:
    _mark_all(env)
    before = {k: v["mark_id"] for k, v in env.store.marks.items()}
    results = df.check_data_folders(apply=True)
    assert {r.status for r in results} == {"ok"}
    assert {k: v["mark_id"] for k, v in env.store.marks.items()} == before


# -- refusals ---------------------------------------------------------------


def test_marked_folder_missing_marker_refuses(env: Env) -> None:
    _mark_all(env)
    env.marker(env.uploads).unlink()
    with pytest.raises(RuntimeError) as exc:
        df.enforce_data_folders()
    msg = str(exc.value)
    assert msg.startswith("STARTUP FAILED")
    for needle in (
        "Uploaded documents",
        str(env.uploads),
        ".lumogis-folder",
        "WORKSPACE_HOST_DIR",
        "LUMOGIS_MOUNT_CHECK_RESET",
        "docs/guides/troubleshooting.md",  # VERIFY-PLAN: the pointer must name a real file
    ):
        assert needle in msg


def test_all_failures_in_one_message(env: Env) -> None:
    _mark_all(env)
    env.marker(env.uploads).unlink()
    env.marker(env.captures).unlink()
    with pytest.raises(RuntimeError) as exc:
        df.enforce_data_folders()
    assert "Uploaded documents" in str(exc.value)
    assert "Capture photos and voice notes" in str(exc.value)


def test_foreign_mark_id_refuses(env: Env) -> None:
    _mark_all(env)
    marker = env.read(env.uploads)
    marker["mark_id"] = str(uuid.uuid4())
    env.marker(env.uploads).write_text(json.dumps(marker))
    with pytest.raises(RuntimeError) as exc:
        df.enforce_data_folders()
    assert "different Lumogis database" in str(exc.value)


def test_marker_without_db_mark_refuses(env: Env) -> None:
    _mark_all(env)
    env.store.marks.clear()  # the database was reset; old data is still mounted
    results = df.check_data_folders(apply=False)
    assert _statuses(results)["uploads"] == "foreign"
    with pytest.raises(RuntimeError):
        df.enforce_data_folders()


def test_unmarked_with_rows_none_on_disk_refuses_looks_lost(env: Env) -> None:
    for n in range(3):
        env.store.add_file(env.uploads / "u" / f"{n}_gone.txt")
    with pytest.raises(RuntimeError) as exc:
        df.enforce_data_folders()
    # VERIFY-PLAN: updated to match implementation — the count was the sample size twice.
    assert "none of the 3 most recent files the database lists here exist" in str(exc.value)


def test_unmarked_with_rows_some_on_disk_marks(env: Env) -> None:
    present = env.uploads / "u" / "1_here.txt"
    present.parent.mkdir(parents=True)
    present.write_text("x")
    env.store.add_file(present)
    env.store.add_file(env.uploads / "u" / "2_gone.txt")
    env.store.add_file(env.uploads / "u" / "3_gone.txt")
    assert _statuses(df.check_data_folders(apply=True))["uploads"] == "marked_now"


def test_sample_ignores_inbox_rows(env: Env) -> None:
    for n in range(3):
        env.store.add_file(env.ws / "inbox" / f"{n}.txt")
    assert _statuses(df.check_data_folders(apply=True))["workspace"] == "marked_now"


def test_sample_limited_to_20_most_recent(env: Env) -> None:
    (env.uploads / "u").mkdir(parents=True)
    for n in range(25):
        path = env.uploads / "u" / f"{n}.txt"
        if n < 5:  # only the oldest five exist
            path.write_text("x")
        env.store.add_file(path)
    assert _statuses(df.check_data_folders(apply=False))["uploads"] == "looks_lost"


def test_sample_prefers_uploads_rows_over_workspace_other(env: Env) -> None:
    (env.uploads / "u").mkdir(parents=True)
    for n in range(3):
        (env.uploads / "u" / f"{n}.txt").write_text("x")
        env.store.add_file(env.uploads / "u" / f"{n}.txt")
    for n in range(5):
        env.store.add_file(env.ws / "notes" / f"{n}.txt")  # gone
    assert _statuses(df.check_data_folders(apply=False))["workspace"] == "unmarked"


def test_sample_falls_back_to_workspace_other_rows(env: Env) -> None:
    for n in range(5):
        env.store.add_file(env.ws / "notes" / f"{n}.txt")  # gone, nothing else
    assert _statuses(df.check_data_folders(apply=False))["workspace"] == "looks_lost"


def test_capture_rows_count_in_sample(env: Env) -> None:
    env.store.add_capture("u/c1/a.jpg")
    assert _statuses(df.check_data_folders(apply=False))["captures"] == "looks_lost"
    blob = env.captures / "u" / "c1" / "a.jpg"
    blob.parent.mkdir(parents=True)
    blob.write_text("x")
    assert _statuses(df.check_data_folders(apply=False))["captures"] == "unmarked"


# -- the override -------------------------------------------------------------


def test_reset_remarks_only_listed_failing_folder(env: Env, monkeypatch) -> None:
    _mark_all(env)
    env.marker(env.uploads).unlink()
    env.marker(env.captures).unlink()
    old_uploads_id = env.store.marks["uploads"]["mark_id"]
    monkeypatch.setenv("LUMOGIS_MOUNT_CHECK_RESET", "uploads")
    with pytest.raises(RuntimeError) as exc:
        df.enforce_data_folders()
    msg = str(exc.value)
    assert "Capture photos and voice notes" in msg and "Uploaded documents" not in msg
    # a refused start writes nothing: uploads is not re-marked yet
    assert not env.marker(env.uploads).exists()
    assert env.store.marks["uploads"]["mark_id"] == old_uploads_id
    # now captures passes too: the same reset boots and re-marks uploads only
    env.marker(env.captures).write_text(
        json.dumps({"folder": "captures", "mark_id": env.store.marks["captures"]["mark_id"]})
    )
    df.enforce_data_folders()
    st = _statuses(df.boot_results())
    assert st["uploads"] == "reset" and st["captures"] == "ok"
    assert env.store.marks["uploads"]["mark_id"] != old_uploads_id
    assert env.store.marks["uploads"]["reset_at"] == "now"
    assert env.read(env.uploads)["mark_id"] == env.store.marks["uploads"]["mark_id"]


def test_reset_all_recovers_every_failing_folder(env: Env, monkeypatch) -> None:
    _mark_all(env)
    healthy_id = env.store.marks["workspace"]["mark_id"]
    env.marker(env.uploads).unlink()
    env.marker(env.backups).unlink()
    monkeypatch.setenv("LUMOGIS_MOUNT_CHECK_RESET", "all")
    df.enforce_data_folders()
    st = _statuses(df.boot_results())
    assert st["uploads"] == "reset" and st["backups"] == "reset"
    assert st["workspace"] == "ok"
    assert env.store.marks["workspace"]["mark_id"] == healthy_id


def test_reset_does_not_fix_unwritable(env: Env, monkeypatch) -> None:
    if os.getuid() == 0:
        pytest.skip("root bypasses directory permissions")
    env.uploads.mkdir(parents=True)
    env.uploads.chmod(0o500)
    try:
        assert _statuses(df.check_data_folders(apply=False))["uploads"] == "unwritable"
        monkeypatch.setenv("LUMOGIS_MOUNT_CHECK_RESET", "all")
        with pytest.raises(RuntimeError) as exc:
            df.enforce_data_folders()
        assert f"user id {os.getuid()}" in str(exc.value)
        # VERIFY-PLAN: the override cannot fix permissions, so it is not offered.
        assert "=<ids> to .env" not in str(exc.value)
        assert "does not help with a folder Lumogis cannot read or write" in str(exc.value)
    finally:
        env.uploads.chmod(0o700)


def test_damaged_marker_refuses_and_reset_repairs(env: Env) -> None:
    _mark_all(env)
    env.marker(env.uploads).write_text("{not json")
    assert _statuses(df.check_data_folders(apply=False))["uploads"] == "damaged"
    st = _statuses(df.check_data_folders(apply=True, reset=frozenset({"uploads"})))
    assert st["uploads"] == "reset"
    assert df._read_marker(env.uploads)[0] == "valid"


def test_parse_reset_env(caplog) -> None:
    assert df.parse_reset_env(" Uploads , backups") == {"uploads", "backups"}
    assert df.parse_reset_env("all") == frozenset(df.FOLDER_IDS)
    with caplog.at_level(logging.WARNING):
        assert df.parse_reset_env("nope") == frozenset()
    assert "nope" in caplog.text
    assert df.parse_reset_env("") is None
    assert df.parse_reset_env(None) is None


# -- writes -------------------------------------------------------------------


def test_marker_write_is_atomic_and_compensates(env: Env, monkeypatch) -> None:
    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(df, "atomic_write_text", boom)
    results = df.check_data_folders(apply=True)
    assert _statuses(results)["workspace"] == "unwritable"
    assert env.store.marks == {}
    assert not env.marker(env.ws).exists()


def test_real_atomic_helper_leaves_no_temp_file_on_replace_failure(env: Env, monkeypatch) -> None:
    def boom(*_a, **_k):
        raise OSError("replace failed")

    monkeypatch.setattr("services._atomic_file.os.replace", boom)
    results = df.check_data_folders(apply=True)
    assert _statuses(results)["workspace"] == "unwritable"
    assert not list(env.ws.glob(".lumogis-folder*"))


def test_phase2_failure_keeps_earlier_folders_marked(env: Env, monkeypatch) -> None:
    real = df.atomic_write_text

    def fail_for_captures(path, text, mode=None):
        if Path(path).parent == env.captures:
            raise OSError("no space")
        return real(path, text, mode=mode)

    monkeypatch.setattr(df, "atomic_write_text", fail_for_captures)
    results = df.check_data_folders(apply=True)
    st = _statuses(results)
    assert st["captures"] == "unwritable"
    assert st["workspace"] == "marked_now" and st["uploads"] == "marked_now"
    assert env.marker(env.ws).exists() and "workspace" in env.store.marks
    assert env.marker(env.uploads).exists() and "uploads" in env.store.marks
    assert "captures" not in env.store.marks and not env.marker(env.captures).exists()
    monkeypatch.setattr(df, "atomic_write_text", real)


def test_container_path_change_updates_mark_path(env: Env, monkeypatch) -> None:
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(env.tmp / "up1"))
    _mark_all(env)
    moved = env.tmp / "up2"
    (env.tmp / "up1").rename(moved)
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(moved))
    st = _statuses(df.check_data_folders(apply=True))
    assert st["uploads"] == "ok"
    assert env.store.marks["uploads"]["path"] == str(moved)


def test_apply_false_never_writes(env: Env) -> None:
    results = df.check_data_folders(apply=False)
    assert {r.status for r in results} == {"unmarked"}
    assert env.store.writes == []
    assert not any(env.marker(f.path).exists() for f in df.data_folders())
    assert not env.uploads.exists()


def test_refused_boot_writes_nothing(env: Env) -> None:
    # backups marked in the store, its marker gone and no snapshot: the unmounted-disk case
    env.store.marks["backups"] = {"mark_id": str(uuid.uuid4()), "path": str(env.backups)}
    env.backups.mkdir()
    with pytest.raises(RuntimeError) as exc:
        df.enforce_data_folders()
    assert "Backups" in str(exc.value) and "Uploaded documents" not in str(exc.value)
    assert env.store.writes == []
    assert not list(env.tmp.rglob(".lumogis-folder*"))


# -- backups exception ------------------------------------------------------------


def test_backups_adopts_marker_after_restore(env: Env, caplog) -> None:
    _mark_all(env)
    other = str(uuid.uuid4())
    env.marker(env.backups).write_text(json.dumps({"folder": "backups", "mark_id": other}))
    # VERIFY-PLAN: the live (read-only) check adopts nothing, so it must not log that it did
    with caplog.at_level(logging.WARNING):
        df.check_data_folders(apply=False)
    assert "adopting" not in caplog.text and env.store.marks["backups"]["mark_id"] != other
    with caplog.at_level(logging.WARNING):
        results = df.check_data_folders(apply=True)
    backups = next(r for r in results if r.folder.id == "backups")
    assert backups.status == "ok" and "adopted the marker after a restore" in backups.detail
    assert env.store.marks["backups"]["mark_id"] == other
    assert "adopting" in caplog.text
    # row 4: no mark at all
    del env.store.marks["backups"]
    assert _statuses(df.check_data_folders(apply=True))["backups"] == "ok"
    assert env.store.marks["backups"]["mark_id"] == other


def test_backups_missing_marker_with_snapshots_remarks(env: Env) -> None:
    _mark_all(env)
    env.marker(env.backups).unlink()
    assert _statuses(df.check_data_folders(apply=False))["backups"] == "missing"
    snap = env.backups / "snapshots" / "20261101-030000"
    snap.mkdir(parents=True)
    (snap / "manifest.json").write_text("{}")
    st = _statuses(df.check_data_folders(apply=True))
    assert st["backups"] == "ok"
    assert env.read(env.backups)["mark_id"] == env.store.marks["backups"]["mark_id"]


def test_workspace_foreign_still_refuses(env: Env) -> None:
    _mark_all(env)
    env.marker(env.uploads).write_text(
        json.dumps({"folder": "uploads", "mark_id": str(uuid.uuid4())})
    )
    assert _statuses(df.check_data_folders(apply=False))["uploads"] == "foreign"


# -- diagnostics ------------------------------------------------------------------


def test_diagnostic_warnings_override_set(env: Env, monkeypatch) -> None:
    monkeypatch.setenv("LUMOGIS_MOUNT_CHECK_RESET", "uploads")
    assert "mount_check_override_set" in {w.code for w in df.diagnostic_warnings()}


def test_diagnostic_warnings_problem_while_running(env: Env) -> None:
    _mark_all(env)
    env.marker(env.uploads).unlink()
    assert "data_folder_problem" in {w.code for w in df.diagnostic_warnings()}
    items = {i.id: i for i in df.folder_status_items()}
    assert items["uploads"].status == "missing"
    assert items["workspace"].status == "ok"


def test_diagnostic_warnings_fail_soft(env: Env, caplog) -> None:
    env.store.fail = True
    with caplog.at_level(logging.WARNING):
        assert df.diagnostic_warnings() == []
        assert df.live_status() == ([], [])
    assert "live check failed" in caplog.text


def test_status_item_carries_boot_detail(env: Env) -> None:
    df.enforce_data_folders()
    items = {i.id: i for i in df.folder_status_items()}
    assert items["uploads"].status == "ok"
    assert items["uploads"].detail == "marked at this start-up"
    assert items["uploads"].host_hint == "WORKSPACE_HOST_DIR"


def test_library_folder_missing_warns_only(env: Env, monkeypatch) -> None:
    lib = env.tmp / "lib"
    lib.mkdir()
    monkeypatch.setenv("FILESYSTEM_ROOT", str(lib))
    env.store.add_file(lib / "a.txt")
    warns = df.library_folder_warnings()
    assert [w.code for w in warns] == ["library_folder_missing"]
    assert all(f.path != lib for f in df.data_folders())  # never a data folder


def test_library_folder_present_no_warning(env: Env, monkeypatch) -> None:
    lib = env.tmp / "lib"
    lib.mkdir()
    (lib / "a.txt").write_text("x")
    monkeypatch.setenv("FILESYSTEM_ROOT", str(lib))
    env.store.add_file(lib / "a.txt")
    assert df.library_folder_warnings() == []


def test_one_warning_per_code(env: Env, monkeypatch) -> None:
    _mark_all(env)
    env.marker(env.uploads).unlink()
    env.marker(env.captures).unlink()
    libs = []
    for name in ("lib1", "lib2"):
        lib = env.tmp / name
        lib.mkdir()
        env.store.add_file(lib / "a.txt")
        libs.append(str(lib))
    monkeypatch.setenv("INGEST_PATHS", json.dumps(libs))
    warns = df.diagnostic_warnings()
    codes = [w.code for w in warns]
    assert codes.count("data_folder_problem") == 1 and codes.count("library_folder_missing") == 1
    problem = next(w for w in warns if w.code == "data_folder_problem")
    assert "Uploaded documents" in problem.message and "Capture photos" in problem.message
    library = next(w for w in warns if w.code == "library_folder_missing")
    assert libs[0] in library.message and libs[1] in library.message


def test_live_status_runs_check_once(env: Env, monkeypatch) -> None:
    calls: list[bool] = []
    real = df.check_data_folders

    def spy(*, apply, reset=None):
        calls.append(apply)
        return real(apply=apply, reset=reset)

    monkeypatch.setattr(df, "check_data_folders", spy)
    monkeypatch.setattr(backup_status, "_BACKUP_ROOT", env.backups)
    monkeypatch.setattr(backup_status, "_SNAPSHOTS_DIR", env.backups / "snapshots")
    backup_status.clear_missing_files_cache_for_tests()
    resp = backup_status.build_backup_status_response()
    assert calls == [False]
    assert {i.id for i in resp.data_folders} == {"workspace", "uploads", "captures", "backups"}


# -- moved helpers --------------------------------------------------------------


def test_iter_missing_files_matches_count(env: Env) -> None:
    here = env.uploads / "u" / "keep.txt"
    here.parent.mkdir(parents=True)
    here.write_text("x")
    env.store.add_file(here)
    gone1, gone2 = env.uploads / "u" / "1_gone.txt", env.uploads / "u" / "2_gone.txt"
    env.store.add_file(gone1)
    env.store.add_file(gone2)
    env.store.add_file(gone2, scope="shared")  # the shared projection: same path
    env.store.add_file(env.ws / "inbox" / "cleared.txt")
    env.store.add_capture("u/c1/a.jpg")
    backup_status.clear_missing_files_cache_for_tests()
    counted = backup_status.count_missing_files()
    assert counted is not None and counted.total == 3
    assert counted.by_area["uploads"] == 2 and counted.by_area["captures"] == 1
    assert counted.by_area["inbox"] == 1
    items = {m.path: m for m in df.iter_missing_files()}
    assert len(items[str(gone2)].rows) == 2
    assert {r.scope for r in items[str(gone2)].rows} == {"personal", "shared"}
    assert sum(1 for m in items.values() if m.area == "captures") == 1
    backup_status.clear_missing_files_cache_for_tests()


def test_backup_root_alias_is_one_object() -> None:
    assert backup_status._BACKUP_ROOT is df.BACKUP_ROOT


# -- lifespan -----------------------------------------------------------------


def test_lifespan_refuses_on_missing_marker(env: Env, monkeypatch) -> None:
    import main
    from fastapi.testclient import TestClient

    folder = df.data_folders()[0]
    monkeypatch.setattr(
        df, "check_data_folders", lambda **_kw: [df.FolderResult(folder, "missing", "gone")]
    )
    # VERIFY-PLAN: tightened — other lifespan gates also say "STARTUP FAILED".
    with pytest.raises(RuntimeError, match="data folders do not look"):
        with TestClient(main.app):
            pass


def test_lifespan_checks_folders_before_any_writer() -> None:
    import main

    src = inspect.getsource(main.lifespan)
    at = src.index("enforce_data_folders(")
    assert src.index("_run_credential_key_check(") < at
    for later in (
        "load_plugins(",
        "ensure_stop_entities_file(",
        "start_watcher(",
        "start_ingest_path_watchers(",
        "scheduler.start(",
    ):
        assert at < src.index(later), later
