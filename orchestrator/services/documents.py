# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Document library CRUD — list, detail, delete, re-ingest (LUM-160)."""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any

from auth import UserContext
from models.api_v1 import DocumentDetail
from models.api_v1 import DocumentEntityLink
from models.api_v1 import DocumentStatus
from models.api_v1 import DocumentSummary
from models.api_v1 import ReingestQueuedResponse
from services.document_names import list_name_sql
from services.document_names import name_words
from services.document_purge import DocumentNotFoundError
from services.document_purge import purge_document
from services.document_scope import visible_documents
from services.entities import resolve_relation_source_id
from services.memory_purge import PurgeResult
from visibility import visible_filter

import config
from services import external_document_index as ext_index
from services import family_folder
from services import users as users_service

_log = logging.getLogger(__name__)

_PATH_PREFIX_RE = re.compile(r"^(/home/|/data/|/app/)")


_NO_TEXT_SENTENCE = "Lumogis found no text in this file."
_HELD_BACK_SENTENCE = "Held back: it contains text that looks like instructions for an AI."


class DocumentListUnavailable(Exception):
    """The documents could not be read; an empty page would look like the end of the list."""


class SourceUnavailableError(Exception):
    """Raised when re-ingest cannot find the on-disk source file."""


def _sanitize_error_message(raw: str | None) -> str | None:
    if not raw:
        return None
    text = raw[:500]
    if _PATH_PREFIX_RE.search(text):
        parts = text.replace("\\", "/").split("/")
        text = parts[-1] if parts else text
    if "/" in text and len(text) > 80:
        return "Ingest failed"
    return text


def _relations_owner_user_id(row: dict[str, Any], ms) -> str:
    if row.get("scope") == "personal" or not row.get("published_from"):
        return row["user_id"]
    src = ms.fetch_one(
        "SELECT user_id FROM file_index WHERE id = %s AND scope = 'personal'",
        (row["published_from"],),
    )
    return src["user_id"] if src else row["user_id"]


def job_path(payload: dict[str, Any], kind: str) -> str | None:
    if kind == "ingest_upload":
        return payload.get("stored_path")
    if kind == "ingest_watch_file":
        return payload.get("path")
    return None


def _fetch_inflight_jobs(user_id: str) -> list[dict[str, Any]]:
    ms = config.get_metadata_store()
    try:
        rows = ms.fetch_all(
            """
            SELECT id, kind, payload, status
            FROM user_batch_jobs
            WHERE user_id = %s
              AND kind IN ('ingest_upload', 'ingest_watch_file')
              AND status IN ('pending', 'running')
            ORDER BY id DESC
            """,
            (user_id,),
        )
    except Exception as exc:
        _log.warning("list_documents: in-flight job query failed — %s", exc)
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        payload = row.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = {}
        if not isinstance(payload, dict):
            payload = {}
        path = job_path(payload, row["kind"])
        if not path:
            continue
        out.append(
            {
                "job_id": row["id"],
                "kind": row["kind"],
                "path": path,
                "display_name": payload.get("original_filename") or Path(path).name,
            }
        )
    return out


def _fetch_shared_source_ids(user_id: str) -> set[int]:
    """Source document ids the caller currently has a shared projection for (LUM-157)."""
    ms = config.get_metadata_store()
    try:
        rows = ms.fetch_all(
            # SCOPE-EXEMPT: caller-owned shared projection rows (published_from lookup).
            "SELECT DISTINCT published_from FROM file_index "
            "WHERE user_id = %s AND scope = 'shared' AND published_from IS NOT NULL",
            (user_id,),
        )
    except Exception as exc:
        _log.warning("list_documents: shared-source query failed — %s", exc)
        return set()
    return {int(r["published_from"]) for r in rows if r.get("published_from") is not None}


