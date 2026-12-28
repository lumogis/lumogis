# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Finding producers for the Data check (LUM-970 Pass 2).

Each producer compares two of the three stores (disk, Postgres, Qdrant) and yields
:class:`FindingDraft` objects. They only read. Rules that keep ordinary data from
turning into false findings (all from the plan's writer and deleter sweep):

* **Writers.** An upload is written to ``uploads/<user>/<uuid>_name`` *before* its
  ``ingest_upload`` job is enqueued and before its ``file_index`` row exists
  (``routes/api_v1/ingest.py``), so in-flight job paths count as tracked, and a file
  younger than ``UNTRACKED_GRACE_SECONDS`` is never reported. Capture attachments are
  written before their row (``services/captures.py``): the same grace covers them.
  Chat attachments (``services/chat_attachments.py::create``) are written under
  ``uploads/<user>/`` before their ``chat_attachments`` row, and many never get a
  ``file_index`` row (unsent drafts, files with no extractor, photos with no text).
  Their ``stored_path`` counts as tracked (LUM-1051), and the same grace covers the gap.
  Ingest upserts Qdrant points before it inserts the ``file_index`` row, and a
  session summary is upserted before its ``sessions`` row, so the orphan producer
  scrolls Qdrant first, loads the Postgres id sets afterwards and confirms what is
  left in one batched query at the end.
* **Deleters.** ``purge_document`` removes the rows and points, then the
  uploaded file (since LUM-188), except with ``keep_file=True``, which the Data check's
  own removals pass. ``purged_documents.file_path`` keeps a tombstone; files kept that
  way or left by older deletes are counted (``deleted_document_files``), not listed.
  ``delete_capture_attachment`` removes the file and the row together. Chat
  attachments are removed by ``delete_unsent``, ``sweep_chat_attachments`` and the chat delete in
  ``services/memory_purge.py`` (rows through ``unfiled_paths_for_conversation``, files
  through ``unlink_member_files`` after the commit). Each deletes the row before it
  unlinks the file; the sweep and the chat delete keep a file another row still names
  (a draft has no copies, so ``delete_unsent`` need not).
  ``on_document_purged`` sets ``stored_path`` to NULL; ``purge_document`` then
  removes the file. ``user_erasure`` removes a deleted member's folder, except the
  originals of documents they shared. Nothing else removes a file from the uploads or
  captures roots (``backups/``, ``/var/lib/lumogis`` and the inbox quarantine are
  outside them). A new writer under these roots must add its path column to both
  ``iter_file_untracked`` and ``_tracked``.

Known, recorded here (LUM-970 review): an upload with no extractable text (for
example an image-only PDF without OCR) is skipped by ingest, so its job ends ``done``
with no ``file_index`` row and the file shows as ``file_untracked`` after the grace
period, without a reason. Acting on it only moves the file aside. (A chat photo filed
with no readable text stays tracked by its ``chat_attachments`` row while its chat
exists. Once the chat is deleted, the row goes and the file is reported like the PDF
above.) A library root that
is empty or unmounted is skipped by ``iter_file_missing`` (the page warns instead), and
its open library findings stay open (``keep_missing_like`` in ``store.resolve_unseen``).
A family folder that is away (``family_sync.family_folder_away``) is skipped the same
way.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import Callable
from typing import Iterator

from services.external_document_index import is_external_path
from services.integrity import store

import config
from services import data_folders
from services import documents
from services import family_folder
from services import family_sync
from services import media_storage
from services import projection

_log = logging.getLogger(__name__)

UNTRACKED_GRACE_SECONDS = 900
INFORMATIONAL_AREAS = frozenset({"inbox", "library"})
_SKIP_DIRS = frozenset({"restore-displaced", "integrity-removed"})
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_BLOCK = 1024 * 1024
_ANY_CHUNK = 500
_NIL_UUID = "00000000-0000-0000-0000-000000000000"
_NO_VECTOR_AREAS = frozenset({"uploads", "inbox", "workspace_other", "library"})


@dataclass(frozen=True)
class FindingDraft:
    kind: str
    area: str
    ref: str  # natural key: a path, capture_attachment:<id>, file_index:<id>, qdrant:<c>:<id>
    path: str | None = None
    file_index_id: int | None = None
    capture_attachment_id: str | None = None
    capture_id: str | None = None
    qdrant_collection: str | None = None
    qdrant_point_id: str | None = None
    user_id: str | None = None
    detail: dict = field(default_factory=dict)


@dataclass
class RunStats:
    skipped_legacy: int = 0
    checksum_checked: int = 0
    deleted_document_files: int = 0
    vectors_skipped: int = 0
    duration_ms: int = 0
    # LIKE prefixes of library roots skipped as not mounted; their open file_missing
    # findings must not be resolved by this run. Internal, not part of the counts.
    skipped_library_likes: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if k != "skipped_library_likes"}


