# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1189: the inbox folder misses nothing.

Lives in ``orchestrator/tests/``: the stores are in memory. The real ``ingest_file`` runs
against them, and the service failures are the real clients' exception classes.
"""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import threading
import time
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import psycopg2
import pytest
from ports.metadata_store import PoolExhaustedError
from qdrant_client.http.exceptions import ResponseHandlingException
from tests._fakes import MockVectorStore
from tests.helpers.ingest_harness import _Scanner

import config
from services import inbox_look
from services import ingest
from services import ollama_model_install
from services import projection

OWNER = "owner-1"
_RESPONSE_500 = httpx.Response(500, request=httpx.Request("POST", "http://ollama/api/embed"))
OLLAMA_500 = httpx.HTTPStatusError("500", request=_RESPONSE_500.request, response=_RESPONSE_500)
_RESPONSE_404 = httpx.Response(404, request=httpx.Request("POST", "http://ollama/api/embed"))
OLLAMA_404 = httpx.HTTPStatusError("404", request=_RESPONSE_404.request, response=_RESPONSE_404)
QDRANT_DOWN = ResponseHandlingException(httpx.ConnectError("refused"))
POSTGRES_DOWN = psycopg2.OperationalError("connection refused")


class Index:
    """``file_index`` and ``purged_documents``, as far as the inbox asks."""

    def __init__(self):
        self.rows: list[dict] = []
        self.gone: list[dict] = []
        self.ids = 0
        self.up = True
        self.fail: BaseException | None = None  # raised by every query
        self.fail_on = ""  # only by queries with this text

    def ping(self):
        return self.up

    def transaction(self):
        return contextlib.nullcontext()

    def _check(self, sql):
        if self.fail is not None and self.fail_on in sql:
            raise self.fail

    def row(self, path, user=OWNER):
        found = [r for r in self.rows if r["file_path"] == str(path) and r["user_id"] == user]
        return found[0] if found else None

    def add(self, path, user=OWNER, file_hash="h", state=(None, None), updated_at=None):
        self.ids += 1
        row = {
            "id": self.ids,
            "user_id": user,
            "file_path": str(path),
            "file_hash": file_hash,
            "chunk_count": 1,
            "ingest_version": ingest.INGEST_VERSION,
            "source_mtime_ns": state[0],
            "source_size": state[1],
            "updated_at": updated_at or datetime.now(timezone.utc),
        }
        self.rows.append(row)
        return row

    def delete(self, path, *, state: bool = True, at: datetime | None = None):
        """What a purge leaves behind: no row, and a tombstone with the row's state."""
        row = self.row(path)
        self.rows.remove(row)
        self.gone.append(
            {
                "file_path": str(path),
                "source_mtime_ns": row["source_mtime_ns"] if state else None,
                "source_size": row["source_size"] if state else None,
                "purged_at": at or datetime.now(timezone.utc),
            }
        )

    def _matching(self, rows, sql, value):
        if " LIKE " in sql:
            return [r for r in rows if r["file_path"].startswith(value[:-1].replace("\\", ""))]
        return [r for r in rows if r["file_path"] == value]

    def fetch_all(self, sql, params=()):
        self._check(sql)
        if "FROM purged_documents" in sql:
            return self._matching(self.gone, sql, params[0])
        if "FROM file_index" in sql:
            return [dict(r) for r in self._matching(self.rows, sql, params[0])]
        return []

    def fetch_one(self, sql, params=()):
        self._check(sql)
        if sql.startswith("INSERT INTO file_index"):
            self.execute(sql, params)
            return {"id": self.row(params[0], params[4])["id"]}
        if sql.startswith("UPDATE file_index SET file_hash"):  # a re-read, by id
            file_hash, count, _ext, _version, _ocr, doc_id = params
            for row in self.rows:
                if row["id"] == doc_id:
                    row.update(
                        file_hash=file_hash,
                        chunk_count=count,
                        updated_at=datetime.now(timezone.utc),
                    )
                    return {"id": doc_id}
            return None
        if sql.startswith("SELECT EXISTS (SELECT 1 FROM users WHERE id = %s) AS member"):
            user, doc_id, _user, path = params  # finish_if_deleted
            return {
                "member": True,
                "own": any(r["id"] == doc_id for r in self.rows),
                "other": self.row(path, user) is not None,
            }
        if "FROM file_index" not in sql or "SELECT EXISTS" in sql:
            return None
        if sql.startswith("SELECT id, file_hash, chunk_count"):
            row = self.row(params[0], params[1])
        else:
            row = self.row(params[1], params[0])
        return dict(row) if row else None

    def execute(self, sql, params=()):
        self._check(sql)
        if sql.startswith("INSERT INTO file_index"):
            path, file_hash, _ext, count, user, _version, _ocr = params
            row = self.row(path, user) or self.add(path, user)
            row.update(
                file_hash=file_hash, chunk_count=count, updated_at=datetime.now(timezone.utc)
            )
        elif sql.startswith("UPDATE file_index SET source_mtime_ns = NULL"):
            for row in self.rows:
                if row["id"] == params[0]:
                    row.update(source_mtime_ns=None, source_size=None)
        elif sql.startswith("UPDATE file_index SET source_mtime_ns"):
            mtime, size, doc_id, file_hash = params
            for row in self.rows:
                if row["id"] == doc_id and row["file_hash"] == file_hash:
                    row.update(source_mtime_ns=mtime, source_size=size)
        elif sql.startswith("UPDATE file_index SET chunk_count = 0"):
            count_row = self.row(params[5], params[6])
            count_row.update(chunk_count=0, file_hash=params[0])