def _fetch_inflight_share_jobs(user_id: str, *, strict: bool = False) -> dict[int, dict[str, Any]]:
    """Map ``document_id`` → in-flight share/unshare job for the caller (LUM-157).

    A single in-flight share/unshare job per document is expected (the enqueue
    path is idempotent — see :func:`share_document`); if more than one is found
    the most recent wins. A failed look-up reads as no jobs, unless ``strict``.
    """
    ms = config.get_metadata_store()
    try:
        rows = ms.fetch_all(
            """
            SELECT id, kind, payload
            FROM user_batch_jobs
            WHERE user_id = %s
              AND kind IN ('share_document', 'unshare_document')
              AND status IN ('pending', 'running')
            ORDER BY id DESC
            """,
            (user_id,),
        )
    except Exception as exc:
        if strict:
            raise
        _log.warning("list_documents: in-flight share job query failed — %s", exc)
        return {}
    by_doc: dict[int, dict[str, Any]] = {}
    for row in rows:
        payload = row.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = {}
        if not isinstance(payload, dict):
            payload = {}
        doc_id = payload.get("document_id")
        if doc_id is None:
            continue
        doc_id = int(doc_id)
        if doc_id in by_doc:
            continue  # keep the most recent (rows ordered id DESC)
        by_doc[doc_id] = {
            "job_id": int(row["id"]),
            "kind": row["kind"],
            "direction": "sharing" if row["kind"] == "share_document" else "unsharing",
        }
    return by_doc


def _derive_share_fields(
    row: dict[str, Any],
    *,
    caller_user_id: str,
    shared_source_ids: set[int],
    inflight_share: dict[int, dict[str, Any]],
) -> tuple[str, int | None, bool]:
    """Return ``(share_status, in_flight_share_job_id, is_owner)`` for a row.

    ``is_owner`` — a shared projection carries the *publisher's* ``user_id`` and
    the owner's own projection is collapsed out of their list, so any row whose
    ``user_id`` equals the caller is owned by the caller (personal source or a
    projection the collapse would have hidden). See ``list_documents``.
    """
    is_owner = row.get("user_id") == caller_user_id
    scope = row.get("scope") or "personal"
    doc_id = row.get("id")

    # Member's view of another owner's shared projection.
    if scope == "shared" and not is_owner:
        return "shared", None, False

    # Owner's source row: in-flight job > shared projection > personal.
    job = inflight_share.get(int(doc_id)) if doc_id is not None else None
    if job is not None:
        return job["direction"], job["job_id"], is_owner
    if doc_id is not None and int(doc_id) in shared_source_ids:
        return "shared", None, is_owner
    return "personal", None, is_owner


def _fetch_dead_jobs_by_path(user_id: str) -> dict[str, dict[str, Any]]:
    ms = config.get_metadata_store()
    try:
        rows = ms.fetch_all(
            """
            SELECT kind, payload, error
            FROM user_batch_jobs
            WHERE user_id = %s
              AND kind IN ('ingest_upload', 'ingest_watch_file')
              AND status = 'dead'
            ORDER BY finished_at DESC NULLS LAST, id DESC
            """,
            (user_id,),
        )
    except Exception as exc:
        _log.warning("list_documents: dead job query failed — %s", exc)
        return {}
    by_path: dict[str, dict[str, Any]] = {}
    for row in rows:
        payload = row.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = {}
        if not isinstance(payload, dict):
            payload = {}
        path = job_path(payload, row["kind"])
        if not path or path in by_path:
            continue
        err = payload.get("error") or row.get("error")
        by_path[path] = {"error": err}
    return by_path


def _derive_status(
    *,
    file_path: str,
    chunk_count: int,
    inflight_paths: set[str],
    dead_by_path: dict[str, dict[str, Any]],
    unread: dict[str, str] | None = None,
) -> tuple[DocumentStatus, str | None]:
    if file_path in inflight_paths:
        return DocumentStatus.indexing, None
    if chunk_count > 0:
        return DocumentStatus.indexed, None
    dead = dead_by_path.get(file_path)
    if dead:
        msg = _sanitize_error_message(dead.get("error")) or "Ingest failed"
        return DocumentStatus.failed, msg
    if chunk_count == 0:
        # A sentence only where a note says why.
        reason = (unread or {}).get(file_path)
        sentences = {"blocked": _HELD_BACK_SENTENCE, "no_text": _NO_TEXT_SENTENCE}
        return DocumentStatus.failed, sentences.get(reason)
    return DocumentStatus.indexed, None


def _unread_reasons(user_id: str, rows: list[dict[str, Any]]) -> dict[str, str]:
    """Why documents without any pieces have none; empty if that cannot be read."""
    from services import unread_files

    paths = [r["file_path"] for r in rows if not int(r.get("chunk_count") or 0)]
    if not paths:
        return {}
    try:
        return unread_files.reason_for(user_id, paths)
    except Exception as exc:  # noqa: BLE001 - only the wording is lost
        _log.warning("documents: reasons not read (%s)", type(exc).__name__)
        return {}