def _ms():
    return config.get_metadata_store()


def _chunks(items: list, size: int = _ANY_CHUNK) -> Iterator[list]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def captures_root() -> Path:
    return Path(media_storage.capture_media_root()).resolve(strict=False)


def library_roots() -> list[Path]:
    return data_folders.library_roots()


def area_roots() -> list[tuple[str, Path]]:
    """Every tree a ``file_index`` row can sit under, library roots last."""
    roots = list(data_folders.file_roots())
    for lib in library_roots():
        roots.append(("library", lib))
    return roots


def _inflight_jobs() -> dict[str, tuple[str, int]]:
    """``{path: (status, job_id)}`` for ingest jobs that are pending, running or dead."""
    rows = _ms().fetch_all(
        "SELECT id, kind, payload, status FROM user_batch_jobs "
        "WHERE kind IN ('ingest_upload', 'ingest_watch_file') "
        "AND status IN ('pending', 'running', 'dead')"
    )
    out: dict[str, tuple[str, int]] = {}
    for row in rows:
        payload = row.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                payload = {}
        path = documents.job_path(payload if isinstance(payload, dict) else {}, row["kind"])
        if path:
            key = str(path)
            # A pending/running job wins over a dead one for the same path, so a retry
            # of a failed ingest still counts as in flight.
            if key in out and out[key][0] in ("pending", "running"):
                continue
            out[key] = (str(row["status"]), int(row["id"]))
    return out


def _live_job_paths(jobs: dict[str, tuple[str, int]]) -> set[str]:
    return {p for p, (st, _) in jobs.items() if st in ("pending", "running")}


# ---------------------------------------------------------------------------
# file_untracked
# ---------------------------------------------------------------------------


def _walk(root: Path) -> Iterator[tuple[str, os.stat_result]]:
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            it = os.scandir(directory)
        except (FileNotFoundError, NotADirectoryError):
            continue  # nothing there yet (for example no captures so far)
        except OSError:
            if directory == root:
                # An unreadable root (EACCES, EIO, a stale network mount) is not an
                # empty one: fail the producer so its open findings stay open.
                raise
            continue
        with it as entries:
            for entry in entries:
                name = entry.name
                if name.startswith("."):  # marker, its temp file, ingest's dotfile convention
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if name not in _SKIP_DIRS:
                            stack.append(Path(entry.path))
                        continue
                    if name.endswith(".tmp"):
                        continue
                    if not (entry.is_file(follow_symlinks=False) or entry.is_symlink()):
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                yield entry.path, st


def iter_file_untracked(stats: RunStats, *, now: float | None = None) -> Iterator[FindingDraft]:
    """Files under the uploads and captures roots that no row, job or memo points at."""
    ms = _ms()
    now = time.time() if now is None else now
    roots = [("uploads", config.resolve_uploads_path()), ("captures", captures_root())]

    tracked: set[str] = set()
    for _area, root in roots:
        for row in ms.fetch_all(
            "SELECT file_path FROM file_index WHERE file_path LIKE %s ESCAPE '\\'",
            (data_folders.like_prefix(root),),
        ):
            tracked.add(str(row["file_path"]))
    for row in ms.fetch_all("SELECT storage_key FROM capture_attachments"):
        try:
            tracked.add(str(media_storage.resolve_storage_key_file(str(row["storage_key"]))))
        except (ValueError, OSError):
            continue
    for row in ms.fetch_all("SELECT file_path FROM audio_memos"):
        tracked.add(str(row["file_path"]))
    # LUM-1051: chat attachment files (ADR 291) live under uploads/<user>/ and many never
    # get a file_index row (unsent drafts, no extractor, photos with no text).
    for row in ms.fetch_all(
        "SELECT stored_path FROM chat_attachments WHERE stored_path IS NOT NULL"
    ):
        tracked.add(str(row["stored_path"]))
    jobs = _inflight_jobs()
    tracked |= _live_job_paths(jobs)
    tombstones = {
        str(r["file_path"]) for r in ms.fetch_all("SELECT DISTINCT file_path FROM purged_documents")
    }

    seen: set[str] = set()
    for area, root in roots:
        for path, st in _walk(root):
            if path in seen or path in tracked:
                continue
            seen.add(path)
            if st.st_mtime > now - UNTRACKED_GRACE_SECONDS:
                continue  # an upload still streaming, or just written before its row
            if path in tombstones:
                stats.deleted_document_files += 1
                continue
            detail: dict = {"size": st.st_size, "mtime": _iso(st.st_mtime)}
            if path in jobs:  # only a dead job gets here: the file's ingest failed
                detail["reason"] = "ingest_failed"
                detail["job_id"] = jobs[path][1]
            yield FindingDraft(kind="file_untracked", area=area, ref=path, path=path, detail=detail)