class Vectors(MockVectorStore):
    def __init__(self):
        super().__init__()
        self.up = True
        self.fail: BaseException | None = None

    def ping(self):
        return self.up

    def upsert(self, *args, **kwargs):
        if self.fail is not None:
            raise self.fail
        super().upsert(*args, **kwargs)

    def text(self) -> str:
        return " ".join(p["payload"]["text"] for p in self._collections.get("documents", []))


class Embedder:
    def __init__(self):
        self.up = True
        self.fail: BaseException | None = None

    def ping(self):
        return self.up

    def embed(self, text):
        return [0.0, 1.0]

    def embed_batch(self, texts):
        if self.fail is not None:
            raise self.fail
        return [[0.0, 1.0] for _ in texts]


@pytest.fixture
def env(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    inbox = workspace / "inbox"
    inbox.mkdir(parents=True)
    monkeypatch.setenv("WORKSPACE_PATH", str(workspace))
    monkeypatch.setenv("LUMOGIS_INBOX_PATH", str(inbox))
    monkeypatch.setenv("LUMOGIS_INBOX_MODE", "event")
    monkeypatch.setenv("INBOX_OWNER_USER_ID", OWNER)
    monkeypatch.setenv("LUMOGIS_INBOX_STABILITY_DELAY_MS", "500")

    e = SimpleNamespace(inbox=inbox.resolve(), ms=Index(), vs=Vectors(), emb=Embedder())
    e.quarantine = workspace / "quarantine"
    e.extracted = []  # one name per extraction
    e.extract_delay = 0.0
    e.extract = lambda path: Path(path).read_text(encoding="utf-8")
    e.copies = []  # one path per shared-copy rebuild
    e.copy_ok = True
    e.clock = 1000.0

    def extractor(path):
        e.extracted.append(Path(path).name)
        time.sleep(e.extract_delay)
        return e.extract(path)

    def reproject(user_id, path, **_):
        e.copies.append(path)
        return e.copy_ok

    monkeypatch.setattr(config, "get_metadata_store", lambda: e.ms)
    monkeypatch.setattr(config, "get_vector_store", lambda: e.vs)
    monkeypatch.setattr(config, "get_embedder", lambda: e.emb)
    monkeypatch.setattr(config, "get_injection_scanner", lambda: _Scanner())
    monkeypatch.setattr(config, "get_graph_mode", lambda: "disabled")
    monkeypatch.setattr(config, "get_extractors", lambda: {".txt": extractor})
    monkeypatch.setattr(ingest.hooks, "fire_background", lambda *a, **k: None)
    monkeypatch.setattr(ingest, "_emit_document_ingested_and_entities", lambda **k: [])
    monkeypatch.setattr(projection, "reproject_shared_on_reingest", reproject)
    monkeypatch.setattr(inbox_look, "time", SimpleNamespace(monotonic=lambda: e.clock))
    monkeypatch.setattr(ingest._PerformanceGuard, "wait_if_needed", lambda self: None)
    inbox_look.reset()
    yield e
    ingest.stop_watcher()
    inbox_look.reset()


def _write(env, name="a.txt", text="hello", mtime: float | None = None) -> str:
    path = env.inbox / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return str(path)


def _stat(path) -> tuple[int, int]:
    st = os.stat(path)
    return st.st_mtime_ns, st.st_size


def _read_whole(env, path) -> bool:
    row = env.ms.row(path)
    return bool(row) and (row["source_mtime_ns"], row["source_size"]) == _stat(path)


def _wait(condition, timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "not read in time"
        time.sleep(0.05)


def _look(env, after: float = 7200.0) -> None:
    """A look ``after`` seconds later, by default past every pause."""
    env.clock += after
    inbox_look.look()


@pytest.fixture
def watching(env, real_filesystem_watchers):
    ingest.start_watcher()
    return env


# ── 1: a real observer ──────────────────────────────────────────────────────


def test_a_copy_that_keeps_growing_is_read_whole(watching):
    path = watching.inbox / "grows.txt"
    with path.open("w", encoding="utf-8") as out:
        for i in range(15):
            out.write(f"part{i} ")
            out.flush()
            time.sleep(0.2)
    _wait(lambda: _read_whole(watching, path))
    assert "part14" in watching.vs.text()


def test_a_copy_that_pauses_ends_with_the_whole_text(watching):
    path = watching.inbox / "pauses.txt"
    with path.open("w", encoding="utf-8") as out:
        out.write("first ten ")
        out.flush()
        time.sleep(1.5)
        assert watching.ms.row(path) is not None  # read in part
        out.write("and then the rest of it")
    _wait(lambda: _read_whole(watching, path))
    assert "the rest of it" in watching.vs.text()


def test_a_save_in_place_is_read(watching):
    path = _write(watching, text="first version")
    _wait(lambda: _read_whole(watching, path))
    _write(watching, text="second version, longer")
    _wait(lambda: _read_whole(watching, path) and "second version" in watching.vs.text())


def test_created_and_closed_read_once(env):
    path = _write(env)
    handler = ingest._InboxHandler(owner_user_id=OWNER)
    handler.on_created(SimpleNamespace(is_directory=False, src_path=path))
    handler.on_closed(SimpleNamespace(is_directory=False, src_path=path))
    assert env.extracted == ["a.txt"]


# ── 2, 3: what a look lists ─────────────────────────────────────────────────


def test_files_from_before_the_start_are_read_and_others_are_not(env):
    wanted = [_write(env, "a.txt"), _write(env, "sub/deeper/b.txt")]
    _write(env, "c.part")
    _write(env, ".hidden.txt")
    _write(env, ".folder/d.txt")
    outside = env.inbox.parent / "outside.txt"
    outside.write_text("nope", encoding="utf-8")
    (env.inbox / "link.txt").symlink_to(outside)

    _look(env)

    assert sorted(r["file_path"] for r in env.ms.rows) == sorted(wanted)
    assert all(_read_whole(env, p) for p in wanted)


def test_a_marked_inbox_is_looked_through_but_not_a_marked_folder_below(env):
    (env.inbox / ".lumogis-folder").write_text("{}", encoding="utf-8")
    path = _write(env)
    _write(env, "data/b.txt")
    (env.inbox / "data" / ".lumogis-folder").write_text("{}", encoding="utf-8")

    _look(env)

    assert [r["file_path"] for r in env.ms.rows] == [path]


# ── 4: services ─────────────────────────────────────────────────────────────


def test_a_failing_query_during_an_event_does_not_end_the_watcher(watching):
    watching.ms.fail, watching.ms.fail_on = POSTGRES_DOWN, "SELECT id, file_hash"
    _write(watching, "first.txt")
    time.sleep(1.0)
    watching.ms.fail = None
    path = _write(watching, "second.txt")
    _wait(lambda: _read_whole(watching, path))
    assert ingest._observer.is_alive()


def test_ollama_500_with_every_ping_fine_moves_nothing_and_pauses_grow(env):
    path = _write(env)
    env.emb.fail = OLLAMA_500
    for _ in range(5):
        _look(env)
    assert os.path.exists(path) and not env.quarantine.exists()
    assert len(env.extracted) == 5

    inbox_look.reset()
    env.extracted.clear()
    tried_at = []
    start = env.clock
    for _ in range(100):  # a look every two minutes
        before = len(env.extracted)
        _look(env, after=120)
        if len(env.extracted) > before:
            tried_at.append(env.clock - start)
    gaps = [int((b - a) / 60) for a, b in zip(tried_at, tried_at[1:])]
    assert gaps[:5] == [2, 4, 8, 16, 32]
    assert max(gaps) == 60


@pytest.mark.parametrize(
    "store, exc, answers",
    [
        ("vs", QDRANT_DOWN, False),
        ("ms", POSTGRES_DOWN, False),
        ("emb", OLLAMA_500, True),
        ("emb", OLLAMA_404, False),
        ("emb", OSError(errno.ENOSPC, "no space"), True),
        ("emb", OSError(errno.EIO, "input/output error"), True),
        ("emb", OSError(errno.ESTALE, "stale file handle"), True),
        ("emb", PoolExhaustedError("no connection free"), True),
    ],
)
def test_a_failing_service_leaves_the_file_and_a_later_look_reads_it(env, store, exc, answers):
    path = _write(env)
    target = getattr(env, store)
    if store == "ms":
        env.ms.fail_on = "INSERT INTO file_index"
    wrapped = RuntimeError("embed failed")
    wrapped.__cause__ = exc  # found behind another error too
    ingest_file = ingest.ingest_file

    def going_away(*args, **kwargs):
        try:
            return ingest_file(*args, **kwargs)
        finally:
            target.up = answers

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ingest, "ingest_file", going_away)
        for failure in (exc, exc, exc, wrapped):
            target.fail = failure
            target.up = True  # it goes away during the read
            _look(env)
    assert len(env.extracted) == 4
    assert os.path.exists(path) and not env.quarantine.exists()

    target.fail, target.up = None, True
    _look(env)
    assert _read_whole(env, path)


def test_a_look_does_nothing_while_a_service_or_the_model_is_missing(env, monkeypatch):
    _write(env)
    env.emb.up = False
    _look(env)
    env.emb.up = True
    monkeypatch.setattr(ollama_model_install, "jobs_may_run", lambda: False)
    _look(env)
    assert env.extracted == []


def test_a_look_stops_when_a_service_goes_away(env):
    _write(env, "a.txt")
    _write(env, "b.txt")
    tried = []

    def down(path, **_):
        tried.append(path)
        env.vs.up = False
        raise QDRANT_DOWN

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ingest, "ingest_file", down)
        _look(env)
    assert len(tried) == 1
    assert inbox_look._failed == {}  # not counted