def _row_to_summary(
    row: dict[str, Any],
    *,
    inflight_paths: set[str],
    dead_by_path: dict[str, dict[str, Any]],
    caller_user_id: str,
    shared_source_ids: set[int],
    inflight_share: dict[int, dict[str, Any]],
    layout: family_folder.Layout | None = None,
    unread: dict[str, str] | None = None,
) -> DocumentSummary:
    status, error_message = _derive_status(
        file_path=row["file_path"],
        chunk_count=int(row.get("chunk_count") or 0),
        inflight_paths=inflight_paths,
        dead_by_path=dead_by_path,
        unread=unread,
    )
    share_status, in_flight_share_job_id, is_owner = _derive_share_fields(
        row,
        caller_user_id=caller_user_id,
        shared_source_ids=shared_source_ids,
        inflight_share=inflight_share,
    )
    return DocumentSummary(
        document_id=row["id"],
        display_name=display_name_for(row),
        file_path=row["file_path"],
        file_type=row.get("file_type") or "",
        chunk_count=int(row.get("chunk_count") or 0),
        entity_count=int(row.get("entity_count") or 0),
        scope=row.get("scope") or "personal",
        status=status,
        indexed_at=row.get("updated_at"),
        error_message=error_message,
        share_status=share_status,  # type: ignore[arg-type]
        in_flight_share_job_id=in_flight_share_job_id,
        is_owner=is_owner,
        in_family_folder=_in_family_folder(layout, row["file_path"], share_status),
    )


def _family_layout() -> family_folder.Layout | None:
    """The family folder setting for a label; a failed read only drops the label."""
    try:
        return family_folder.load_layout()
    except Exception:  # noqa: BLE001
        _log.warning("documents: family folder setting could not be read", exc_info=True)
        return None


def _in_family_folder(
    layout: family_folder.Layout | None, file_path: str, share_status: str
) -> bool:
    if share_status not in ("shared", "partial"):
        return False  # not shared yet, or its file is gone
    place = layout.placement_for(str(file_path)) if layout else None
    return place is not None and place.shared


UPLOAD_ID_PREFIX = re.compile(r"[0-9a-f]{32}_(?=.)")


def upload_leaf_name(file_path: str) -> str:
    """The file name of a path, without the storage id when it is a member upload.

    An upload is stored as ``<uploads>/<user_id>/<32 hex>_<name>`` (``upload_storage``);
    the id is plumbing, so a name shown to a person drops it (LUM-1082). Only that exact
    shape is stripped: a watched-folder file whose own name starts with 32 hex characters
    keeps it. Uses ``config.resolve_uploads_path()`` (pure, no mkdir) because this runs on
    a read path. A path stored before ``LUMOGIS_UPLOADS_PATH`` changed keeps today's name.
    A name must never break search or the Library, so any failure keeps the plain leaf.
    """
    leaf = Path(str(file_path)).name
    m = UPLOAD_ID_PREFIX.match(leaf)
    if m is None:
        return leaf
    try:
        rel = Path(str(file_path)).relative_to(config.resolve_uploads_path())
    except Exception:  # noqa: BLE001 - elsewhere on disk, or an unreadable setting
        return leaf
    if len(rel.parts) != 2:  # not <user_id>/<leaf>
        return leaf
    return leaf[m.end() :]


def display_name_for_path(user_id: str, file_path: str) -> str:
    """The display name for a path, looked up when no row is in hand.

    Search hits carry a payload `file_path` rather than a `file_index` row, so
    this resolves the stored name for the one case that needs it — an external
    document — and short-circuits for everything else. An uploaded file never
    queries: its name is its path's basename, and a database round trip per
    search hit to learn that would be absurd.
    """
    from services import external_document_index as ext_index

    if not ext_index.is_external_path(file_path):
        return upload_leaf_name(file_path)

    try:
        ms = config.get_metadata_store()
        row = ms.fetch_one(
            # SCOPE-EXEMPT: the caller's own row, keyed on their own user_id.
            "SELECT display_name FROM file_index "
            "WHERE user_id = %s AND file_path = %s AND published_from IS NULL",
            (user_id, str(file_path)),
        )
    except Exception:  # noqa: BLE001 - a name lookup must never break search
        row = None
    stored = str((row or {}).get("display_name") or "").strip()
    if stored:
        return stored
    # Better a readable fallback than a bare integer, even with no row.
    if file_path.startswith(ext_index.PAPERLESS_SCHEME):
        return f"Paperless document {Path(str(file_path)).name}"
    return upload_leaf_name(file_path)