# ---------------------------------------------------------------------------
# file_missing
# ---------------------------------------------------------------------------


def _row_dict(r: data_folders.MissingRow) -> dict:
    return {
        "table": r.table,
        "id": r.id,
        "user_id": r.user_id,
        "scope": r.scope,
        "capture_id": r.capture_id,
    }


def _draft_from_missing(m: data_folders.MissingFile) -> FindingDraft:
    rows = [_row_dict(r) for r in m.rows]
    if m.rows[0].table == "capture_attachments":
        first = m.rows[0]
        return FindingDraft(
            kind="file_missing",
            area=m.area,
            ref=f"capture_attachment:{first.id}",
            path=m.path,
            capture_attachment_id=first.id,
            capture_id=first.capture_id,
            user_id=first.user_id,
            detail={"rows": rows},
        )
    personal = next((r for r in m.rows if r.scope == "personal"), m.rows[0])
    return FindingDraft(
        kind="file_missing",
        area=m.area,
        ref=m.path,
        path=m.path,
        file_index_id=int(personal.id),
        user_id=personal.user_id,
        detail={"rows": rows},
    )


def iter_file_missing(stats: RunStats) -> Iterator[FindingDraft]:
    """Indexed files that are not on disk: the ADR 248 queries, listed instead of counted."""
    yielded: set[str] = set()
    for m in data_folders.iter_missing_files():
        yielded.add(m.path)
        yield _draft_from_missing(m)

    ms = _ms()
    covered = data_folders.file_roots()
    layout = family_folder.load_layout()
    away = layout.settings.path if family_sync.family_folder_away(layout) else None
    if away:
        stats.skipped_library_likes.append(data_folders.like_prefix(Path(away)))
    for lib in library_roots():
        if not data_folders.library_root_populated(lib):
            stats.skipped_library_likes.append(data_folders.like_prefix(lib))
            continue  # not mounted: the page already warns (library_folder_missing)
        by_path: dict[str, list[data_folders.MissingRow]] = {}
        for row in ms.fetch_all(
            "SELECT id, user_id, scope, file_path FROM file_index "
            "WHERE file_path LIKE %s ESCAPE '\\'",
            (data_folders.like_prefix(lib),),
        ):
            fp = str(row["file_path"])
            if fp in yielded or data_folders.area_of(fp, covered) is not None:
                continue
            if away and family_folder.is_within(fp, away):
                continue
            by_path.setdefault(fp, []).append(
                data_folders.MissingRow(
                    table="file_index",
                    id=str(row["id"]),
                    user_id=str(row["user_id"]),
                    scope=None if row.get("scope") is None else str(row["scope"]),
                    capture_id=None,
                )
            )
        for fp, rows in by_path.items():
            if not Path(fp).is_file():
                yielded.add(fp)
                yield _draft_from_missing(data_folders.MissingFile("library", fp, tuple(rows)))


# ---------------------------------------------------------------------------
# document_no_vectors + vectors_orphaned
# ---------------------------------------------------------------------------


def vectors_available() -> bool:
    return getattr(config.get_vector_store(), "iter_points", None) is not None


def iter_vector_findings(stats: RunStats) -> Iterator[FindingDraft]:
    """``document_no_vectors`` and ``vectors_orphaned``: one payload-only pass per collection."""
    vs = config.get_vector_store()
    iter_points = getattr(vs, "iter_points", None)
    if iter_points is None:
        stats.vectors_skipped = 1
        _log.warning("integrity: the vector store has no iter_points; vector checks skipped")
        return
    yield from _document_findings(iter_points)
    yield from _conversation_findings(iter_points, stats)