# ── 5, 6: the file itself ───────────────────────────────────────────────────


def _broken(env):
    def extract(_path):
        raise ValueError("unreadable")

    env.extract = extract


def test_a_broken_file_goes_after_three_tries_and_a_minute(env, monkeypatch):
    monkeypatch.setattr(inbox_look, "LOOK_INTERVAL_S", 0)  # no pause between the tries
    path = _write(env)
    _broken(env)
    handler_read = lambda: inbox_look.read(path, user_id=OWNER, source="watcher")  # noqa: E731
    for _ in range(3):  # within 60 s
        handler_read()
        env.clock += 10
    assert os.path.exists(path)
    env.clock += 60
    handler_read()
    assert not os.path.exists(path)
    assert len(list(env.quarantine.glob("*.error.json"))) == 1


def test_a_changed_broken_file_starts_again(env):
    path = _write(env)
    _broken(env)
    _look(env)
    _look(env)
    _write(env, text="still broken, but other")
    _look(env)
    _look(env)
    assert os.path.exists(path)
    _look(env)
    assert not os.path.exists(path)


def test_a_file_that_changes_while_it_fails_is_not_counted(env):
    path = _write(env)

    def extract(p):
        with open(p, "a", encoding="utf-8") as out:
            out.write("more")
        raise ValueError("half a file")

    env.extract = extract
    for _ in range(5):
        _look(env)
    assert os.path.exists(path) and not env.quarantine.exists()