def display_name_for(row) -> str:
    """The name a human sees for a document. **Three renderers use this.**

    `Path(file_path).name` is right for a filesystem document and catastrophic
    for a logical one: `paperless://{src}/documents/42` yields `42` and
    `email-attachment://{src}/{sig}/0` yields `0`. A library in which every
    external document is a bare integer is not browsable — which is the entire
    point of LUM-724.

    `display_name` is NULL for every uploaded file, so they keep the old
    behaviour exactly and no backfill is needed for correctness. Uploads lose
    their storage id through `upload_leaf_name` (LUM-1082), the one place that derives it.

    One function because this derivation was fixed **three times, once per
    review round** — the list, then the detail page, then memory search — each
    fix leaving the next renderer showing a bare number. A second copy is how a
    fourth surface gets missed.
    """
    stored = (row.get("display_name") or "").strip() if hasattr(row, "get") else ""
    if stored:
        return stored
    return upload_leaf_name(str(row["file_path"] if hasattr(row, "__getitem__") else row))


def list_documents(
    user: UserContext, *, limit: int = 50, q: str | None = None
) -> list[DocumentSummary]:
    """The first page of :func:`list_document_page`, cut to ``limit``; ``[]`` if it fails."""
    try:
        rows, _ = list_document_page(user, limit=limit, q=q)
    except DocumentListUnavailable:
        return []
    return rows[:limit]


def list_document_page(
    user: UserContext,
    *,
    limit: int,
    offset: int = 0,
    q: str | None = None,
    shared_only: bool = False,
) -> tuple[list[DocumentSummary], bool]:
    """A page of the documents visible to the caller, newest first, and whether more follow.

    ``q`` (LUM-1040, the Library picker) keeps only documents whose name has every word of
    it; ``shared_only`` those the household can see. Jobs still being read are listed only on
    the unfiltered first page, on top and not counted against ``limit`` (cutting them off
    would drop rows and break paging).
    """
    ms = config.get_metadata_store()
    vis_clause, vis_params = visible_filter(user)
    name_filter = (q or "").strip()
    filter_sql = ""
    filter_params: tuple = ()
    if name_filter:
        condition, values = list_name_sql("fi", name_words(name_filter))
        filter_sql = f"AND {condition}"
        filter_params = tuple(values)
    if shared_only:
        filter_sql += (
            " AND (fi.scope = 'shared' OR EXISTS (SELECT 1 FROM file_index s "
            "WHERE s.published_from = fi.id AND s.scope = 'shared'))"
        )

    try:
        rows = ms.fetch_all(
            f"""
            SELECT fi.id, fi.file_path, fi.file_type, fi.chunk_count, fi.user_id,
                   fi.scope, fi.updated_at, fi.published_from, fi.display_name,
                   (
                     SELECT COUNT(*)::int
                     FROM entity_relations er
                     -- only what the detail view lists
                     JOIN entities e ON e.entity_id = er.source_id AND e.user_id = er.user_id
                     WHERE er.evidence_type = 'DOCUMENT'
                       AND er.evidence_id = fi.file_path
                       AND er.user_id = CASE
                         WHEN fi.scope = 'personal' OR fi.published_from IS NULL THEN fi.user_id
                         ELSE COALESCE(
                           (SELECT src.user_id FROM file_index src
                            WHERE src.id = fi.published_from AND src.scope = 'personal'
                            LIMIT 1),
                           fi.user_id
                         )
                       END
                   ) AS entity_count
            FROM file_index fi
            WHERE {vis_clause}
              -- LUM-157 collapse: hide the caller's OWN shared projection rows
              -- (they already see the personal source, marked share_status
              -- 'shared'). A projection carries the publisher's user_id, so
              -- other members' shared rows (user_id != caller) are kept.
              AND NOT (fi.published_from IS NOT NULL AND fi.user_id = %s)
              {filter_sql}
            ORDER BY fi.updated_at DESC, fi.id DESC
            LIMIT %s OFFSET %s
            """,
            (*vis_params, user.user_id, *filter_params, limit + 1, offset),
        )
    except Exception as exc:
        _log.warning("list_documents: DB query failed — %s", type(exc).__name__)
        raise DocumentListUnavailable from exc

    has_more = len(rows) > limit
    rows = rows[:limit]
    inflight = _fetch_inflight_jobs(user.user_id)
    inflight_paths = {j["path"] for j in inflight}
    indexed_paths = {r["file_path"] for r in rows}
    if offset or name_filter or shared_only:
        inflight = []  # still needed above, for each row's status
    elif has_more and inflight:
        # A file being read again may have its row on a later page: not listed twice.
        indexed_paths |= _own_indexed_paths(user.user_id, inflight_paths)
    dead_by_path = _fetch_dead_jobs_by_path(user.user_id)
    shared_source_ids = _fetch_shared_source_ids(user.user_id)
    inflight_share = _fetch_inflight_share_jobs(user.user_id)
    layout = _family_layout() if rows else None
    unread = _unread_reasons(user.user_id, rows)

    summaries = [
        _row_to_summary(
            r,
            inflight_paths=inflight_paths,
            dead_by_path=dead_by_path,
            caller_user_id=user.user_id,
            shared_source_ids=shared_source_ids,
            inflight_share=inflight_share,
            layout=layout,
            unread=unread,
        )
        for r in rows
    ]

    for job in inflight:
        if job["path"] in indexed_paths:
            continue
        summaries.append(
            DocumentSummary(
                document_id=None,
                in_flight_job_id=job["job_id"],
                display_name=job["display_name"],
                file_path=job["path"],
                file_type=Path(job["path"]).suffix.lstrip(".").lower(),
                chunk_count=0,
                entity_count=0,
                scope="personal",
                status=DocumentStatus.indexing,
                indexed_at=None,
                error_message=None,
            )
        )

    summaries.sort(
        key=lambda s: (s.indexed_at is None, s.indexed_at),
        reverse=True,
    )
    return summaries, has_more


