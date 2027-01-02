# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The inbox: decide what still has to be read, and read it.

A look walks the inbox at start and then on an interval, and reads every file that was not
read in its present state (time and size). File events (:mod:`services.ingest`) only make
it faster. What was read is stored on the file's ``file_index`` row. Files that leave no
complete row are remembered in memory, so after a restart they are read once more.
"""

from __future__ import annotations

import errno
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from pathlib import PurePosixPath
from typing import Literal

import httpx
import psycopg2
from ports.metadata_store import PoolExhaustedError
from qdrant_client.http.exceptions import ApiException

import config
from services import data_folders
from services import family_sync
from services import ingest
from services import ollama_model_install
from services import unread_files

_log = logging.getLogger(__name__)

LOOK_INTERVAL_S = 120
MAX_FAILED_READS = 3
QUARANTINE_AFTER_S = 60.0
LOOK_SLICE_S = 300.0
_MAX_PAUSE_S = 3600

Stat = tuple[int, int]  # (mtime_ns, size)
Outcome = Literal["done", "later", "away"]


@dataclass
class _Failed:
    st: Stat
    counted: int = 0
    first: float = 0.0
    tries: int = 0
    not_before: float = 0.0


_state_lock = threading.Lock()
_settled: dict[str, Stat] = {}
_failed: dict[str, _Failed] = {}
# Created or moved in, and not read yet: read even if the same file was deleted before.
_dropped: set[str] = set()
# The watcher's thread and the look's must not read at the same time.
_read_lock = threading.Lock()
_away_logged = False


def reset() -> None:
    """Forget everything, as after a restart."""
    global _away_logged
    with _state_lock:
        _settled.clear()
        _failed.clear()
        _dropped.clear()
    _away_logged = False


def _key(path: str | Path) -> str:
    return str(Path(path).resolve(strict=False))


def _stat(path: str) -> Stat:
    st = os.stat(path)
    return st.st_mtime_ns, st.st_size


def _state(row: dict) -> Stat | None:
    mtime, size = row.get("source_mtime_ns"), row.get("source_size")
    return None if mtime is None or size is None else (int(mtime), int(size))


# ---------------------------------------------------------------------------
# What the index knows
# ---------------------------------------------------------------------------


def _load(owner: str, op: Literal["=", "LIKE"], value: str) -> tuple[dict, dict, dict]:
    """``(own rows, other accounts' rows, deletions)`` by path, for one path or a prefix."""
    ms = config.get_metadata_store()
    rows = ms.fetch_all(
        "SELECT id, user_id, file_path, file_hash, source_mtime_ns, source_size, updated_at "
        # SCOPE-EXEMPT: paths only decide what is read; nothing of another account is
        # returned or logged.
        "FROM file_index WHERE scope = 'personal' AND published_from IS NULL "
        f"AND file_path {op} %s",
        (value,),
    )
    own: dict[str, dict] = {}
    others: dict[str, list[dict]] = {}
    for row in rows or []:
        if str(row["user_id"]) == owner:
            own[row["file_path"]] = row
        else:
            others.setdefault(row["file_path"], []).append(row)
    deletions = ms.fetch_all(
        "SELECT DISTINCT file_path, source_mtime_ns, source_size, purged_at "
        # SCOPE-EXEMPT: as above, a deleted path of any account is not read again.
        f"FROM purged_documents WHERE file_path {op} %s",
        (value,),
    )
    tombstones: dict[str, list[dict]] = {}
    for row in deletions or []:
        tombstones.setdefault(row["file_path"], []).append(row)
    return own, others, tombstones


def _wants_reading(
    st: Stat, own: dict | None, others: list[dict], tombstones: list[dict], dropped: bool
) -> bool:
    if own is not None:
        return not own.get("file_hash") or _state(own) != st
    if dropped:
        return True
    mtime = st[0] / 1e9
    # Another account's document, unchanged since: no second owner.
    if any(o.get("updated_at") and mtime <= o["updated_at"].timestamp() for o in others):
        return False
    # Deleted stays deleted. NOTE: in ``poll`` mode, or while Lumogis is off, a deleted
    # file put back with the same time and size is not noticed (upload it, or save it).
    for gone in tombstones:
        state = _state(gone)
        if state == st:
            return False
        if state is None and gone["purged_at"].timestamp() >= mtime:
            return False
    return True


# ---------------------------------------------------------------------------
# Reading one file
# ---------------------------------------------------------------------------


def _done(path: str) -> None:
    with _state_lock:
        _settled.pop(path, None)
        _dropped.discard(path)
        _failed.pop(path, None)


def _settle(path: str, st: Stat) -> None:
    """Nothing more to get from the file in this state."""
    _done(path)
    with _state_lock:
        _settled[path] = st


def dropped(path: str | Path) -> None:
    """A file was created or moved into the inbox."""
    key = _key(path)
    with _state_lock:
        _dropped.add(key)
        _settled.pop(key, None)
        _failed.pop(key, None)


def _resting(path: str, st: Stat) -> bool:
    with _state_lock:
        failed = _failed.get(path)
        paused = failed is not None and failed.st == st and time.monotonic() < failed.not_before
        return paused or _settled.get(path) == st


def read(path: str | Path, *, user_id: str, source: str) -> Outcome:
    """Read a file for ``user_id`` if it has to be read. Never raises."""
    return _read_locked(_key(path), user_id=user_id, source=source)[0]


def _read_locked(path: str, *, user_id: str, source: str) -> tuple[Outcome, bool]:
    """``(outcome, whether the file was really read)``."""
    with _read_lock:
        try:
            return _read(path, user_id=user_id, source=source)
        except Exception:  # noqa: BLE001 - an exception would end the watcher's thread
            _log.warning("inbox: a file was not handled: %s", path, exc_info=True)
            return ("later" if ingest.services_answer() else "away"), True


def _own_row(user_id: str, path: str) -> dict | None:
    return config.get_metadata_store().fetch_one(
        "SELECT id, file_hash, source_mtime_ns, source_size FROM file_index "
        # SCOPE-EXEMPT: the inbox owner's own source row.
        "WHERE user_id = %s AND file_path = %s AND scope = 'personal' "
        "AND published_from IS NULL",
        (user_id, path),
    )


def _forget_drop(path: str) -> None:
    """A document of its own exists, so a later deletion must keep the file out."""
    with _state_lock:
        _dropped.discard(path)


def _read(path: str, *, user_id: str, source: str) -> tuple[Outcome, bool]:
    from services.projection import reproject_shared_on_reingest

    try:
        st = _stat(path)
    except (FileNotFoundError, NotADirectoryError):
        _done(path)
        return "done", False
    if _resting(path, st):
        return "done", False
    # Decided under the lock: a document may have been deleted while this read waited.
    own_rows, others, tombstones = _load(user_id, "=", path)
    before = own_rows.get(path)
    with _state_lock:
        was_dropped = path in _dropped
    if not _wants_reading(st, before, others.get(path, []), tombstones.get(path, []), was_dropped):
        _done(path)
        return "done", False
    if before:
        _forget_drop(path)
        if _state(before) not in (None, st):
            # Until the new state is stored, a deletion must write a tombstone without a
            # state: the time rule then keeps this file out, the old state would not.
            config.get_metadata_store().execute(
                "UPDATE file_index SET source_mtime_ns = NULL, source_size = NULL "
                # SCOPE-EXEMPT: the inbox owner's own source row, named by id.
                "WHERE id = %s",
                (before["id"],),
            )

    result = ingest._ingest_file_safe(
        path,
        user_id=user_id,
        containment_root=config.get_inbox_path(),
        source=source,
        known_id=before["id"] if before else None,
    )
    own = _own_row(user_id, path)
    if own:
        _forget_drop(path)
    if before and own is None:
        unread_files.forget(user_id, path)
        _settle(path, st)  # deleted meanwhile; the read has cleaned up
        return "done", True
    if result is None:
        if st[1] > config.get_inbox_max_file_bytes():
            _settle(path, st)
            return "done", False
        return ("later" if ingest.services_answer() else "away"), True

    was_read = not result.skipped or result.no_text
    if own is None:
        _settle(path, st)  # no text in it, or all of it blocked
        return "done", was_read
    # Also after a skip: the household's copy may have been left without text.
    if not reproject_shared_on_reingest(
        user_id, path, removed_entity_ids=result.removed_document_entity_ids
    ):
        return "later", was_read
    if not own["file_hash"]:
        return "later", was_read  # its names could not be read yet
    if ingest.remember_read_state(int(own["id"]), own["file_hash"], path, st):
        _done(path)
    else:
        _settle(path, st)  # blocked or partly unreadable, or changed meanwhile
    return "done", was_read


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------


def _is_service_error(exc: BaseException | None) -> bool:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if ingest._is_transient_ingest_error(exc) or isinstance(
            exc,
            (
                httpx.HTTPError,
                psycopg2.OperationalError,
                psycopg2.InterfaceError,
                PoolExhaustedError,
                ApiException,
            ),
        ):
            return True
        if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EIO, errno.ESTALE):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def failed_too_often(path: str, st: Stat, exc: BaseException) -> bool:
    """Whether a file that raised goes to quarantine. ``st`` is its state before the read."""
    if not ingest.services_answer():
        return False
    try:
        if _stat(path) != st:
            return False  # still being written
    except OSError:
        return False
    now = time.monotonic()
    with _state_lock:
        failed = _failed.get(path)
        if failed is None or failed.st != st:
            failed = _failed[path] = _Failed(st)
        failed.tries += 1
        failed.not_before = now + min(_MAX_PAUSE_S, LOOK_INTERVAL_S * 2 ** min(failed.tries - 1, 5))
        if _is_service_error(exc):
            return False
        failed.counted += 1
        if failed.counted == 1:
            failed.first = now
        return failed.counted >= MAX_FAILED_READS and now - failed.first >= QUARANTINE_AFTER_S