@pytest.mark.parametrize("kind", ["no text", "too large", "blocked"])
def test_a_file_that_gives_nothing_is_read_once_until_it_changes(env, monkeypatch, kind):
    ingest_calls = []
    safe = ingest._ingest_file_safe
    monkeypatch.setattr(
        ingest, "_ingest_file_safe", lambda *a, **k: ingest_calls.append(1) or safe(*a, **k)
    )
    text = "hello"
    if kind == "no text":
        env.extract = lambda _p: ""
    elif kind == "too large":
        monkeypatch.setattr(config, "get_inbox_max_file_bytes", lambda: 3)
    else:
        blocked = {
            "text": "",
            "blocked_high": True,
            "pattern_hits": ["x"],
            "injection_flagged": True,
            "max_severity": "high",
        }
        monkeypatch.setattr(ingest, "sanitise_at_ingest", lambda *a, **k: blocked)
    _write(env, text=text)
    for _ in range(3):
        _look(env)
    assert len(ingest_calls) == 1 and env.ms.rows == []
    _write(env, text=text + " again")
    _look(env)
    assert len(ingest_calls) == 2


# ── 7: deleted stays deleted ────────────────────────────────────────────────


def _indexed_then_deleted(env, *, state=True, mtime=None, at=None) -> str:
    path = _write(env, mtime=mtime)
    _look(env)
    env.ms.delete(path, state=state, at=at)
    env.extracted.clear()
    return path