def _own_indexed_paths(user_id: str, paths: set[str]) -> set[str]:
    try:
        rows = config.get_metadata_store().fetch_all(
            # SCOPE-EXEMPT: the caller's own rows at the paths of their own jobs
            "SELECT file_path FROM file_index WHERE user_id = %s AND file_path = ANY(%s)",
            (user_id, sorted(paths)),
        )
    except Exception as exc:  # noqa: BLE001 - at worst a row shows twice
        _log.warning("list_documents: job paths not checked — %s", type(exc).__name__)
        return set()
    return {r["file_path"] for r in rows or []}


def get_document(user: UserContext, document_id: int) -> DocumentDetail:
    """Return document detail for a persisted ``file_index`` row."""
    ms = config.get_metadata_store()
    vis_clause, vis_params = visible_filter(user)
    row = ms.fetch_one(
        f"""
        SELECT fi.id, fi.file_path, fi.file_type, fi.file_hash, fi.chunk_count,
               fi.display_name,
               fi.user_id, fi.scope, fi.updated_at, fi.published_from,
               (
                 SELECT COUNT(*)::int
                 FROM entity_relations er
                 -- only what the list below returns
                 JOIN entities e ON e.entity_id = er.source_id AND e.user_id = er.user_id
                 WHERE er.evidence_type = 'DOCUMENT'
                   AND er.evidence_id = fi.file_path
                   AND er.user_id = CASE
                     WHEN fi.scope = 'personal' OR fi.published_from IS NULL THEN fi.user_id
                     ELSE COALESCE(
                       (SELECT src.user_id FROM file_index src
                        WHERE src.id = fi.published_from AND src.scope = 'personal'
                        LIMIT 1),
                       fi.user_id
                     )
                   END
               ) AS entity_count
        FROM file_index fi
        WHERE fi.id = %s AND {vis_clause}
        """,
        (document_id, *vis_params),
    )
    if not row:
        raise DocumentNotFoundError(document_id)

    owner_uid = _relations_owner_user_id(row, ms)
    entity_rows = ms.fetch_all(
        """
        SELECT e.entity_id, e.name, e.entity_type, e.published_from
        FROM entity_relations er
        JOIN entities e ON e.entity_id = er.source_id AND e.user_id = er.user_id
        WHERE er.evidence_type = 'DOCUMENT'
          AND er.evidence_id = %s
          AND er.user_id = %s
        ORDER BY e.name ASC
        """,
        (row["file_path"], owner_uid),
    )
    entities = [
        DocumentEntityLink(
            entity_id=resolve_relation_source_id(er),
            name=er.get("name") or "",
            entity_type=er.get("entity_type") or "",
        )
        for er in entity_rows
    ]

    inflight = _fetch_inflight_jobs(user.user_id)
    inflight_paths = {j["path"] for j in inflight}
    dead_by_path = _fetch_dead_jobs_by_path(user.user_id)
    status, error_message = _derive_status(
        file_path=row["file_path"],
        chunk_count=int(row.get("chunk_count") or 0),
        inflight_paths=inflight_paths,
        dead_by_path=dead_by_path,
        unread=_unread_reasons(user.user_id, [row]),
    )
    share_status, in_flight_share_job_id, is_owner = _derive_share_fields(
        row,
        caller_user_id=user.user_id,
        shared_source_ids=_fetch_shared_source_ids(user.user_id),
        inflight_share=_fetch_inflight_share_jobs(user.user_id),
    )

    # LUM-585 — "Shared by {member}" attribution: only for a NON-owner viewing a
    # SHARED document. ``owner_uid`` is already resolved above, so this is one
    # extra user lookup on the single-row detail endpoint (no N+1; the list
    # endpoint deliberately leaves ``shared_by`` unset). Degrades to None.
    shared_by = None
    if not is_owner and share_status in ("shared", "partial"):
        shared_by = users_service.display_label_for(owner_uid)

    file_path = row["file_path"]
    return DocumentDetail(
        document_id=row["id"],
        display_name=display_name_for(row),
        file_path=file_path,
        file_type=row.get("file_type") or "",
        chunk_count=int(row.get("chunk_count") or 0),
        entity_count=int(row.get("entity_count") or 0),
        scope=row.get("scope") or "personal",
        status=status,
        indexed_at=row.get("updated_at"),
        error_message=error_message,
        file_hash=row.get("file_hash"),
        entities=entities,
        source_available=_original_there(file_path),
        share_status=share_status,  # type: ignore[arg-type]
        in_flight_share_job_id=in_flight_share_job_id,
        is_owner=is_owner,
        shared_by=shared_by,
        in_family_folder=_in_family_folder(_family_layout(), file_path, share_status),
    )