# ---------------------------------------------------------------------------
# One look
# ---------------------------------------------------------------------------


def look() -> None:
    """Read every inbox file that was not read in its present state."""
    global _away_logged
    owner = config.get_inbox_owner_user_id()
    inbox = config.get_inbox_path()
    if not owner or not inbox.is_dir():
        return
    if not (ollama_model_install.jobs_may_run() and ingest.services_answer()):
        if not _away_logged:
            _log.info("inbox: a service or the AI model is not ready; looking again later")
            _away_logged = True
        return
    _away_logged = False

    files = family_sync.list_files((str(inbox),), own_root=True).files
    with _state_lock:
        for state in (_settled, _failed):
            for path in [p for p in state if p not in files and not os.path.lexists(p)]:
                del state[path]
        _dropped.difference_update(
            [p for p in _dropped if p not in files and not os.path.lexists(p)]
        )
    own, others, tombstones = _load(owner, "LIKE", data_folders.like_prefix(inbox))

    throttle = ingest._PerformanceGuard()
    started = time.monotonic()
    last_was_read = False
    for path in sorted(files, key=lambda p: PurePosixPath(p).parts):
        st = files[path]
        with _state_lock:
            was_dropped = path in _dropped
        if _resting(path, st) or not _wants_reading(
            st, own.get(path), others.get(path, []), tombstones.get(path, []), was_dropped
        ):
            continue
        if last_was_read:
            throttle.wait_if_needed()
        # Decided again in there: the document may have been deleted since the rows were loaded.
        outcome, was_read = _read_locked(path, user_id=owner, source="poll")
        last_was_read = was_read
        if outcome == "away" or time.monotonic() - started > LOOK_SLICE_S:
            return