@pytest.mark.parametrize("mtime", [None, 4_000_000_000], ids=["now", "file time in the future"])
def test_a_deleted_document_is_not_read_again(env, mtime):
    path = _indexed_then_deleted(env, mtime=mtime)
    _look(env)
    inbox_look.reset()  # a restart
    _look(env)
    assert env.extracted == [] and env.ms.row(path) is None


@pytest.mark.parametrize("mtime", [1_000_000, 4_000_000_000], ids=["older", "newer"])
def test_a_replacement_of_a_deleted_file_is_read(env, mtime):
    path = _indexed_then_deleted(env)
    _write(env, text="another file", mtime=mtime)
    _look(env)
    assert env.ms.row(path) is not None


def test_a_deleted_file_closed_unchanged_stays_deleted(env):
    path = _indexed_then_deleted(env)
    with open(path, "a", encoding="utf-8"):
        pass
    ingest._InboxHandler(OWNER).on_closed(SimpleNamespace(is_directory=False, src_path=path))
    assert env.extracted == []


def test_a_deleted_file_dropped_in_again_is_read(env):
    path = _indexed_then_deleted(env)
    away = env.inbox.parent / "a.txt"
    shutil.move(path, away)  # keeps time and size
    shutil.move(away, path)
    ingest._InboxHandler(OWNER).on_created(SimpleNamespace(is_directory=False, src_path=path))
    assert env.ms.row(path) is not None


def test_a_dropped_file_is_not_lost_to_an_outage(env):
    path = _indexed_then_deleted(env)
    env.emb.fail = QDRANT_DOWN
    ingest._InboxHandler(OWNER).on_created(SimpleNamespace(is_directory=False, src_path=path))
    assert env.ms.row(path) is None
    env.emb.fail = None
    _look(env)
    assert env.ms.row(path) is not None
    env.ms.delete(path)  # read once: the drop is over
    _look(env)
    assert env.ms.row(path) is None