def _document_findings(iter_points: Callable) -> Iterator[FindingDraft]:
    ms = _ms()
    roots = area_roots()
    jobs = _live_job_paths(_inflight_jobs())

    # Rows are read BEFORE the scroll for ``document_no_vectors``: ingest upserts the
    # points before it inserts the row, so a row that existed before the scroll
    # already had its points.
    rows_before = ms.fetch_all(
        "SELECT id, user_id, file_path, chunk_count FROM file_index "
        "WHERE scope = 'personal' AND chunk_count > 0"
    )

    points: dict[tuple[str, str], list[str]] = {}  # every point, by owner and path
    private: dict[tuple[str, str], list[str]] = {}  # all but the shared copies
    shared: dict[tuple[str, str, int], list[str]] = {}  # shared copies, by source too
    fields = ["user_id", "file_path", "scope", "published_from"]
    for pt in iter_points("documents", payload_fields=fields):
        payload = pt.get("payload") or {}
        fp = payload.get("file_path")
        if not isinstance(fp, str):
            continue
        key = (str(payload.get("user_id")), fp)
        points.setdefault(key, []).append(str(pt["id"]))
        source = _shared_source(payload)
        if source is None:
            private.setdefault(key, []).append(str(pt["id"]))
        else:
            shared.setdefault((*key, source), []).append(str(pt["id"]))

    for row in rows_before:
        fp = str(row["file_path"])
        area = data_folders.area_of(fp, roots)
        if area not in _NO_VECTOR_AREAS or fp in jobs:
            continue
        if (str(row["user_id"]), fp) in points:
            continue
        yield FindingDraft(
            kind="document_no_vectors",
            area=area,
            ref=f"file_index:{row['id']}",
            path=fp,
            file_index_id=int(row["id"]),
            user_id=str(row["user_id"]),
            detail={"chunk_count": int(row.get("chunk_count") or 0)},
        )

    # Orphans: the Postgres set is read AFTER the scroll, then the leftovers are
    # confirmed in one batch, so a point written during the run matches.
    known = {
        (str(r["user_id"]), str(r["file_path"]))
        for r in ms.fetch_all("SELECT user_id, file_path FROM file_index")
    }
    # External documents (paperless://, email-attachment://) ingested before LUM-724
    # have no file_index row until an operator backfill runs: never an orphan.
    candidates = {
        k: v
        for k, v in private.items()
        if k not in known and k[1] not in jobs and not is_external_path(k[1])
    }
    if candidates:
        paths = sorted({k[1] for k in candidates})
        for chunk in _chunks(paths):
            for r in ms.fetch_all(
                "SELECT user_id, file_path FROM file_index WHERE file_path = ANY(%s)", (chunk,)
            ):
                candidates.pop((str(r["user_id"]), str(r["file_path"])), None)
    for (uid, fp), ids in candidates.items():
        for pid in ids:
            yield FindingDraft(
                kind="vectors_orphaned",
                area="documents",
                ref=f"qdrant:documents:{pid}",
                path=fp,
                qdrant_collection="documents",
                qdrant_point_id=pid,
                user_id=uid,
                detail={"source": "file_index", "source_id": fp},
            )
    yield from _leftover_shared_text(shared, jobs)


def _shared_source(payload: dict) -> int | None:
    """The source id of a shared copy's chunk; ``None`` for any other point."""
    source = payload.get("published_from")
    if payload.get("scope") != "shared" or not isinstance(source, int):
        return None
    return source


def _leftover_shared_text(
    shared: dict[tuple[str, str, int], list[str]], jobs: set[str]
) -> Iterator[FindingDraft]:
    """Shared chunks that no shared row accounts for, one finding per document.

    A copy is live when a shared row matches its owner and path, or its source id.
    Either alone is not enough: a deleted member's row changes its source before its
    points do, and a row's path can differ from its points'. Text that is still shared
    must never be offered for removal.
    """
    # Read after the scroll, as the orphans are.
    rows = _ms().fetch_all(
        "SELECT user_id, file_path, published_from FROM file_index WHERE scope = 'shared'"
    )
    live_paths = {(str(r["user_id"]), str(r["file_path"])) for r in rows}
    live_sources = {r["published_from"] for r in rows}
    for (uid, fp, source), ids in shared.items():
        if (uid, fp) in live_paths or source in live_sources:
            continue
        if fp in jobs or is_external_path(fp):
            continue
        first = min(ids)
        yield FindingDraft(
            kind="vectors_orphaned",
            area="documents",
            ref=f"qdrant:documents:{first}",
            path=fp,
            qdrant_collection="documents",
            qdrant_point_id=first,
            user_id=uid,
            detail={
                "source": "file_index",
                "source_id": fp,
                "shared_copy": True,
                "published_from": source,
                "points": len(ids),
            },
        )


def shared_copy_exists(user_id: str, file_path: str, published_from: int) -> bool:
    """The same rule as the check, for one document."""
    return bool(
        _ms().fetch_one(
            "SELECT 1 FROM file_index WHERE scope = 'shared' "
            "AND ((user_id = %s AND file_path = %s) OR published_from = %s) LIMIT 1",
            (user_id, file_path, published_from),
        )
    )