def _original_there(path: str) -> bool:
    """Whether the document's own file can be read.

    Stored paths hold no links, so a link at the file or at a folder above it was put there
    later and could lead anywhere.
    """
    return os.path.isfile(path) and os.path.realpath(path) == path and os.access(path, os.R_OK)


def original_file(user: UserContext, document_id: int) -> tuple[Path, str]:
    """The file a document was read from, and the name to save it under."""
    doc = visible_documents(user, [document_id]).get(document_id)
    if doc is None:
        raise DocumentNotFoundError(document_id)
    # The answer starts before the file is opened, so a file that can't be read is refused here.
    path = doc.file_path
    if not _original_there(path):
        raise SourceUnavailableError(path)
    name = display_name_for({"display_name": doc.display_name, "file_path": path})
    return Path(path), name


def delete_document(user_id: str, document_id: int) -> PurgeResult:
    row = _fetch_personal_source(user_id, document_id)
    if row is not None:
        family_folder.refuse_delete(str(row.get("file_path") or ""))
    return purge_document(user_id=user_id, document_id=document_id)


def reingest_document(
    user_id: str,
    document_id: int,
    *,
    force: bool = False,
) -> ReingestQueuedResponse:
    ms = config.get_metadata_store()
    row = ms.fetch_one(
        "SELECT id, file_path FROM file_index "
        "WHERE id = %s AND user_id = %s AND scope = 'personal'",
        (document_id, user_id),
    )
    if not row:
        raise DocumentNotFoundError(document_id)

    file_path = row["file_path"]
    if not _original_there(file_path):
        raise SourceUnavailableError(file_path)

    from services.batch_queue import enqueue

    upload_root = (config.get_uploads_path() / user_id).resolve(strict=False)
    resolved = Path(file_path).resolve(strict=False)
    try:
        under_uploads = resolved.is_relative_to(upload_root)
    except AttributeError:
        under_uploads = str(resolved).startswith(str(upload_root))

    if under_uploads:
        job_id = enqueue(
            user_id=user_id,
            kind="ingest_upload",
            payload={
                "stored_path": file_path,
                "file_id": uuid.uuid4().hex,
                "original_filename": Path(file_path).name,
                "force": force,
                "document_id": document_id,
            },
        )
    else:
        job_id = enqueue(
            user_id=user_id,
            kind="ingest_watch_file",
            payload={"path": file_path, "force": force, "document_id": document_id},
        )

    from services import ingest_progress as ip

    ip.update_ingest_job_progress(job_id=job_id, user_id=user_id, stage="queued")

    return ReingestQueuedResponse(document_id=document_id, job_id=job_id, queued=True)