@pytest.mark.parametrize("deleted_after_the_file, read", [(True, False), (False, True)])
def test_a_tombstone_without_a_state_goes_by_time(env, deleted_after_the_file, read):
    at = datetime.now(timezone.utc) + timedelta(hours=1 if deleted_after_the_file else -1)
    path = _indexed_then_deleted(env, state=False, at=at)
    _look(env)
    assert (env.ms.row(path) is not None) is read


def test_a_document_deleted_during_a_look_is_not_read_back(env, monkeypatch):
    _write(env, "a.txt")
    second = _write(env, "b.txt")
    _look(env)
    for row in env.ms.rows:  # as before this update: both are looked at once
        row.update(source_mtime_ns=None, source_size=None)
    read = inbox_look._read_locked

    def delete_the_other(path, **kwargs):
        if path.endswith("a.txt"):
            env.ms.delete(second, state=False)
        return read(path, **kwargs)

    monkeypatch.setattr(inbox_look, "_read_locked", delete_the_other)
    _look(env)
    assert env.ms.row(second) is None


def _delete(env, path):
    """A purge: the row, its tombstone and its points."""
    env.ms.delete(path)
    env.vs._collections.clear()


def _stays_deleted(env, path):
    _look(env)
    inbox_look.reset()  # a restart
    _look(env)
    assert env.ms.row(path) is None and env.vs.text() == ""


@pytest.mark.parametrize("why", ["household copy failed", "partly blocked"])
def test_a_replacement_read_in_part_and_then_deleted_stays_deleted(env, monkeypatch, why):
    path = _write(env, text="one")
    _look(env)
    if why == "partly blocked":
        real = ingest._ingest_chunked_text
        monkeypatch.setattr(ingest, "_ingest_chunked_text", lambda **k: (real(**k)[0], 1))
    else:
        env.copy_ok = False
    _write(env, text="two, longer")
    _look(env)
    assert "two" in env.vs.text()
    _delete(env, path)
    env.copy_ok = True
    _stays_deleted(env, path)


def test_a_dropped_file_read_in_part_and_then_deleted_stays_deleted(env):
    env.copy_ok = False
    path = _write(env)
    ingest._InboxHandler(OWNER).on_created(SimpleNamespace(is_directory=False, src_path=path))
    assert env.ms.row(path) is not None
    _delete(env, path)
    env.copy_ok = True
    _stays_deleted(env, path)


def test_a_document_deleted_while_the_look_waits_for_the_lock_stays_deleted(env, monkeypatch):
    path = _write(env)
    _look(env)
    env.ms.row(path).update(source_mtime_ns=None, source_size=None)  # as before this update
    read = inbox_look._read

    def delete_first(*args, **kwargs):
        assert inbox_look._read_lock.locked()
        _delete(env, path)  # done while the look waited
        monkeypatch.setattr(inbox_look, "_read", read)
        return read(*args, **kwargs)

    monkeypatch.setattr(inbox_look, "_read", delete_first)
    env.extracted.clear()
    _look(env)
    assert env.extracted == []
    _stays_deleted(env, path)


@pytest.mark.parametrize(
    "when",
    ["while extracting", "while extracting a partly blocked text", "after the row is written"],
)
def test_a_document_deleted_while_its_file_is_read_stays_deleted(env, monkeypatch, when):
    path = _write(env, text="one")
    _look(env)

    def delete_once(*_a, **_k):
        monkeypatch.setattr(ingest, "_emit_document_ingested_and_entities", lambda **k: [])
        env.extract = plain
        _delete(env, path)
        return []

    plain = env.extract
    if when == "while extracting a partly blocked text":  # writes points, but no row
        real = ingest._ingest_chunked_text
        monkeypatch.setattr(ingest, "_ingest_chunked_text", lambda **k: (real(**k)[0], 1))
    if when.startswith("while extracting"):
        env.extract = lambda p: (plain(p), delete_once())[0]
    else:
        monkeypatch.setattr(ingest, "_emit_document_ingested_and_entities", delete_once)
    _write(env, text="two, longer")
    _look(env)
    assert env.ms.row(path) is None  # the read never makes a new row for it
    _stays_deleted(env, path)