def shared_chunks_filter(user_id: str, file_path: str, published_from: int) -> dict:
    """All the shared chunks of one document: what one ``shared_copy`` finding stands for."""
    flt = projection.shared_points_filter(published_from)
    flt["must"] += [
        {"key": "user_id", "match": {"value": user_id}},
        {"key": "file_path", "match": {"value": file_path}},
    ]
    return flt


_CONVERSATION_SOURCES = {
    "notes": "SELECT note_id::text AS id FROM notes",
    "audio_memos": "SELECT audio_id::text AS id FROM audio_memos",
    "sessions": "SELECT session_id::text AS id FROM sessions",
    "capture_links": "SELECT id::text AS id FROM capture_links",  # LUM-1102 page points
}
_CONVERSATION_CONFIRM = {
    "notes": "SELECT note_id::text AS id FROM notes WHERE note_id::text = ANY(%s)",
    "audio_memos": "SELECT audio_id::text AS id FROM audio_memos WHERE audio_id::text = ANY(%s)",
    "sessions": "SELECT session_id::text AS id FROM sessions WHERE session_id::text = ANY(%s)",
    "capture_links": "SELECT id::text AS id FROM capture_links WHERE id::text = ANY(%s)",
}


def _conversation_source(payload: dict) -> tuple[str, str] | None:
    """``(table, id)`` the point's payload points back to; ``None`` for a legacy point."""
    # A page point (LUM-1102) also carries ``session_id`` (= its link row id, the contract
    # key), so ``link_id`` is checked first or it would read as an orphaned *session*.
    if payload.get("link_id"):
        return "capture_links", str(payload["link_id"])
    if payload.get("note_id"):
        return "notes", str(payload["note_id"])
    if payload.get("audio_id"):
        return "audio_memos", str(payload["audio_id"])
    if payload.get("session_id"):
        return "sessions", str(payload["session_id"])
    return None


def conversation_source_exists(payload: dict) -> bool:
    """Whether a ``conversations`` point's source row is there; ``False`` for a legacy point."""
    src = _conversation_source(payload)
    if src is None:
        return False
    table, src_id = src
    return bool(_ms().fetch_all(_CONVERSATION_CONFIRM[table], ([src_id],)))


def _conversation_findings(iter_points: Callable, stats: RunStats) -> Iterator[FindingDraft]:
    ms = _ms()
    seen: list[tuple[str, str | None, str, str]] = []  # point id, user id, table, source id
    for pt in iter_points(
        "conversations",
        payload_fields=["session_id", "note_id", "audio_id", "link_id", "user_id", "scope"],
    ):
        payload = pt.get("payload") or {}
        src = _conversation_source(payload)
        if src is None:
            stats.skipped_legacy += 1
            continue
        uid = payload.get("user_id")
        seen.append((str(pt["id"]), None if uid is None else str(uid), src[0], src[1]))

    known: dict[str, set[str]] = {
        table: {str(r["id"]) for r in ms.fetch_all(query)}
        for table, query in _CONVERSATION_SOURCES.items()
    }
    candidates = [s for s in seen if s[3] not in known[s[2]]]
    for table in _CONVERSATION_CONFIRM:
        ids = sorted({s[3] for s in candidates if s[2] == table})
        gone: set[str] = set()
        for chunk in _chunks(ids):
            for r in ms.fetch_all(_CONVERSATION_CONFIRM[table], (chunk,)):
                gone.add(str(r["id"]))
        candidates = [s for s in candidates if not (s[2] == table and s[3] in gone)]
    for pid, uid, table, src_id in candidates:
        yield FindingDraft(
            kind="vectors_orphaned",
            area="conversations",
            ref=f"qdrant:conversations:{pid}",
            qdrant_collection="conversations",
            qdrant_point_id=pid,
            user_id=uid,
            detail={"source": table, "source_id": src_id},
        )


# ---------------------------------------------------------------------------
# checksum_mismatch
# ---------------------------------------------------------------------------


def _sha256(path: Path, out_of_time: Callable[[], bool]) -> tuple[str, int] | None:
    """``(hex, size)``; ``None`` when the file is gone or the budget ran out mid-file."""
    h = hashlib.sha256()
    size = 0
    try:
        with open(path, "rb") as fh:
            while True:
                if out_of_time():
                    return None
                block = fh.read(_BLOCK)
                if not block:
                    break
                size += len(block)
                h.update(block)
    except OSError:
        raise FileNotFoundError(str(path)) from None
    return h.hexdigest(), size


@dataclass
class ChecksumResult:
    drafts: list[FindingDraft]
    cursor: store.ChecksumCursor
    completed: bool  # the pass reached its end
    checked_ok_refs: list[str]