# ---------------------------------------------------------------------------
# Household document sharing (LUM-157)
# ---------------------------------------------------------------------------


class DocumentNotSharedError(Exception):
    """Raised when unshare targets a document with no active shared projection."""


def _fetch_personal_source(user_id: str, document_id: int) -> dict[str, Any] | None:
    """Owner-only, personal-source-only fetch (mirrors routes/scope.py guard)."""
    ms = config.get_metadata_store()
    return ms.fetch_one(
        # `file_path` is projected so callers can apply the LUM-724 external
        # guard without a second round trip.
        "SELECT id, file_path FROM file_index "
        "WHERE id = %s AND user_id = %s AND scope = 'personal'",
        (document_id, user_id),
    )


def _document_is_shared(user_id: str, document_id: int) -> bool:
    """True if a shared projection exists (or a share job is in flight)."""
    if document_id in _fetch_inflight_share_jobs(user_id):
        return True
    ms = config.get_metadata_store()
    row = ms.fetch_one(
        "SELECT 1 FROM file_index "
        "WHERE published_from = %s AND scope = 'shared' AND user_id = %s LIMIT 1",
        (document_id, user_id),
    )
    return bool(row)


def _enqueue_share_job(user_id: str, document_id: int, *, kind: str, share_status: str):
    """Enqueue a share/unshare job, coalescing on an existing in-flight job."""
    from models.api_v1 import ShareQueuedResponse

    # Single in-flight share/unshare job per document (concurrency guard): if a
    # share or unshare job for this document is already pending/running, reuse it
    # rather than racing a second projection against it.
    existing = _fetch_inflight_share_jobs(user_id).get(document_id)
    if existing is not None and existing.get("kind") == kind:
        return ShareQueuedResponse(
            document_id=document_id,
            job_id=existing["job_id"],
            share_status=existing["direction"],
        )

    from services.batch_queue import enqueue

    from services import batch_handlers as _batch_handlers_registered  # noqa: F401

    job_id = enqueue(user_id=user_id, kind=kind, payload={"document_id": document_id})

    from services import ingest_progress as ip

    ip.update_ingest_job_progress(job_id=job_id, user_id=user_id, stage="queued")
    return ShareQueuedResponse(document_id=document_id, job_id=job_id, share_status=share_status)


def outdate_share_in_flight(user_id: str, document_id: int) -> None:
    """Queue an un-share behind a share job in flight, so that job stands down.

    For the paths that un-share at once and so leave no job of their own.
    """
    job = _fetch_inflight_share_jobs(user_id, strict=True).get(document_id)
    if job is not None and job["kind"] == "share_document":
        _enqueue_share_job(user_id, document_id, kind="unshare_document", share_status="unsharing")


def share_document(user_id: str, document_id: int):
    """Queue a share job for the caller's own personal document (LUM-157).

    Synchronous owner + ``scope='personal'`` guard (fail-fast 404 before
    enqueue); the projection itself runs in the ``share_document`` background
    job. Idempotent — a duplicate share coalesces onto the in-flight job.
    """
    row = _fetch_personal_source(user_id, document_id)
    if row is None:
        raise DocumentNotFoundError(document_id)
    # LUM-724 D1. One of THREE publish doors — see
    # `external_document_index.refuse_share_if_external` for the other two, which
    # do not pass through here at all.
    ext_index.refuse_share_if_external(str(row.get("file_path") or ""))
    family_folder.refuse_only_me(str(row.get("file_path") or ""))
    return _enqueue_share_job(user_id, document_id, kind="share_document", share_status="sharing")


def unshare_document(user_id: str, document_id: int):
    """Queue an unshare job for the caller's own shared document (LUM-157)."""
    row = _fetch_personal_source(user_id, document_id)
    if row is None:
        raise DocumentNotFoundError(document_id)
    family_folder.refuse_unshare(str(row.get("file_path") or ""))
    if not _document_is_shared(user_id, document_id):
        raise DocumentNotSharedError(document_id)
    return _enqueue_share_job(
        user_id, document_id, kind="unshare_document", share_status="unsharing"
    )