def test_a_replacement_that_hit_an_outage_is_still_read(env):
    path = _write(env, text="one")
    _look(env)
    _write(env, text="two, longer")
    env.emb.fail = QDRANT_DOWN
    _look(env)
    env.emb.fail = None
    _look(env)
    assert _read_whole(env, path) and "two" in env.vs.text()


# ── 8: another account ──────────────────────────────────────────────────────


def test_another_accounts_document_gets_no_second_owner(env):
    path = _write(env)
    env.ms.add(path, user="someone-else", updated_at=datetime.now(timezone.utc))
    _look(env)
    assert env.extracted == [] and env.ms.row(path) is None
    _write(env, text="changed since", mtime=time.time() + 60)
    _look(env)
    assert env.ms.row(path) is not None


# ── 9, 10: changes and what is stored ───────────────────────────────────────


def test_a_file_changed_while_it_was_read_is_read_again(env):
    path = _write(env, text="old")
    plain = env.extract

    def change_after(p):
        text = plain(p)
        Path(p).write_text("new text", encoding="utf-8")
        env.extract = plain
        return text

    env.extract = change_after
    _look(env)
    _look(env)
    assert _read_whole(env, path) and "new text" in env.vs.text()


def test_a_replacement_with_an_older_time_is_read(env):
    path = _write(env)
    _look(env)
    _write(env, text="from an archive", mtime=1_000_000)
    _look(env)
    assert _read_whole(env, path) and "from an archive" in env.vs.text()


def test_an_unchanged_file_is_not_opened_again(env, monkeypatch):
    _write(env)
    _look(env)
    hashed = []
    monkeypatch.setattr(ingest, "_file_hash", lambda p: hashed.append(p))
    _look(env)
    assert hashed == []


def test_an_empty_hash_is_read_again(env):
    path = _write(env)
    _look(env)
    env.ms.row(path)["file_hash"] = ""
    _look(env)
    assert env.extracted == ["a.txt", "a.txt"] and env.ms.row(path)["file_hash"]


def test_a_row_without_a_state_and_the_same_hash_is_not_extracted(env):
    path = _write(env)
    env.ms.add(path, file_hash=ingest._file_hash(path))
    _look(env)
    assert env.extracted == [] and _read_whole(env, path)


# ── 11: the household's copy ────────────────────────────────────────────────


@pytest.mark.parametrize("hash_skip", [False, True])
def test_the_shared_copy_is_rebuilt_before_the_state_is_stored(env, hash_skip):
    path = _write(env)
    if hash_skip:
        env.ms.add(path, file_hash=ingest._file_hash(path))
    env.copy_ok = False
    _look(env)
    assert env.copies == [path] and not _read_whole(env, path)
    env.copy_ok = True
    _look(env)
    assert env.copies == [path, path] and _read_whole(env, path)


# ── 12: time, throttle, lock ────────────────────────────────────────────────


def test_a_look_over_its_time_ends_and_the_next_goes_on(env, monkeypatch):
    monkeypatch.setattr(inbox_look, "LOOK_SLICE_S", -1)
    _write(env, "a.txt")
    _write(env, "b.txt")
    _look(env)
    assert env.extracted == ["a.txt"]
    _look(env)
    assert env.extracted == ["a.txt", "b.txt"]


def test_the_throttle_waits_between_real_reads_and_outside_the_lock(env, monkeypatch):
    waits = []
    monkeypatch.setattr(
        ingest._PerformanceGuard,
        "wait_if_needed",
        lambda self: waits.append(inbox_look._read_lock.locked()),
    )
    for name in ("a.txt", "b.txt", "c.txt"):
        _write(env, name)
    _look(env)
    assert waits == [False, False]

    waits.clear()
    for row in env.ms.rows:  # stored before this update: only the hash is compared
        row.update(source_mtime_ns=None, source_size=None)
    _look(env)
    assert waits == []