def checksum_pass(
    budget_seconds: float,
    cursor: store.ChecksumCursor,
    stats: RunStats,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> ChecksumResult:
    """Hash stored files under ``uploads`` and captures until the budget runs out.

    Walks ``file_index`` (by id) then ``capture_attachments`` (by created_at, id),
    resuming in the stored phase after the stored key. The budget is checked between
    1 MiB blocks; a file cut off by it is abandoned and the cursor stays before it.
    The first file of a run is always hashed to the end, so one file larger than a
    whole night's budget still finishes (that run may overrun by one file).
    """
    ms = _ms()
    deadline = clock() + budget_seconds
    cur = replace(cursor)
    if not cur.pass_started_at:
        cur.pass_started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    drafts: list[FindingDraft] = []
    ok_refs: list[str] = []
    state = {"first": True}
    uploads = config.resolve_uploads_path()

    def out_of_time() -> bool:
        return (not state["first"]) and clock() >= deadline

    def check(path_str: str, stored: str) -> tuple[bool, str | None, int]:
        """``(budget_ok, actual or None if the file is gone, size)``."""
        try:
            res = _sha256(Path(path_str), out_of_time)
        except FileNotFoundError:
            state["first"] = False
            return True, None, 0
        if res is None:
            return False, None, 0
        state["first"] = False
        return True, res[0], res[1]

    while True:
        if cur.phase == "file_index":
            rows = ms.fetch_all(
                "SELECT id, user_id, file_path, file_hash FROM file_index "
                "WHERE id > %s AND scope = 'personal' AND file_hash ~ '^[0-9a-f]{64}$' "
                "AND file_path LIKE %s ESCAPE '\\' ORDER BY id LIMIT 100",
                (cur.file_index_id, data_folders.like_prefix(uploads)),
            )
            if not rows:
                cur.phase = "captures"
                continue
            for row in rows:
                if out_of_time():
                    return ChecksumResult(drafts, cur, False, ok_refs)
                fp = str(row["file_path"])
                within, actual, size = check(fp, str(row["file_hash"]))
                if not within:
                    return ChecksumResult(drafts, cur, False, ok_refs)
                cur.file_index_id = int(row["id"])
                if actual is None:
                    continue
                stats.checksum_checked += 1
                if actual != row["file_hash"]:
                    drafts.append(
                        FindingDraft(
                            kind="checksum_mismatch",
                            area="uploads",
                            ref=fp,
                            path=fp,
                            file_index_id=int(row["id"]),
                            user_id=str(row["user_id"]),
                            detail={"stored": row["file_hash"], "actual": actual, "size": size},
                        )
                    )
                else:
                    ok_refs.append(fp)
        else:
            rows = ms.fetch_all(
                "SELECT id::text AS id, capture_id::text AS capture_id, user_id, storage_key, "
                "sha256, created_at FROM capture_attachments "
                "WHERE processing_status = 'stored' AND sha256 ~ '^[0-9a-f]{64}$' "
                "AND (created_at, id) > (%s::timestamptz, %s::uuid) "
                "ORDER BY created_at, id LIMIT 100",
                (cur.capture_created_at or "-infinity", cur.capture_id or _NIL_UUID),
            )
            if not rows:
                now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
                done = store.ChecksumCursor(
                    phase="file_index", pass_started_at=now_iso, last_full_pass_at=now_iso
                )
                return ChecksumResult(drafts, done, True, ok_refs)
            for row in rows:
                if out_of_time():
                    return ChecksumResult(drafts, cur, False, ok_refs)
                try:
                    path = media_storage.resolve_storage_key_file(str(row["storage_key"]))
                except (ValueError, OSError):
                    path = None
                if path is None:
                    actual, size, within = None, 0, True
                else:
                    within, actual, size = check(str(path), str(row["sha256"]))
                if not within:
                    return ChecksumResult(drafts, cur, False, ok_refs)
                created = row["created_at"]
                cur.capture_created_at = (
                    created.isoformat() if hasattr(created, "isoformat") else str(created)
                )
                cur.capture_id = str(row["id"])
                if actual is None:
                    continue
                stats.checksum_checked += 1
                ref = f"capture_attachment:{row['id']}"
                if actual != row["sha256"]:
                    drafts.append(
                        FindingDraft(
                            kind="checksum_mismatch",
                            area="captures",
                            ref=ref,
                            path=str(path),
                            capture_attachment_id=str(row["id"]),
                            capture_id=str(row["capture_id"]),
                            user_id=str(row["user_id"]),
                            detail={"stored": row["sha256"], "actual": actual, "size": size},
                        )
                    )
                else:
                    ok_refs.append(ref)


# ---------------------------------------------------------------------------
# re-check
# ---------------------------------------------------------------------------


def _tracked(paths: list[str]) -> set[str]:
    """The subset of ``paths`` that a row, memo, chat attachment or live job now points at."""
    ms = _ms()
    out: set[str] = set()
    out |= _live_job_paths(_inflight_jobs()) & set(paths)
    for chunk in _chunks(paths):
        for r in ms.fetch_all(
            "SELECT file_path FROM file_index WHERE file_path = ANY(%s)", (chunk,)
        ):
            out.add(str(r["file_path"]))
        for r in ms.fetch_all(
            "SELECT file_path FROM audio_memos WHERE file_path = ANY(%s)", (chunk,)
        ):
            out.add(str(r["file_path"]))
        for r in ms.fetch_all(
            "SELECT stored_path FROM chat_attachments WHERE stored_path = ANY(%s)", (chunk,)
        ):
            out.add(str(r["stored_path"]))
    root = captures_root()
    keys: dict[str, str] = {}
    for p in paths:
        try:
            keys[str(Path(p).relative_to(root))] = p
        except ValueError:
            continue
    for chunk in _chunks(list(keys)):
        for r in ms.fetch_all(
            "SELECT storage_key FROM capture_attachments WHERE storage_key = ANY(%s)", (chunk,)
        ):
            sk = str(r["storage_key"]).lstrip("/")
            if sk in keys:
                out.add(keys[sk])
    return out


def _orphan_holds(collection: str, payload: dict, live_paths: set[str] | None = None) -> bool:
    """Whether a point's source row is still missing (re-checked fresh).

    ``live_paths``: in-flight ingest job paths. Ingest upserts points before it writes
    the ``file_index`` row, so a point on such a path is not an orphan (as in the producer).
    """
    ms = _ms()
    if collection == "documents":
        fp = payload.get("file_path")
        if not isinstance(fp, str) or is_external_path(fp):
            return False
        if fp in (live_paths if live_paths is not None else _live_job_paths(_inflight_jobs())):
            return False
        source = _shared_source(payload)
        if source is not None:
            return not shared_copy_exists(str(payload.get("user_id")), fp, source)
        rows = ms.fetch_all("SELECT user_id FROM file_index WHERE file_path = ANY(%s)", ([fp],))
        return not any(str(r["user_id"]) == str(payload.get("user_id")) for r in rows)
    src = _conversation_source(payload)
    if src is None:
        return False
    table, src_id = src
    return not ms.fetch_all(_CONVERSATION_CONFIRM[table], ([src_id],))


_SOURCE_PAYLOAD_KEY = {
    "notes": "note_id",
    "audio_memos": "audio_id",
    "sessions": "session_id",
    "capture_links": "link_id",
}


def _finding_payload(f: dict) -> dict:
    """A point payload rebuilt from a ``vectors_orphaned`` finding's own fields."""
    detail = f.get("detail") or {}
    payload: dict = {"user_id": f.get("user_id"), "file_path": f.get("path")}
    key = _SOURCE_PAYLOAD_KEY.get(str(detail.get("source")))
    if key and detail.get("source_id"):
        payload[key] = detail["source_id"]
    if detail.get("shared_copy"):
        payload["scope"] = "shared"
        payload["published_from"] = detail.get("published_from")
    return payload


def recheck_many(findings: list[dict]) -> dict[int, bool]:
    """``{finding id: still holds}``. One batched query per kind where it can be batched.

    Known cost (LUM-970 verify): ``file_untracked`` and the orphan point lookup are
    batched, but the ``file_missing``, ``document_no_vectors`` (one Qdrant count each),
    orphan source-row and ``checksum_mismatch`` re-checks run per finding. A re-check is
    capped at 200 findings and runs on the Data check worker thread, not the request
    path, so that is at most ~200 round trips per kind. Batch these by table if a
    re-check of a full page is ever reported slow.
    """
    result: dict[int, bool] = {}
    ms = _ms()
    by_kind: dict[str, list[dict]] = {}
    for f in findings:
        by_kind.setdefault(f["kind"], []).append(f)

    # file_untracked: still on disk and still nothing points at it
    items = by_kind.get("file_untracked", [])
    if items:
        paths = [f["path"] for f in items if f.get("path")]
        tracked = _tracked(paths)
        for f in items:
            p = f.get("path")
            result[f["id"]] = bool(p) and os.path.lexists(p) and p not in tracked

    # file_missing: a row still points at a path that is still not a file
    items = by_kind.get("file_missing", [])
    if items:
        for f in items:
            rows = (f.get("detail") or {}).get("rows") or []
            holds = False
            if rows and rows[0].get("table") == "capture_attachments":
                ids = [str(r["id"]) for r in rows]
                live = ms.fetch_all(
                    "SELECT id::text AS id, storage_key FROM capture_attachments "
                    "WHERE id::text = ANY(%s)",
                    (ids,),
                )
                for r in live:
                    try:
                        present = media_storage.resolve_storage_key_file(
                            str(r["storage_key"])
                        ).is_file()
                    except (ValueError, OSError):
                        present = False
                    holds = holds or not present
            elif f.get("path"):
                live = ms.fetch_all(
                    "SELECT id FROM file_index WHERE file_path = ANY(%s)", ([f["path"]],)
                )
                holds = bool(live) and not Path(f["path"]).is_file()
            result[f["id"]] = holds

    # document_no_vectors: the personal row is still there and still has no point
    items = by_kind.get("document_no_vectors", [])
    if items:
        vs = config.get_vector_store()
        ids = [int(f["file_index_id"]) for f in items if f.get("file_index_id") is not None]
        rows = {
            int(r["id"]): r
            for r in ms.fetch_all(
                "SELECT id, user_id, file_path, chunk_count FROM file_index "
                "WHERE id = ANY(%s) AND scope = 'personal'",
                (ids,),
            )
        }
        jobs = _live_job_paths(_inflight_jobs())
        for f in items:
            row = rows.get(int(f["file_index_id"])) if f.get("file_index_id") is not None else None
            if row is None or not (row.get("chunk_count") or 0) or str(row["file_path"]) in jobs:
                result[f["id"]] = False
                continue
            n = vs.count_where(
                "documents",
                {
                    "must": [
                        {"key": "user_id", "match": {"value": str(row["user_id"])}},
                        {"key": "file_path", "match": {"value": str(row["file_path"])}},
                    ]
                },
            )
            result[f["id"]] = n == 0

    # vectors_orphaned: the point still exists and its source is still missing.
    # A shared_copy finding stands for all chunks of a document, so those are counted.
    items = []
    orphans = by_kind.get("vectors_orphaned", [])
    if orphans:
        live_paths = _live_job_paths(_inflight_jobs())
    for f in orphans:
        detail = f.get("detail") or {}
        if not detail.get("shared_copy"):
            items.append(f)
            continue
        collection = str(f["qdrant_collection"])
        result[f["id"]] = _orphan_holds(collection, _finding_payload(f), live_paths) and (
            config.get_vector_store().count_where(
                collection,
                shared_chunks_filter(
                    str(f["user_id"]), str(f["path"]), int(detail["published_from"])
                ),
            )
            > 0
        )
    if items:
        vs = config.get_vector_store()
        retrieve = getattr(vs, "retrieve_payloads", None)
        by_collection: dict[str, list[dict]] = {}
        for f in items:
            by_collection.setdefault(str(f["qdrant_collection"]), []).append(f)
        for collection, group in by_collection.items():
            if retrieve is None:
                # Cannot read the point: still confirm that its source row is missing,
                # from what the finding recorded, so a remove never deletes a live point.
                for f in group:
                    result[f["id"]] = _orphan_holds(collection, _finding_payload(f), live_paths)
                continue
            present = retrieve(
                collection,
                [str(f["qdrant_point_id"]) for f in group],
                payload_fields=[
                    "user_id",
                    "file_path",
                    "scope",
                    "published_from",
                    "session_id",
                    "note_id",
                    "audio_id",
                    "link_id",
                ],
            )
            for f in group:
                payload = present.get(str(f["qdrant_point_id"]))
                result[f["id"]] = payload is not None and _orphan_holds(
                    collection, payload, live_paths
                )

    # checksum_mismatch: the file is there and still differs from the stored hash
    for f in by_kind.get("checksum_mismatch", []):
        result[f["id"]] = _checksum_still_differs(f)

    return result


def _checksum_still_differs(f: dict) -> bool:
    ms = _ms()
    path = f.get("path")
    if not path:
        return False
    if f.get("capture_attachment_id"):
        row = ms.fetch_one(
            "SELECT sha256 FROM capture_attachments WHERE id::text = %s",
            (str(f["capture_attachment_id"]),),
        )
        stored = row.get("sha256") if row else None
    else:
        row = ms.fetch_one(
            "SELECT file_hash FROM file_index WHERE id = %s", (f.get("file_index_id"),)
        )
        stored = row.get("file_hash") if row else None
    if not stored or not _HEX64.match(str(stored)):
        return False
    try:
        res = _sha256(Path(path), lambda: False)
    except FileNotFoundError:
        return False
    return res is not None and res[0] != stored