def test_a_look_and_an_event_at_once_read_once(env):
    path = _write(env)
    env.extract_delay = 0.5
    threads = [
        threading.Thread(
            target=inbox_look.read, args=(path,), kwargs={"user_id": OWNER, "source": s}
        )
        for s in ("watcher", "poll")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert env.extracted == ["a.txt"]


# ── 13: the job ─────────────────────────────────────────────────────────────


_REAL_SCHEDULE = ingest.schedule_inbox_poll


@pytest.mark.parametrize("mode, seconds", [("event", 120), ("poll", 7), ("off", None)])
def test_the_look_is_scheduled_with_a_first_run_at_once(env, monkeypatch, mode, seconds):
    monkeypatch.setenv("LUMOGIS_INBOX_MODE", mode)
    monkeypatch.setenv("LUMOGIS_INBOX_POLL_INTERVAL_S", "7")
    jobs = []
    scheduler = SimpleNamespace(running=True, add_job=lambda *a, **k: jobs.append(k))
    monkeypatch.setattr(config, "get_scheduler", lambda: scheduler)
    _REAL_SCHEDULE()
    if seconds is None:
        assert jobs == []
        return
    (job,) = jobs
    assert job["seconds"] == seconds and job["id"] == "inbox_poll"
    assert (datetime.now(timezone.utc) - job["next_run_time"]).total_seconds() < 5


# ── library ─────────────────────────────────────────────────────────────────


def test_a_library_file_over_the_limit_says_so(env, monkeypatch):
    from services.batch_handlers import ingest_watch_file as handler
    from services.ingest_progress import TOO_LARGE_MESSAGE

    monkeypatch.setattr(config, "get_inbox_max_file_bytes", lambda: 3)
    path = _write(env)
    said = handler.handle(
        user_id=OWNER, payload=handler.IngestWatchFilePayload(path=path), job_id=1
    )
    assert said == TOO_LARGE_MESSAGE and env.extracted == []


def test_the_library_watcher_queues_a_closed_file(env, monkeypatch):
    queued = []
    monkeypatch.setattr(ingest, "enqueue_ingest_watch_file", lambda p, **k: queued.append(str(p)))
    path = _write(env)
    handler = ingest._IngestPathHandler(owner_user_id=OWNER, root=env.inbox)
    handler.on_closed(SimpleNamespace(is_directory=False, src_path=path))
    assert queued == [path]


def test_the_library_watcher_outlives_a_file_it_cannot_handle(env, monkeypatch):
    def boom(*_a, **_k):
        raise psycopg2.OperationalError("connection refused")

    monkeypatch.setattr(ingest, "enqueue_ingest_watch_file", boom)
    path = _write(env)
    handler = ingest._IngestPathHandler(owner_user_id=OWNER, root=env.inbox)
    handler.on_closed(SimpleNamespace(is_directory=False, src_path=path))  # no exception


def test_a_state_is_not_stored_for_a_file_changed_since(env):
    path = _write(env, text="same words", mtime=1_000_000)
    _look(env)
    row = env.ms.row(path)
    before = _stat(path)
    os.utime(path, (2_000_000, 2_000_000))  # touched after the read: same content
    assert not ingest.remember_read_state(row["id"], row["file_hash"], path, before)
    assert ingest.remember_read_state(row["id"], row["file_hash"], path, _stat(path))


def test_a_file_that_grew_over_the_limit_during_the_wait_is_not_read(env, monkeypatch):
    path = _write(env, text="ab")
    monkeypatch.setattr(config, "get_inbox_max_file_bytes", lambda: 3)

    def grows(p, **_):
        _write(env, text="abcdefgh")
        return True

    monkeypatch.setattr(ingest, "wait_for_stable_file", grows)
    _look(env)
    assert env.extracted == [] and env.ms.row(path) is None


def test_a_state_that_gave_nothing_is_forgotten_after_a_read(env):
    env.extract = lambda p: "" if Path(p).stat().st_size == 1 else "words"
    path = _write(env, text="a", mtime=1_000_000)
    _look(env)  # nothing to get in this state
    _write(env, text="longer", mtime=2_000_000)
    _look(env)
    _write(env, text="a", mtime=1_000_000)  # back again
    env.extracted.clear()
    _look(env)
    assert env.extracted == ["a.txt"] and env.ms.row(path) is not None
