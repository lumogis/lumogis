# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Ingest pipeline: extract, chunk, embed, store.

Includes performance guardrails (rate limiting, CPU monitoring) and a
filesystem watcher for real-time ingestion of files dropped into the inbox.
"""

import errno
import functools
import hashlib
import json
import logging
import os
import shutil
import time
import traceback
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import timezone
from pathlib import Path
from pathlib import PurePosixPath
from typing import Literal

import hooks
import httpx
import psutil
from auth import UserContext
from events import Event
from models.ingest import IngestResult
from models.ingest import IngestStats
from services.chunking import Chunk
from services.chunking import TokenCounter
from services.chunking import chunk_elements
from services.chunking import chunk_text  # noqa: F401 - re-export (signals/feed_monitor)
from services.chunking import resolve_token_counter
from services.document_elements import elements_from_text
from services.document_elements import elements_to_text
from services.document_elements import extract_elements
from services.entity_name_rules import NameRulesUnavailable
from services.injection_sanitiser import _severity_max
from services.injection_sanitiser import sanitise_at_ingest
from services.injection_sanitiser import sanitize_attribute_source_token
from services.point_ids import document_chunk_point_id
from services.point_ids import email_attachment_chunk_point_id
from services.point_ids import external_document_chunk_point_id
from services.upload_storage import is_under_member_uploads
from visibility import visible_filter
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

import config
from services import embed_text
from services import unread_files

_log = logging.getLogger(__name__)

# LUM-972: bump when chunk boundaries or payload fields change in a way that needs
# a re-read. The counter built by OllamaEmbedder.token_counter() is part of the
# pipeline: changing it changes chunk boundaries and needs the same bump
# (tests/test_chunking.py::test_chunker_golden_output_pins_ingest_version).
# Versions (file_index.ingest_version; migration 090 documents 1 and 2):
#   1 = before LUM-972, or a read that skipped OCR pages (the next Rescan retries)
#   2 = structure-aware chunks with pages (LUM-972)
#   3 = no source text dropped: table headers, closing and over-cap headings (LUM-1052)
INGEST_VERSION = 3

# Texts per ``embed_batch`` call: a large document never depends on one 60 s request.
_EMBED_BATCH = 32


def _file_hash(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _delete_legacy_chunk_ids(
    vs,
    *,
    user_id: str,
    file_path: str,
    chunk_count_fallback: int,
    point_id_for_chunk: Callable[[int], str],
    keep: set[int] | frozenset[int] = frozenset(),
) -> None:
    """Delete the deterministic ids of chunks ``0..chunk_count_fallback-1`` not in ``keep``.

    Fallback for pre-LUM-505 points that the payload filters may miss. One copy for
    the clear and the prune paths (VERIFY-PLAN LUM-972).
    """
    for i in range(chunk_count_fallback):
        if i in keep:
            continue
        pid = point_id_for_chunk(i)
        try:
            vs.delete(collection="documents", id=pid)
        except Exception:
            _log.warning(
                "ingest_vector_clear_failed point_id=%r file_path=%r user=%r",
                pid,
                file_path,
                user_id,
                exc_info=True,
            )


def _delete_document_vectors_for_path(
    *,
    user_id: str,
    file_path: str,
    chunk_count_fallback: int,
    point_id_for_chunk: Callable[[int], str],
) -> None:
    """Remove all Qdrant document vectors for a path before re-ingest.

    Primary path uses ``user_id`` + ``file_path`` payload filters so sparse
    chunk indices (when ``block_ingest`` skips early chunks) are cleared.
    Legacy deterministic IDs remain as a fallback for pre-LUM-505 points.
    """
    vs = config.get_vector_store()
    vs.delete_where(
        collection="documents",
        filter={
            "must": [
                {"key": "user_id", "match": {"value": user_id}},
                {"key": "file_path", "match": {"value": file_path}},
            ]
        },
    )
    _delete_legacy_chunk_ids(
        vs,
        user_id=user_id,
        file_path=file_path,
        chunk_count_fallback=chunk_count_fallback,
        point_id_for_chunk=point_id_for_chunk,
    )


def _prune_document_vectors_for_path(
    *,
    user_id: str,
    file_path: str,
    written: set[int],
    chunk_count_fallback: int,
    point_id_for_chunk: Callable[[int], str],
) -> None:
    """Delete the path's points that a re-read did NOT write (LUM-972).

    Runs after the last upsert: new points overwrite old ones at their
    deterministic ids, then this removes the rest. (a) personal points whose
    ``chunk_index`` is not in ``written``; (b) every non-personal copy of the path
    (shared/system projections, exactly what the old clear removed, so
    ``reproject_shared_on_reingest`` rebuilds them); (c) legacy fallback ids.
    Both payload filters carry ``user_id`` + ``file_path`` in ``must``, so neither
    can become a match-all.
    """
    vs = config.get_vector_store()
    base = [
        {"key": "user_id", "match": {"value": user_id}},
        {"key": "file_path", "match": {"value": file_path}},
    ]
    personal: dict = {"must": [*base, {"key": "scope", "match": {"value": "personal"}}]}
    if written:
        personal["must_not"] = [{"key": "chunk_index", "match": {"any": sorted(written)}}]
    vs.delete_where(collection="documents", filter=personal)
    # A point indexed before sign-in existed moved to the account but kept the id of the
    # ``default`` user (LUM-31), so the new write lay beside it, not over it.
    vs.delete_where(
        collection="documents",
        filter={
            "must": [*base, {"key": "scope", "match": {"value": "personal"}}],
            "must_not": [{"key": "id_user", "match": {"value": user_id}}],
        },
    )
    vs.delete_where(
        collection="documents",
        filter={
            "must": list(base),
            "must_not": [{"key": "scope", "match": {"value": "personal"}}],
        },
    )
    _delete_legacy_chunk_ids(
        vs,
        user_id=user_id,
        file_path=file_path,
        chunk_count_fallback=chunk_count_fallback,
        point_id_for_chunk=point_id_for_chunk,
        keep=written,
    )


def _row_deleted(document_id: int) -> bool:
    """True only when the database says the Library row a re-read started from is gone.

    Its path's points are then not this read's to clear: a member erasure keeps the
    household's copy under the same member and path. ``finish_if_deleted`` decides.
    """
    row = config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: existence check by the id of the caller's own row.
        "SELECT EXISTS (SELECT 1 FROM file_index WHERE id = %s) AS there",
        (document_id,),
    )
    return row is not None and row.get("there") is False


def _embed_batch_halving(embedder, texts: list[str]) -> list[list[float]]:
    """``embed_batch``, retrying a timed-out batch as two halves, down to one text."""
    try:
        return embedder.embed_batch(texts)
    except httpx.TimeoutException:
        if len(texts) <= 1:
            raise
        mid = len(texts) // 2
        return _embed_batch_halving(embedder, texts[:mid]) + _embed_batch_halving(
            embedder, texts[mid:]
        )


def _embed_texts(embedder, texts: list[str]) -> list[list[float]]:
    vectors: list[list[float]] = []
    for i in range(0, len(texts), _EMBED_BATCH):
        vectors.extend(_embed_batch_halving(embedder, texts[i : i + _EMBED_BATCH]))
    return vectors


_HEADING_PAYLOAD_MAX = 200


def _cut_heading(h: str) -> str:
    return h if len(h) <= _HEADING_PAYLOAD_MAX else h[: _HEADING_PAYLOAD_MAX - 1] + "…"


def _ingest_chunked_text(
    *,
    user_id: str,
    logical_path: str,
    file_type: str,
    chunks: list[Chunk],
    point_id_for_chunk: Callable[[int], str],
    prune_stale: Callable[[set[int]], None],
) -> tuple[int, int]:
    """Sanitise, embed, upsert, then prune. Returns (chunk_count_written, drops_blocked_high).

    Write order (LUM-972, upsert then prune): (1) sanitise every chunk and heading,
    (2) embed in batches of ``_EMBED_BATCH``, (3) upsert every non-blocked chunk at
    its deterministic id (overwriting the old point with the same index), (4) only
    after the last upsert call ``prune_stale(written_indices)``. Nothing is deleted
    before the new points exist: a failure in (1)-(2) leaves the old version
    untouched, and one in (3) leaves old and new points mixed, never none.
    """
    embedder = config.get_embedder()
    vs = config.get_vector_store()
    scanner = config.get_injection_scanner()

    # (index, sanitised text, sanitised heading path, embed input, origin meta)
    sanitized_rows: list[tuple[int, str, list[str], str, dict]] = []
    drops_blocked_high = 0
    heading_cache: dict[str, dict] = {}

    for i, chunk in enumerate(chunks):
        outcome = sanitise_at_ingest(chunk.text, scanner=scanner, skip_if_empty=True)
        heading_outcomes = []
        for h in chunk.heading_path:
            ho = heading_cache.get(h)
            if ho is None:
                ho = sanitise_at_ingest(h, scanner=scanner, skip_if_empty=True)
                heading_cache[h] = ho
            heading_outcomes.append(ho)
        all_outcomes = [outcome, *heading_outcomes]
        blocked = any(o["blocked_high"] for o in all_outcomes)
        pattern_hits = list(dict.fromkeys(h for o in all_outcomes for h in o["pattern_hits"]))
        flagged = any(o["injection_flagged"] for o in all_outcomes)
        severity = "none"
        for o in all_outcomes:
            severity = _severity_max(severity, o["max_severity"])

        if blocked:
            drops_blocked_high += 1
            _log.warning(
                (
                    "ingest_blocked_high user_id=%s file_path=%s chunk_index=%s "
                    "pattern_hits=%s severity=%s"
                ),
                user_id,
                logical_path,
                i,
                pattern_hits,
                severity,
            )
            hooks.fire_background(
                Event.INJECTION_FLAGGED,
                user_id=user_id,
                source="ingest_pipeline",
                file_path=logical_path,
                chunk_index=i,
                severity=severity,
                action=os.environ.get("INJECTION_ACTION", "wrap"),
                pattern_hits=pattern_hits,
                sanitised_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                stage="ingest",
            )
            continue

        if flagged:
            lvl = logging.WARNING if severity == "high" else logging.INFO
            _log.log(
                lvl,
                "inject_flag_at_ingest user_id=%s file_path=%s chunk_index=%s pattern_hits=%s",
                user_id,
                logical_path,
                i,
                pattern_hits,
            )
            hooks.fire_background(
                Event.INJECTION_FLAGGED,
                user_id=user_id,
                source="ingest_pipeline",
                file_path=logical_path,
                chunk_index=i,
                severity=severity,
                action=os.environ.get("INJECTION_ACTION", "wrap"),
                pattern_hits=pattern_hits,
                sanitised_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                stage="ingest",
            )

        sanitized_text = outcome["text"]
        heading_path_s = [_cut_heading(ho["text"]) for ho in heading_outcomes]
        # The embedding input carries the heading path; the stored text does not
        # (each heading's own line is already in the first chunk's text).
        # NB: the chunker may have shortened the prefix for a chunk with an
        # extreme path; the full sanitised path is used here regardless.
        embed_input = embed_text.document_chunk(heading_path_s, sanitized_text)
        iso_ingested = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        safe_source = sanitize_attribute_source_token(str(logical_path))

        payload_origin: dict = {
            "trusted": False,
            "scope": "personal",
            "source": safe_source,
            "ingested": iso_ingested,
            "pattern_hits": pattern_hits,
            "injection_flagged": bool(flagged),
            "pre_wrapped": False,
        }

        sanitized_rows.append((i, sanitized_text, heading_path_s, embed_input, payload_origin))

    # Taken before embedding, which can take minutes: a space that changes meanwhile
    # must not be named on vectors the earlier one made. Other stores have no spaces.
    embedding_space = getattr(vs, "embedding_space", None)
    space = embedding_space() if embedding_space else None
    if sanitized_rows:
        vectors = _embed_texts(embedder, [row[3] for row in sanitized_rows])
    else:
        vectors = []

    written: set[int] = set()
    for (idx, sanitized_text, heading_path_s, _embed_input, origin_meta), vec in zip(
        sanitized_rows, vectors
    ):
        doc_id = point_id_for_chunk(idx)
        chunk = chunks[idx]
        payload: dict = {
            "file_path": logical_path,
            "chunk_index": idx,
            "text": sanitized_text,
            "file_type": file_type,
            "user_id": user_id,
            "scope": "personal",
            "heading_path": heading_path_s,
            # Whose id the point id was made from; see _prune_document_vectors_for_path.
            "id_user": user_id,
        }
        if embedding_space:
            payload["embed_space"] = space or ""
        if config.is_injection_sanitiser_enabled():
            payload["origin"] = origin_meta
        if heading_path_s:
            payload["section_header"] = heading_path_s[-1]
        if chunk.page_start is not None:
            payload["page_start"] = chunk.page_start
        if chunk.page_end is not None:
            payload["page_end"] = chunk.page_end
        vs.upsert(
            collection="documents",
            id=doc_id,
            vector=vec,
            payload=payload,
        )
        written.add(idx)

    prune_stale(written)
    return len(written), drops_blocked_high


def _emit_document_ingested_and_entities(
    *,
    logical_path: str,
    chunk_count_written: int,
    user_id: str,
    text: str,
    ingestion_source_kind: str = "filesystem",
) -> list[str]:
    """Extract/store document entities; return pruned relation ids (LUM-604)."""
    hooks.fire_background(
        Event.DOCUMENT_INGESTED,
        file_path=logical_path,
        chunk_count=chunk_count_written,
        user_id=user_id,
        ingestion_source_kind=ingestion_source_kind,
    )
    try:
        from services.entities import EntityExtractionCutOff
        from services.entities import EntityExtractionFailed
        from services.entities import EntityExtractionUnavailable
        from services.entities import extract_entities
        from services.entities import store_entities

        from services import document_entity_cascade
        from services import task_models

        # Strict: the prune below removes links this pass does not name, so a failed
        # model call must not look like "found nothing". The links stay; the next
        # change re-reads. NOTE (LUM-977): an entry that fails to *store* is still
        # skipped and pruned here (``raise_on_error`` is Learn's only).
        complete = True
        try:
            entities = extract_entities(text, user_id=user_id, strict=True)
        except EntityExtractionCutOff as exc:
            # Store what the reply holds, but prune nothing: the rest is unknown.
            _log.warning("Entities of document %s are incomplete: reply was cut off", logical_path)
            entities, complete = exc.entities, False
        except (EntityExtractionFailed, EntityExtractionUnavailable) as exc:
            # A home without a model reads no names: expected, not a warning.
            no_model = task_models.resolve_task_model("entity_extraction", user_id=user_id) is None
            _log.log(
                logging.INFO if no_model else logging.WARNING,
                "Entities not read from document %s: %s",
                logical_path,
                exc,
            )
            return []
        entity_ids: list[str] = []
        if entities:
            entity_ids = store_entities(
                entities,
                evidence_id=logical_path,
                evidence_type="DOCUMENT",
                user_id=user_id,
            )
            _log.info("Stored %d entities from document %s", len(entity_ids), logical_path)
        if not complete:
            return []
        return document_entity_cascade.prune_stale_document_entity_relations(
            config.get_metadata_store(), logical_path, user_id, entity_ids
        )
    except NameRulesUnavailable:
        # LUM-966: the member's name rules could not be read, so nothing was
        # stored (fail closed: reading no rules would re-learn deleted names).
        # Withhold the stored hash — and age the row for the poll-mode mtime
        # fast path — so the next hash-based scan (start-up scan, admin Rescan,
        # poll tick) re-reads the file. The same "hash deliberately not
        # advanced" mechanism as blocked-high chunks above.
        # NOTE: external documents and email attachments re-poll by cursor, not
        # hash, so they keep no entities until re-read (residual 6, LUM-966).
        _log.warning("entity extraction deferred: name rules unavailable; the next rescan re-reads")
        try:
            config.get_metadata_store().execute(
                "UPDATE file_index SET file_hash = '', updated_at = to_timestamp(0) "
                # SCOPE-EXEMPT: the member's own source row (published_from IS NULL).
                "WHERE user_id = %s AND file_path = %s AND published_from IS NULL",
                (user_id, logical_path),
            )
        except Exception:  # noqa: BLE001 - best effort; the store may be the outage
            _log.warning("entity extraction deferred: could not clear the file hash")
        return []
    except Exception:
        _log.exception("Entity extraction failed for document %s", logical_path)
        return []


def _drop_names_of_emptied(user_id: str, logical_path: str) -> list[str]:
    """Drop the links of a document without text any more; returns them like a re-read.

    Call it before the new hash is stored: after a stop in between, the next look reads
    the document again.
    """
    from services import document_entity_cascade

    return document_entity_cascade.prune_stale_document_entity_relations(
        config.get_metadata_store(), logical_path, user_id, []
    )


_PICTURES = frozenset({".jpg", ".jpeg", ".png", ".webp"})


def _note_without_text(user_id: str, file_path: str, ext: str) -> None:
    """Note a file without text, except a picture the member did not upload themselves.

    Most photos in a folder have no text; they would fill the member's list.
    """
    if ext in _PICTURES and not is_under_member_uploads(file_path, user_id):
        unread_files.forget(user_id, file_path)
    else:
        unread_files.note(user_id, file_path, "no_text")


@dataclass
class _Read:
    """The Library row a read writes to, once there is one."""

    document_id: int | None = None


def ingest_file(
    file_path: str,
    *,
    user_id: str,
    force: bool = False,
    known_id: int | None = None,
    reread_older: bool = False,
    count_tokens: TokenCounter | None = None,
    on_progress: Callable[[str, int | None, str | None], None] | None = None,
) -> IngestResult:
    """Ingest one file and attribute every artifact to ``user_id``.

    ``reread_older`` (LUM-972, set only by the admin Rescan) re-reads an unchanged
    file that an older ingest pipeline indexed (``file_index.ingest_version`` below
    :data:`INGEST_VERSION`). The start-up scan never sets it.

    ``known_id`` is the Library row the caller decided to re-read. If it is gone the
    document was deleted since, and nothing is read. A document deleted during the
    read stays deleted.

    Phase 3: ``user_id`` is keyword-only and required. The watcher and
    the ``POST /ingest`` route both resolve a real owner before calling
    this; we no longer accept a "default" fallback.
    """
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("ingest_file: user_id (keyword-only) is required")
    path = Path(file_path)
    ext = path.suffix.lower()

    extractors = config.get_extractors()
    if ext not in extractors:
        _log.debug("No extractor for %s, skipping %s", ext, file_path)
        return IngestResult(file_path=file_path, chunk_count=0, skipped=True)

    meta = config.get_metadata_store()
    # Personal duplicate detection: a file already ingested under THIS user's
    # personal scope short-circuits re-extraction. Shared/system projection
    # rows must not collapse the precheck (a publisher can re-ingest the
    # original personal version even after publishing a shared projection).
    where_clause, where_params = visible_filter(
        UserContext(user_id=user_id), scope_filter="personal"
    )
    existing = meta.fetch_one(
        (
            "SELECT id, file_hash, chunk_count, ingest_version FROM file_index "
            f"WHERE file_path = %s AND {where_clause}"
        ),
        (file_path, *where_params),
    )
    if known_id is not None and (not existing or existing.get("id") != known_id):
        return IngestResult(file_path=file_path, chunk_count=0, skipped=True)
    # After that check: a deleted upload's file is gone with it.
    new_hash = _file_hash(file_path)
    if (
        not force
        and existing
        and existing["file_hash"] == new_hash
        and not (reread_older and (existing.get("ingest_version") or 1) < INGEST_VERSION)
    ):
        _log.info("Skipping unchanged: %s", file_path)
        return IngestResult(file_path=file_path, chunk_count=0, skipped=True)

    read = _Read(existing.get("id") if existing else None)
    try:
        return _index_file(
            file_path,
            user_id=user_id,
            ext=ext,
            new_hash=new_hash,
            existing=existing,
            count_tokens=count_tokens,
            on_progress=on_progress,
            read=read,
        )
    finally:
        if read.document_id is not None:
            from services import document_purge

            if document_purge.finish_if_deleted(
                user_id=user_id, document_id=read.document_id, logical_path=file_path
            ):
                unread_files.forget(user_id, file_path)  # deleted on purpose, not "not read"


def _index_file(
    file_path: str,
    *,
    user_id: str,
    ext: str,
    new_hash: str,
    existing: dict | None,
    count_tokens: TokenCounter | None,
    on_progress: Callable[[str, int | None, str | None], None] | None,
    read: _Read,
) -> IngestResult:
    """Extract, index and record one file for :func:`ingest_file`."""
    meta = config.get_metadata_store()
    where_clause, where_params = visible_filter(
        UserContext(user_id=user_id), scope_filter="personal"
    )
    old_chunk_count = int(existing["chunk_count"]) if existing else 0

    def _progress(stage: str, msg: str | None = None) -> None:
        if on_progress is not None:
            on_progress(stage, None, msg)

    def _point_id(i: int) -> str:
        return document_chunk_point_id(user_id, file_path, i)

    # Stale path vectors are pruned AFTER the new ones are written (LUM-972): a
    # failed read (extract, chunk, embed) must leave the old index untouched.
    _progress("extracting")
    result = extract_elements(file_path, ext)
    text = elements_to_text(result.elements)
    _progress("chunking")
    counter = count_tokens or resolve_token_counter(config.get_embedder())
    chunks = chunk_elements(result.elements, counter)
    ocr_used = result.ocr_pages > 0
    # A read that skipped OCR pages (cap, time budget, failed page) is indexed with
    # what was read but stays below the current version, so the next re-reading
    # Rescan tries again.
    written_version = INGEST_VERSION if result.ocr_pages_skipped == 0 else 1
    if result.ocr_pages_skipped:
        _log.warning("ingest_partial_ocr path=%s skipped=%d", file_path, result.ocr_pages_skipped)
        if existing and (not chunks or existing["file_hash"] == new_hash):
            # A re-read of a document that already has an index must not replace it
            # with a PARTIAL read (page cap, time budget, a failed page): the old
            # index may hold pages this read could not reach. Keep it; the row stays
            # as it was, so a later Rescan (after the cap or the failure is fixed)
            # tries again. A changed file with some readable pages is still indexed.
            _log.warning("ingest_partial_ocr_kept_old_index path=%s", file_path)
            return IngestResult(file_path=file_path, chunk_count=0, skipped=True)

    def _still_ours() -> bool:
        return not (existing and _row_deleted(existing.get("id")))

    def _prune(written: set[int]) -> None:
        if _still_ours():
            _prune_document_vectors_for_path(
                user_id=user_id,
                file_path=file_path,
                written=written,
                chunk_count_fallback=old_chunk_count,
                point_id_for_chunk=_point_id,
            )

    if not chunks:
        # The file really is empty now (or has no text): clear whatever it had
        # (partial block_ingest can leave points without a file_index row).
        if _still_ours():
            _delete_document_vectors_for_path(
                user_id=user_id,
                file_path=file_path,
                chunk_count_fallback=old_chunk_count,
                point_id_for_chunk=_point_id,
            )
            if result.ocr_pages_skipped:  # only a new file gets here with skipped pages
                unread_files.note(user_id, file_path, "unreadable")
            else:
                _note_without_text(user_id, file_path, ext)
        if existing:
            removed = _drop_names_of_emptied(user_id, file_path)
            meta.execute(
                (
                    "UPDATE file_index SET chunk_count = 0, file_hash = %s, "
                    "file_type = %s, ingest_version = %s, ocr_used = %s, updated_at = NOW() "
                    f"WHERE file_path = %s AND {where_clause}"
                ),
                (new_hash, ext, written_version, ocr_used, file_path, *where_params),
            )
            return IngestResult(
                file_path=file_path,
                chunk_count=0,
                ocr_used=ocr_used,
                removed_document_entity_ids=removed,
            )
        _log.info("No text extracted from %s", file_path)
        return IngestResult(file_path=file_path, chunk_count=0, skipped=True, no_text=True)

    _progress("embedding")
    chunk_count_written, drops_blocked_high = _ingest_chunked_text(
        user_id=user_id,
        logical_path=file_path,
        file_type=ext,
        chunks=chunks,
        point_id_for_chunk=_point_id,
        prune_stale=_prune,
    )

    has_index_row = existing is not None
    file_index_chunk_count_arg = chunk_count_written

    if drops_blocked_high > 0:
        if has_index_row:
            meta.execute(
                (
                    "UPDATE file_index SET "
                    "chunk_count = %s, "
                    "file_type = %s, "
                    "updated_at = NOW() "
                    f"WHERE file_path = %s AND {where_clause}"
                ),
                (file_index_chunk_count_arg, ext, file_path, *where_params),
            )
            _log.warning(
                (
                    "Ingest completed with BLOCKED HIGH chunks — file_hash deliberately not "
                    "advanced (drops_blocked_high=%d file_path=%s user=%s); policy change + "
                    "re-ingest will retry."
                ),
                drops_blocked_high,
                file_path,
                user_id,
            )
        else:
            _log.warning(
                "Ingest aborted before file_index row (drops_blocked_high=%d, file_path=%s)",
                drops_blocked_high,
                file_path,
            )
        if not has_index_row or chunk_count_written == 0:
            unread_files.note(user_id, file_path, "blocked")
        else:
            unread_files.forget(user_id, file_path)
        _log.info(
            "Partial ingest bookkeeping: wrote %s / %s chunks (%s skipped high-severity)",
            chunk_count_written,
            len(chunks),
            drops_blocked_high,
        )
        if config.get_graph_mode() != "disabled":
            _progress("graph")
        removed = _emit_document_ingested_and_entities(
            logical_path=file_path,
            chunk_count_written=chunk_count_written,
            user_id=user_id,
            text=text,
            ingestion_source_kind="filesystem",
        )
        return IngestResult(
            file_path=file_path,
            chunk_count=chunk_count_written,
            ocr_used=ocr_used,
            removed_document_entity_ids=removed,
            blocked=not has_index_row,
        )

    if existing:
        # By id, never an upsert: a document deleted during the read stays deleted.
        row = meta.fetch_one(
            # SCOPE-EXEMPT: the owner's own source row, the one this read started from.
            "UPDATE file_index SET file_hash = %s, chunk_count = %s, file_type = %s, "
            "ingest_version = %s, ocr_used = %s, updated_at = NOW() "
            "WHERE id = %s RETURNING id",
            (new_hash, chunk_count_written, ext, written_version, ocr_used, existing.get("id")),
        )
        if row is None:
            return IngestResult(file_path=file_path, chunk_count=0, skipped=True)
    else:
        row = meta.fetch_one(
            "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, "
            "scope, ingest_version, ocr_used) "
            "VALUES (%s, %s, %s, %s, %s, 'personal', %s, %s) "
            # LUM-157: file_index_user_path_uniq is PARTIAL (WHERE published_from IS
            # NULL) since migration 046, so the ON CONFLICT arbiter must name that
            # index predicate. Source ingest rows always have published_from NULL.
            "ON CONFLICT (user_id, file_path) WHERE published_from IS NULL DO UPDATE SET "
            "file_hash = EXCLUDED.file_hash, "
            "chunk_count = EXCLUDED.chunk_count, "
            "file_type = EXCLUDED.file_type, "
            "ingest_version = EXCLUDED.ingest_version, "
            "ocr_used = EXCLUDED.ocr_used, "
            "updated_at = NOW() "
            "RETURNING id",
            (file_path, new_hash, ext, chunk_count_written, user_id, written_version, ocr_used),
        )
        read.document_id = row.get("id") if row else None
    unread_files.forget(user_id, file_path)

    _log.info(
        "Ingested %s: %d chunks written (planned=%d blocked_high_skips=%d)",
        file_path,
        chunk_count_written,
        len(chunks),
        drops_blocked_high,
    )
    if config.get_graph_mode() != "disabled":
        _progress("graph")
    removed = _emit_document_ingested_and_entities(
        logical_path=file_path,
        chunk_count_written=chunk_count_written,
        user_id=user_id,
        text=text,
        ingestion_source_kind="filesystem",
    )

    return IngestResult(
        file_path=file_path,
        chunk_count=chunk_count_written,
        ocr_used=ocr_used,
        removed_document_entity_ids=removed,
    )


class SourceRemovedError(RuntimeError):
    """The source was removed, so nothing of its documents is read in."""


def _for_a_live_source(path_of: Callable[..., str]):
    """Refuse a removed source, and delete what was written if it is removed meanwhile.

    A removal deletes the source and then looks for documents; the writer here
    writes and then looks for the source. Whichever comes second sees the other.
    """

    def decorate(ingest):
        @functools.wraps(ingest)
        def run(**kwargs) -> IngestResult:
            from services import document_purge

            user_id, source_id = kwargs.get("user_id"), kwargs.get("source_id")
            if document_purge.source_removed(user_id, source_id):
                raise SourceRemovedError(f"source {source_id} was removed")
            try:
                return ingest(**kwargs)
            finally:
                document_purge.forget_if_source_removed(
                    user_id=user_id, source_id=source_id, logical_path=path_of(**kwargs)
                )

        return run

    return decorate


def _paperless_path(*, source_id: str, external_document_id: str, **_) -> str:
    return f"paperless://{source_id}/documents/{external_document_id}"


def _attachment_path(*, source_id: str, signal_id: str, part_index: int, **_) -> str:
    return f"email-attachment://{source_id}/{signal_id}/{part_index}"


@_for_a_live_source(_paperless_path)
def ingest_external_document(
    *,
    user_id: str,
    source_id: str,
    external_kind: str,
    external_document_id: str,
    content: str,
    poll_watermark: str | None,
    stored_source_poll_cursor: str | None,
    title: str = "",
) -> IngestResult:
    """Ingest OCR text from an external REST source (paperless-ngx v0.1).

    ``poll_watermark`` is the paperless ``added`` ISO timestamp for this row, or
    ``None`` to leave ``sources.poll_cursor`` where it is (a restored document).
    ``stored_source_poll_cursor`` is the current ``sources.poll_cursor`` watermark
    (``None`` when unset). Documents with ``poll_watermark`` strictly before the
    stored cursor are skipped (clock-skew guard).
    """
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("ingest_external_document: user_id is required")
    logical_path = _paperless_path(source_id=source_id, external_document_id=external_document_id)
    norm = unicodedata.normalize("NFC", content)
    new_hash = hashlib.sha256(norm.encode("utf-8")).hexdigest()

    if stored_source_poll_cursor and poll_watermark < stored_source_poll_cursor:
        _log.warning(
            "external_ingest_skew_skip logical_path=%s poll_watermark=%r stored=%r",
            logical_path,
            poll_watermark,
            stored_source_poll_cursor,
        )
        return IngestResult(file_path=logical_path, chunk_count=0, skipped=True)

    meta = config.get_metadata_store()
    # SCOPE-EXEMPT: ``external_documents`` is per-user ingest bookkeeping
    # (same isolation model as ``file_index``); ``user_id`` is always the
    # ``sources`` row owner passed in by the poller.
    existing = meta.fetch_one(
        (
            "SELECT content_hash, chunk_count FROM external_documents "
            "WHERE user_id = %s AND source_id = %s::uuid AND external_kind = %s "
            "AND external_id = %s"
        ),
        (user_id, source_id, external_kind, external_document_id),
    )
    if existing and existing.get("content_hash") == new_hash:
        _log.info("Skipping unchanged external document: %s", logical_path)
        with meta.transaction():
            meta.execute(
                (
                    "UPDATE sources SET poll_cursor = %s WHERE id = %s::uuid "
                    "AND (poll_cursor IS NULL OR poll_cursor < %s)"
                ),
                (poll_watermark, source_id, poll_watermark),
            )
        return IngestResult(
            file_path=logical_path,
            chunk_count=0,
            skipped=True,
            advance_external_poll_cursor=True,
        )

    old_chunk_count = int(existing["chunk_count"]) if existing else 0

    def _point_id(i: int) -> str:
        return external_document_chunk_point_id(
            user_id, source_id, external_kind, external_document_id, i
        )

    library = meta.fetch_one(
        "SELECT id FROM file_index "
        # SCOPE-EXEMPT: the owner's own private row.
        "WHERE user_id = %s AND file_path = %s AND scope = 'personal'",
        (user_id, logical_path),
    )
    library_id = document_id = library["id"] if library else None

    def _still_ours() -> bool:
        return library_id is None or not _row_deleted(library_id)

    def _prune(written: set[int]) -> None:
        if _still_ours():
            _prune_document_vectors_for_path(
                user_id=user_id,
                file_path=logical_path,
                written=written,
                chunk_count_fallback=old_chunk_count,
                point_id_for_chunk=_point_id,
            )

    try:
        chunks = chunk_elements(
            elements_from_text(content), resolve_token_counter(config.get_embedder())
        )
        if not chunks:
            # Same no-index-row partial ingest contract as ingest_file (block_ingest).
            if _still_ours():
                _delete_document_vectors_for_path(
                    user_id=user_id,
                    file_path=logical_path,
                    chunk_count_fallback=old_chunk_count,
                    point_id_for_chunk=_point_id,
                )
            removed = _drop_names_of_emptied(user_id, logical_path)
            _log.info("No chunks for external document %s", logical_path)
            with meta.transaction():
                if existing:
                    # SCOPE-EXEMPT: same table contract as the SELECT above.
                    meta.execute(
                        (
                            "UPDATE external_documents SET chunk_count = 0, "
                            "content_hash = %s, logical_path = %s, updated_at = NOW() "
                            "WHERE user_id = %s AND source_id = %s::uuid AND external_kind = %s "
                            "AND external_id = %s"
                        ),
                        (
                            new_hash,
                            logical_path,
                            user_id,
                            source_id,
                            external_kind,
                            external_document_id,
                        ),
                    )
                meta.execute(
                    (
                        "UPDATE sources SET poll_cursor = %s WHERE id = %s::uuid "
                        "AND (poll_cursor IS NULL OR poll_cursor < %s)"
                    ),
                    (poll_watermark, source_id, poll_watermark),
                )
            return IngestResult(
                file_path=logical_path,
                chunk_count=0,
                skipped=not existing,
                advance_external_poll_cursor=True,
                removed_document_entity_ids=removed,
            )

        chunk_count_written, drops_blocked_high = _ingest_chunked_text(
            user_id=user_id,
            logical_path=logical_path,
            file_type=".paperless",
            chunks=chunks,
            point_id_for_chunk=_point_id,
            prune_stale=_prune,
        )

        has_row = existing is not None

        if drops_blocked_high > 0:
            # A first read gets a row too, so that removing the source finds its points.
            # The empty hash makes the next poll read it again.
            # SCOPE-EXEMPT: same table contract as the SELECT above.
            meta.execute(
                (
                    "INSERT INTO external_documents "
                    "(user_id, source_id, external_kind, external_id, "
                    "content_hash, chunk_count, logical_path) "
                    "VALUES (%s, %s::uuid, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (user_id, source_id, external_kind, external_id) DO UPDATE SET "
                    "chunk_count = EXCLUDED.chunk_count, "
                    "logical_path = EXCLUDED.logical_path, "
                    "updated_at = NOW()"
                ),
                (
                    user_id,
                    source_id,
                    external_kind,
                    external_document_id,
                    "",
                    chunk_count_written,
                    logical_path,
                ),
            )
            if has_row:
                _log.warning(
                    "external_ingest_blocked_high_no_hash_advance logical_path=%s drops=%s",
                    logical_path,
                    drops_blocked_high,
                )
            else:
                _log.warning(
                    "external_ingest_blocked_high_new_row logical_path=%s",
                    logical_path,
                )
            removed = _emit_document_ingested_and_entities(
                logical_path=logical_path,
                chunk_count_written=chunk_count_written,
                user_id=user_id,
                text=content,
                ingestion_source_kind="external",
            )
            return IngestResult(
                file_path=logical_path,
                chunk_count=chunk_count_written,
                advance_external_poll_cursor=False,
                removed_document_entity_ids=removed,
            )

        with meta.transaction():
            # First, and the row locked: a deletion locks file_index before
            # external_documents, so the other order can deadlock.
            gone = library_id is not None and not meta.fetch_one(
                # SCOPE-EXEMPT: the owner's own row, named by the id read above.
                "SELECT 1 AS x FROM file_index WHERE id = %s FOR UPDATE",
                (library_id,),
            )
            if not gone:  # deleted meanwhile: only the cursor moves
                meta.execute(
                    (
                        "INSERT INTO external_documents "
                        "(user_id, source_id, external_kind, external_id, "
                        "content_hash, chunk_count, logical_path) "
                        "VALUES (%s, %s::uuid, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (user_id, source_id, external_kind, external_id) "
                        "DO UPDATE SET "
                        "content_hash = EXCLUDED.content_hash, "
                        "chunk_count = EXCLUDED.chunk_count, "
                        "logical_path = EXCLUDED.logical_path, "
                        "updated_at = NOW()"
                    ),
                    (
                        user_id,
                        source_id,
                        external_kind,
                        external_document_id,
                        new_hash,
                        chunk_count_written,
                        logical_path,
                    ),
                )
                # LUM-724: INSIDE the transaction, with the ledger row and the cursor.
                # Outside it, a failure between the two commits an advanced poll_cursor
                # with no `file_index` row — the document is never re-polled, so it is
                # invisible in the library FOREVER with no path to repair short of the
                # backfill script. `strict=True` so the whole transaction rolls back.
                from services import external_document_index as ext_index

                is_mail = external_kind == "email"
                fallback = (
                    "(no subject)" if is_mail else f"Paperless document {external_document_id}"
                )
                record_id = ext_index.record(
                    user_id=user_id,
                    logical_path=logical_path,
                    file_hash=new_hash,
                    # A subject has no extension, whatever dots it holds.
                    file_type="" if is_mail else ext_index.file_type_for(title),
                    chunk_count=chunk_count_written,
                    # Paperless text IS OCR output, so claiming otherwise would misreport
                    # provenance on a surface that displays it.
                    ocr_used=True,
                    display_name=(title or "").strip() or fallback,
                    strict=True,
                )
            meta.execute(
                (
                    "UPDATE sources SET poll_cursor = %s WHERE id = %s::uuid "
                    "AND (poll_cursor IS NULL OR poll_cursor < %s)"
                ),
                (poll_watermark, source_id, poll_watermark),
            )
        if gone:
            return IngestResult(
                file_path=logical_path,
                chunk_count=0,
                skipped=True,
                advance_external_poll_cursor=True,
            )
        document_id = record_id  # only once committed

        _log.info(
            "Ingested external %s: %d chunks (blocked_high_skips=%d)",
            logical_path,
            chunk_count_written,
            drops_blocked_high,
        )
        removed = _emit_document_ingested_and_entities(
            logical_path=logical_path,
            chunk_count_written=chunk_count_written,
            user_id=user_id,
            text=content,
            ingestion_source_kind="external",
        )
        return IngestResult(
            file_path=logical_path,
            chunk_count=chunk_count_written,
            advance_external_poll_cursor=True,
            removed_document_entity_ids=removed,
        )
    finally:
        if document_id is not None:
            from services import document_purge

            document_purge.finish_if_deleted(
                user_id=user_id, document_id=document_id, logical_path=logical_path
            )


@_for_a_live_source(_attachment_path)
def ingest_email_attachment(
    *,
    user_id: str,
    source_id: str,
    signal_id: str,
    part_index: int,
    filename: str,
    content: str,
    prior_chunk_count: int = 0,
) -> IngestResult:
    """File an email attachment's extracted text into the document library (LUM-702).

    A **sibling** of :func:`ingest_external_document`, not a mode of it, and the
    difference is the whole reason this function exists: the paperless path writes
    ``sources.poll_cursor`` in three places, and for an IMAP source that column is
    the mailbox's UID watermark (``"100:5"``). Its guard is a *string* comparison —
    ``'100:5' < '2026-07-25T10:00:00Z'`` is ``True`` — so the guard does not
    protect, it **permits** the overwrite. Calling the paperless ingest for a
    mailbox would replace that mailbox's UID watermark with a timestamp, and the
    next poll would either fail to parse it or re-ingest the entire mailbox. The
    symptom would surface in ``feed_monitor``, hours later, in a component this
    feature never touches.

    A ``skip_cursor=True`` flag on the shared function would have been one wrong
    call site away from that outage, and the wrong call site is the *natural* one.
    So: **this function never writes ``sources.poll_cursor``, takes no
    ``poll_watermark``, and never sets ``advance_external_poll_cursor``.**
    ``test_ingest_email_attachment_never_writes_sources_poll_cursor`` is the
    structural guard, mutation-checked — "we remembered not to" is not a guarantee
    when the sibling twenty lines up does the opposite.

    ``prior_chunk_count`` is the ledger row's recorded ``chunk_count`` when this
    part has been filed before, and ``0`` when it has not — the fallback for
    clearing legacy deterministic point ids. The ledger itself is written by the
    caller (``services.email_attachment_ingest``), which owns the verdict; this
    function owns only the vectors.
    """
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("ingest_email_attachment: user_id is required")

    logical_path = _attachment_path(source_id=source_id, signal_id=signal_id, part_index=part_index)

    def _point_id(i: int) -> str:
        return email_attachment_chunk_point_id(user_id, signal_id, part_index, i)

    # Re-ingest replaces rather than accumulates. Deterministic ids mean the
    # upsert overwrites; the prune after the last upsert (LUM-972) removes the
    # path's other points, including sparse indices the id loop cannot reach.
    chunks = chunk_elements(
        elements_from_text(content), resolve_token_counter(config.get_embedder())
    )
    if not chunks:
        _delete_document_vectors_for_path(
            user_id=user_id,
            file_path=logical_path,
            chunk_count_fallback=prior_chunk_count,
            point_id_for_chunk=_point_id,
        )
        _drop_names_of_emptied(user_id, logical_path)
        _log.info("email_attachment_ingest_no_chunks logical_path=%s", logical_path)
        return IngestResult(file_path=logical_path, chunk_count=0, skipped=True)

    chunk_count_written, drops_blocked_high = _ingest_chunked_text(
        user_id=user_id,
        logical_path=logical_path,
        # Dotted, lowercased — the same convention ``get_extractors()`` is keyed
        # on and ``ingest_file`` records, so a filed attachment is not a special
        # case to anything reading ``file_type`` downstream.
        file_type=(Path(filename).suffix.lower() or ".bin"),
        chunks=chunks,
        point_id_for_chunk=_point_id,
        prune_stale=lambda written: _prune_document_vectors_for_path(
            user_id=user_id,
            file_path=logical_path,
            written=written,
            chunk_count_fallback=prior_chunk_count,
            point_id_for_chunk=_point_id,
        ),
    )

    _log.info(
        "email_attachment_ingest logical_path=%s chunks=%d blocked_high_skips=%d",
        logical_path,
        chunk_count_written,
        drops_blocked_high,
    )
    removed = _emit_document_ingested_and_entities(
        logical_path=logical_path,
        chunk_count_written=chunk_count_written,
        user_id=user_id,
        text=content,
        ingestion_source_kind="external",
    )
    # LUM-724: on the success path only. This runs after `_file_one`'s
    # duplicate-race branches have resolved in the caller, so a lost race cannot
    # orphan a library row. Not `strict`: there is no cursor to advance here, so
    # a failed write leaves the document searchable-but-unlisted — the
    # pre-LUM-724 status quo, repairable by the backfill script.
    from services import external_document_index as ext_index

    ext_index.record(
        user_id=user_id,
        logical_path=logical_path,
        file_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        file_type=ext_index.file_type_for(filename),
        chunk_count=chunk_count_written,
        # The filename the user saw in their mail client — never the part index,
        # which is what `Path(logical_path).name` would have produced.
        display_name=filename,
    )
    return IngestResult(
        file_path=logical_path,
        chunk_count=chunk_count_written,
        removed_document_entity_ids=removed,
    )


class _PerformanceGuard:
    """Rate limiting and CPU monitoring for bulk ingest."""

    _RATE_LIMIT_PER_MIN = 10
    _CPU_THRESHOLD = 80.0
    _CPU_SUSTAIN_SECS = 30
    _CPU_PAUSE_SECS = 300

    def __init__(self):
        self._timestamps: list[float] = []
        self._cpu_high_since: float | None = None

    def wait_if_needed(self):
        self._enforce_rate_limit()
        self._check_cpu()

    def _enforce_rate_limit(self):
        now = time.monotonic()
        self._timestamps = [t for t in self._timestamps if now - t < 60]
        if len(self._timestamps) >= self._RATE_LIMIT_PER_MIN:
            sleep_for = 60.0 - (now - self._timestamps[0])
            if sleep_for > 0:
                _log.info(
                    "Rate limit: pausing %.1fs (%d files in last minute)",
                    sleep_for,
                    len(self._timestamps),
                )
                time.sleep(sleep_for)
        self._timestamps.append(time.monotonic())

    def _check_cpu(self):
        cpu = psutil.cpu_percent(interval=0.5)
        if cpu > self._CPU_THRESHOLD:
            if self._cpu_high_since is None:
                self._cpu_high_since = time.monotonic()
            elif time.monotonic() - self._cpu_high_since > self._CPU_SUSTAIN_SECS:
                _log.warning(
                    "CPU > %.0f%% for %ds, pausing ingest for %ds",
                    self._CPU_THRESHOLD,
                    self._CPU_SUSTAIN_SECS,
                    self._CPU_PAUSE_SECS,
                )
                time.sleep(self._CPU_PAUSE_SECS)
                self._cpu_high_since = None
        else:
            self._cpu_high_since = None


_INBOX_IGNORE_SUFFIXES = (".tmp", ".part", ".crdownload")
_inbox_poll_last_scan: str = "never"
_inbox_containment_violations: int = 0

_observer: Observer | None = None
_ingest_paths_observer: Observer | None = None
_ingest_paths_scheduled_roots: int = 0
_initial_ingest_scan_enqueued: bool = False
_INBOX_POLL_JOB_ID = "inbox_poll"


def _should_ignore_inbox_basename(name: str) -> bool:
    if name.startswith("."):
        return True
    lower = name.lower()
    return any(lower.endswith(sfx) for sfx in _INBOX_IGNORE_SUFFIXES)


# Counts transient failures (Ollama/Qdrant down) seen by ``_ingest_file_safe``, so a
# re-reading scan can tell them from files it skipped for other reasons (too large,
# vanished, outside the root). Read as a before/after delta by ``ingest_folder``.
_transient_ingest_failures = 0


def _is_transient_ingest_error(exc: BaseException) -> bool:
    # LUM-972: OllamaEmbedder.embed_batch raises httpx errors when Ollama is slow
    # or restarting (TimeoutException, ConnectError, ReadError are TransportErrors).
    if isinstance(exc, (ConnectionError, TimeoutError, httpx.TransportError)):
        return True
    if isinstance(exc, OSError) and exc.errno in (
        errno.ECONNREFUSED,
        errno.ETIMEDOUT,
        errno.EHOSTUNREACH,
        errno.ENETUNREACH,
        errno.ECONNRESET,
        errno.ENETDOWN,
    ):
        return True
    return False


def services_answer() -> bool:
    """Whether Postgres, Qdrant and Ollama all answer."""
    try:
        return bool(
            config.get_metadata_store().ping()
            and config.get_vector_store().ping()
            and config.get_embedder().ping()
        )
    except Exception:  # noqa: BLE001
        return False


def remember_read_state(document_id: int, file_hash: str, path: str, st: tuple[int, int]) -> bool:
    """Store the file's time and size from before a read, if the document has all of it.

    ``False`` when the file's content is not what the document holds: it was blocked or
    partly unreadable, or the file changed meanwhile.
    """
    if _file_hash(path) != file_hash:
        return False
    now = os.stat(path)
    if (now.st_mtime_ns, now.st_size) != st:
        return False  # changed since: the hash says nothing about the old time and size
    config.get_metadata_store().execute(
        "UPDATE file_index SET source_mtime_ns = %s, source_size = %s "
        # SCOPE-EXEMPT: the owner's own source row, named by id.
        "WHERE id = %s AND file_hash = %s",
        (st[0], st[1], document_id, file_hash),
    )
    return True


def wait_for_stable_file(path: Path, *, budget_ms: int, poll_ms: int = 100) -> bool:
    """Return True when two consecutive (size, mtime_ns) samples match within budget."""
    deadline = time.monotonic() + (budget_ms / 1000.0)
    prev: tuple[int, int] | None = None
    while time.monotonic() < deadline:
        try:
            st = path.stat()
        except FileNotFoundError:
            return False
        sample = (st.st_size, st.st_mtime_ns)
        if prev is not None and sample == prev:
            return True
        prev = sample
        time.sleep(poll_ms / 1000.0)
    return False


def _validate_inbox_containment(resolved: Path) -> bool:
    from services.path_containment import _resolved_path_under_root

    global _inbox_containment_violations
    inbox_root = config.get_inbox_path().resolve(strict=False)
    if _resolved_path_under_root(resolved, inbox_root):
        return True
    _log.error(
        "Inbox path containment violation: %s is not under %s",
        resolved,
        inbox_root,
    )
    _inbox_containment_violations += 1
    return False


def _truncate_text(value: str, max_bytes: int) -> str:
    encoded = value.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return value
    trimmed = encoded[: max_bytes - 3].decode("utf-8", errors="ignore")
    return trimmed + "…"


def _quarantine_inbox_file(
    src: Path,
    *,
    user_id: str,
    source: str,
    reason: str,
    exc: BaseException | None = None,
) -> None:
    safe_basename = src.name
    if "/" in safe_basename or "\\" in safe_basename:
        _log.error("Quarantine rejected unsafe basename: %r", safe_basename)
        return

    quarantine_dir = config.get_quarantine_path()
    try:
        quarantine_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc_mk:
        _log.error("Cannot create quarantine directory %s: %s", quarantine_dir, exc_mk)
        return

    ts_ns = time.time_ns()
    dest_name = f"{ts_ns}-{safe_basename}"
    dest = quarantine_dir / dest_name
    sidecar_final = quarantine_dir / f"{dest_name}.error.json"
    sidecar_tmp = src.parent / f"{safe_basename}.error.json.tmp"

    tb_summary = ""
    if exc is not None:
        tb_summary = _truncate_text(
            "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
            2048,
        )

    sidecar = {
        "error": _truncate_text(reason, 512),
        "traceback_summary": tb_summary,
        "ext": src.suffix.lower(),
        "size_bytes": src.stat().st_size if src.exists() else 0,
        "user_id": user_id,
        "ts": datetime.now(timezone.utc).isoformat(),
        "source": source,
    }
    moved = False
    try:
        sidecar_tmp.write_text(json.dumps(sidecar, indent=2), encoding="utf-8")
        if src.exists():
            shutil.move(str(src), str(dest))
            moved = True
        sidecar_tmp.rename(sidecar_final)
        _log.warning("Quarantined inbox file %s → %s (%s)", src, dest, reason)
    except OSError as move_exc:
        _log.error("Quarantine move failed for %s: %s — file left in inbox", src, move_exc)
        if sidecar_tmp.exists():
            try:
                sidecar_tmp.unlink()
            except OSError:
                pass
    if moved:
        unread_files.forget(user_id, str(src))
        unread_files.note(user_id, str(dest), "unreadable")


_IngestSafeSource = Literal["watcher", "poll", "folder"]


def _ingest_file_safe(
    path: str | Path,
    *,
    user_id: str,
    containment_root: Path,
    source: _IngestSafeSource,
    reread_older: bool = False,
    count_tokens: TokenCounter | None = None,
    known_id: int | None = None,
) -> IngestResult | None:
    """Containment, size guard, stability wait, then ``ingest_file``.

    Quarantine is for the inbox sources (``watcher``, ``poll``) only, and only for a file
    that keeps failing while the services answer (``inbox_look.failed_too_often``). A library
    folder (``source == "folder"``) holds the household's own files: a failed read
    is logged and re-raised (``ingest_folder`` counts it) and the file stays where
    it is, to be retried by the next Rescan (LUM-972).
    """
    from services.path_containment import _resolved_path_under_root

    resolved = Path(path).resolve(strict=False)
    if not resolved.exists():
        _log.debug("_ingest_file_safe: path gone before ingest: %s", resolved)
        return None

    root = containment_root.expanduser().resolve(strict=False)
    if not _resolved_path_under_root(resolved, root):
        inbox_root = config.get_inbox_path().resolve(strict=False)
        if root == inbox_root:
            _validate_inbox_containment(resolved)
        else:
            _log.error(
                "Folder ingest path containment violation: %s is not under %s",
                resolved,
                root,
            )
        return None

    try:
        size = resolved.stat().st_size
    except OSError:
        _log.debug("_ingest_file_safe: cannot stat %s", resolved)
        return None

    max_bytes = config.get_inbox_max_file_bytes()
    if size > max_bytes:
        _log.warning(
            "Skipping oversized file %s (%d bytes > %d)",
            resolved,
            size,
            max_bytes,
        )
        if resolved.suffix.lower() in config.get_extractors():
            unread_files.note(user_id, str(resolved), "too_large")
        return None

    budget_ms = config.get_inbox_stability_delay_ms()
    if not wait_for_stable_file(resolved, budget_ms=budget_ms):
        _log.warning("File not stable after %dms: %s", budget_ms, resolved)
        return None
    try:
        st = resolved.stat()
    except OSError:
        return None
    if st.st_size > max_bytes:  # it grew during the wait
        _log.warning("Skipping oversized file %s (%d bytes > %d)", resolved, st.st_size, max_bytes)
        return None
    state = (st.st_mtime_ns, st.st_size)

    try:
        return ingest_file(
            str(resolved),
            user_id=user_id,
            reread_older=reread_older,
            count_tokens=count_tokens,
            known_id=known_id,
        )
    except Exception as exc:
        transient = _is_transient_ingest_error(exc)
        if transient:
            global _transient_ingest_failures
            _transient_ingest_failures += 1
            _log.error(
                "Transient ingest failure for %s (%s) — leaving file in place",
                resolved,
                type(exc).__name__,
            )
        if source == "folder":
            if transient:
                return None
            _log.exception("ingest_folder_file_failed path=%s err=%s", resolved, type(exc).__name__)
            raise
        from services import inbox_look

        if not inbox_look.failed_too_often(str(resolved), state, exc):
            if not transient:
                _log.warning(
                    "Inbox file not read, will be tried again: %s (%s)",
                    resolved,
                    type(exc).__name__,
                    exc_info=True,
                )
            return None
        _log.error("Inbox file failed repeatedly: %s", resolved, exc_info=exc)
        _quarantine_inbox_file(
            resolved,
            user_id=user_id,
            source=source,
            reason=f"{type(exc).__name__}: {exc}",
            exc=exc,
        )
        return None


def enqueue_inbox_file(
    path: str | Path,
    *,
    user_id: str,
    source: Literal["watcher", "poll"],
) -> None:
    """Single seam from the watcher into the inbox read (LUM-330)."""
    from services import inbox_look

    inbox_look.read(path, user_id=user_id, source=source)


def watcher_status() -> dict[str, str]:
    """Public liveness subset for ``GET /healthz`` (no absolute paths)."""
    mode = config.get_inbox_mode()
    try:
        owner = config.get_inbox_owner_user_id()
        ingest_owner = config.get_ingest_paths_owner_user_id()
    except Exception:  # an owner of ``default`` is looked up in Postgres (LUM-31)
        # Liveness must not depend on the database: report trouble, do not fail.
        _log.warning("watcher status: the owner of new files could not be looked up")
        return {
            "inbox_mode": mode,
            "inbox_watcher": "degraded",
            "ingest_paths_watch": "degraded",
            "ingest_paths_watch_roots": str(_ingest_paths_scheduled_roots),
        }
    inbox_path = config.get_inbox_path()
    status: dict[str, str] = {
        "inbox_mode": mode,
        "inbox_watcher": "disabled",
        "ingest_paths_watch": "off",
        "ingest_paths_watch_roots": "0",
    }
    if mode == "poll":
        status["inbox_poll_last_scan"] = _inbox_poll_last_scan
    if not owner or mode == "off":
        pass
    elif not inbox_path.exists():
        status["inbox_watcher"] = "degraded"
    elif mode == "event":
        if _observer is not None and _observer.is_alive():
            status["inbox_watcher"] = "ok"
        else:
            status["inbox_watcher"] = "degraded"
    elif mode == "poll":
        try:
            job = config.get_scheduler().get_job(_INBOX_POLL_JOB_ID)
            status["inbox_watcher"] = "ok" if job is not None else "degraded"
        except Exception:
            status["inbox_watcher"] = "degraded"

    from services import family_folder

    if family_folder.is_decided():
        from services import family_watch

        status["ingest_paths_watch"] = family_watch.state()
        status["ingest_paths_watch_roots"] = str(family_watch.watched_folders())
        return status
    ingest_watch_mode = config.get_ingest_paths_watch_mode()
    status["ingest_paths_watch_roots"] = str(_ingest_paths_scheduled_roots)
    if not ingest_owner or ingest_watch_mode == "off":
        status["ingest_paths_watch"] = "off"
    elif ingest_watch_mode == "event":
        existing_roots = sum(1 for p in config.get_effective_ingest_paths() if Path(p).is_dir())
        if existing_roots == 0:
            status["ingest_paths_watch"] = "degraded"
        elif (
            _ingest_paths_observer is not None
            and _ingest_paths_observer.is_alive()
            and _ingest_paths_scheduled_roots > 0
        ):
            status["ingest_paths_watch"] = "ok"
        else:
            status["ingest_paths_watch"] = "degraded"
    return status


def inbox_operator_status() -> dict[str, str]:
    """Auth-gated superset including resolved ``inbox_path``."""
    out = dict(watcher_status())
    out["inbox_path"] = str(config.get_inbox_path().resolve(strict=False))
    return out


def _run_inbox_poll() -> None:
    global _inbox_poll_last_scan
    from services import inbox_look

    try:
        inbox_look.look()
    except Exception:  # noqa: BLE001 - the next look tries again
        _log.warning("inbox_poll: the look failed", exc_info=True)
        return
    _inbox_poll_last_scan = datetime.now(timezone.utc).isoformat()


def schedule_inbox_poll() -> None:
    """Register the APScheduler job that looks through the inbox (``event`` and ``poll``)."""
    mode = config.get_inbox_mode()
    if mode == "off":
        return
    if not config.get_inbox_owner_user_id():
        _log.warning("INBOX_OWNER_USER_ID unset — inbox poll job not scheduled")
        return
    scheduler = config.get_scheduler()
    if not scheduler.running:
        _log.info("inbox_poll: scheduler not running yet, skipping")
        return
    from services import inbox_look

    interval = config.get_inbox_poll_interval_s() if mode == "poll" else inbox_look.LOOK_INTERVAL_S
    scheduler.add_job(
        _run_inbox_poll,
        trigger="interval",
        seconds=interval,
        id=_INBOX_POLL_JOB_ID,
        name="Inbox filesystem poll",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc),
    )
    _log.info("Scheduled inbox poll job every %ds", interval)


def unschedule_inbox_poll() -> None:
    try:
        job = config.get_scheduler().get_job(_INBOX_POLL_JOB_ID)
        if job is not None:
            job.remove()
            _log.info("inbox_poll job removed")
    except Exception as exc:
        _log.warning("inbox_poll unschedule error: %s", exc)


class _InboxHandler(FileSystemEventHandler):
    """Watches the inbox, so that a file is read sooner than at the next look."""

    def __init__(self, owner_user_id: str) -> None:
        super().__init__()
        if not isinstance(owner_user_id, str) or not owner_user_id:
            raise TypeError("_InboxHandler: owner_user_id is required (set INBOX_OWNER_USER_ID)")
        self._owner_user_id = owner_user_id

    def _handle_path(self, path: str, *, arrived: bool = True) -> None:
        from services import inbox_look

        # An exception would end the watcher's thread until the next restart.
        try:
            if _should_ignore_inbox_basename(Path(path).name):
                return
            ext = Path(path).suffix.lower()
            if ext not in config.get_extractors():
                return
            _log.info("Watcher detected file: %s (owner=%s)", path, self._owner_user_id)
            if arrived:
                inbox_look.dropped(path)
            enqueue_inbox_file(path, user_id=self._owner_user_id, source="watcher")
        except Exception:  # noqa: BLE001 - the next look tries again
            _log.warning("Watcher could not handle %s", path, exc_info=True)

    def on_created(self, event):
        if event.is_directory:
            return
        self._handle_path(event.src_path)

    def on_closed(self, event):
        if event.is_directory:
            return
        self._handle_path(event.src_path, arrived=False)

    def on_moved(self, event):
        if event.is_directory:
            return
        dest = getattr(event, "dest_path", None)
        if not dest:
            return
        self._handle_path(dest)


def start_watcher(*, inbox_path: str | None = None) -> None:
    """Start filesystem observer for ``event`` inbox mode."""
    global _observer
    mode = config.get_inbox_mode()
    if mode != "event":
        return

    resolved = str(inbox_path if inbox_path is not None else config.get_inbox_path())
    if not os.path.isdir(resolved):
        _log.warning("Inbox path %s does not exist, watcher not started", resolved)
        return

    owner = config.get_inbox_owner_user_id()
    if not owner:
        _log.warning(
            "INBOX_OWNER_USER_ID is not set — inbox watcher will NOT start. "
            "Set it to the user_id that owns files dropped into %s.",
            resolved,
        )
        return

    _observer = Observer()
    _observer.schedule(_InboxHandler(owner_user_id=owner), resolved, recursive=True)
    _observer.daemon = True
    _observer.start()
    _log.info("Filesystem watcher started on %s (owner_user_id=%s)", resolved, owner)


def stop_watcher() -> None:
    """Stop the filesystem watcher. Call during shutdown."""
    global _observer
    if _observer is not None:
        _observer.stop()
        _observer.join(timeout=5)
        _observer = None
        _log.info("Filesystem watcher stopped")


def enqueue_ingest_watch_file(
    path: str | Path,
    *,
    user_id: str,
) -> None:
    """Stable-file gate then batch ``ingest_watch_file`` (LUM-397 ingest paths)."""
    resolved = Path(path).resolve(strict=False)
    if not resolved.is_file():
        _log.debug("enqueue_ingest_watch_file: not a file: %s", resolved)
        return

    budget_ms = config.get_inbox_stability_delay_ms()
    if not wait_for_stable_file(resolved, budget_ms=budget_ms):
        _log.warning("Ingest path file not stable after %dms: %s", budget_ms, resolved)
        return

    from services.batch_queue import enqueue

    from services import batch_handlers as _batch_handlers_registered  # noqa: F401

    enqueue(
        user_id=user_id,
        kind="ingest_watch_file",
        payload={"path": str(resolved)},
    )


class _IngestPathHandler(FileSystemEventHandler):
    """Watches one ingest root; routes stable files through ``enqueue_ingest_watch_file``."""

    def __init__(self, owner_user_id: str, root: Path) -> None:
        super().__init__()
        if not isinstance(owner_user_id, str) or not owner_user_id:
            raise TypeError(
                "_IngestPathHandler: owner_user_id is required (set INGEST_PATHS_OWNER_USER_ID)"
            )
        self._owner_user_id = owner_user_id
        self._root = root.expanduser().resolve(strict=False)

    def _handle_path(self, path: str) -> None:
        try:
            from services.path_containment import _resolved_path_under_root

            if _should_ignore_inbox_basename(Path(path).name):
                return
            ext = Path(path).suffix.lower()
            if ext not in config.get_extractors():
                return
            resolved = Path(path).resolve(strict=False)
            if not _resolved_path_under_root(resolved, self._root):
                _log.error(
                    "Ingest path containment violation: %s is not under %s",
                    resolved,
                    self._root,
                )
                return
            _log.info(
                "Ingest path watcher detected file: %s (owner=%s)",
                resolved,
                self._owner_user_id,
            )
            enqueue_ingest_watch_file(resolved, user_id=self._owner_user_id)
        except Exception:  # noqa: BLE001 - an exception would end the watcher's thread
            _log.warning("library watcher: a file was not handled", exc_info=True)

    def on_created(self, event):
        if event.is_directory:
            return
        self._handle_path(event.src_path)

    def on_closed(self, event):
        self.on_created(event)

    def on_moved(self, event):
        if event.is_directory:
            return
        dest = getattr(event, "dest_path", None)
        if not dest:
            return
        self._handle_path(dest)


def start_ingest_path_watchers() -> None:
    """Start per-root ingest path observers and enqueue initial folder scans."""
    global _ingest_paths_observer, _ingest_paths_scheduled_roots

    from services import family_folder

    if family_folder.is_decided():  # LUM-891: the mirror watches the library folders
        from services import family_watch

        family_watch.start()
        return
    if not config.get_ingest_paths_watch_enabled():
        return
    if config.get_ingest_paths_watch_mode() != "event":
        return

    owner = config.get_ingest_paths_owner_user_id()
    if not owner:
        _log.warning(
            "INGEST_PATHS_OWNER_USER_ID / INBOX_OWNER_USER_ID unset — "
            "ingest path watchers not started"
        )
        return

    roots = config.get_effective_ingest_paths()
    scheduled = 0
    _ingest_paths_observer = Observer()
    for root_str in roots:
        root = Path(root_str)
        if not root.is_dir():
            _log.warning("Ingest path %s does not exist, watcher not scheduled", root)
            continue
        resolved = str(root.expanduser().resolve(strict=False))
        _ingest_paths_observer.schedule(
            _IngestPathHandler(owner_user_id=owner, root=root),
            resolved,
            recursive=True,
        )
        scheduled += 1

    _ingest_paths_scheduled_roots = scheduled
    if scheduled == 0:
        _ingest_paths_observer = None
        return

    _ingest_paths_observer.daemon = True
    _ingest_paths_observer.start()
    _log.info(
        "Ingest path watchers started on %d root(s) (owner_user_id=%s)",
        scheduled,
        owner,
    )


@dataclass(frozen=True)
class LibraryRescanResult:
    """Outcome of :func:`enqueue_library_rescan` (resolved root paths)."""

    queued: list[str] = field(default_factory=list)
    already_queued: list[str] = field(default_factory=list)


def _inflight_ingest_folder_paths(owner_user_id: str, *, reread_older: bool = False) -> set[str]:
    """Paths of the owner's ``ingest_folder`` jobs that are pending or running.

    Scoped to the owner: another user's pending (or retrying) job must not make
    a Rescan report the root as already queued.

    When ``reread_older`` is true only jobs that themselves carry the flag count
    (LUM-972): a pending or running start-up scan (no flag) must not swallow a
    re-reading Rescan. A plain scan is not swallowed by a continuation
    (``resume_after``), which has already passed the earlier files. The clause is
    static SQL chosen here, never built from input.
    """
    sql = (
        "SELECT payload->>'path' AS path FROM user_batch_jobs "
        "WHERE kind = 'ingest_folder' AND user_id = %s "
        "AND status IN ('pending','running')"
    )
    if reread_older:
        sql += " AND payload->>'reread_older' = 'true'"
    else:
        sql += " AND payload->>'resume_after' IS NULL"
    rows = config.get_metadata_store().fetch_all(sql, (owner_user_id,))
    return {r["path"] for r in rows if r.get("path")}


def enqueue_library_rescan(
    *, owner_user_id: str, reread_older: bool = False
) -> LibraryRescanResult:
    """Queue one ``ingest_folder`` scan per configured library folder.

    Folders come from :func:`config.get_configured_ingest_paths` (explicit
    configuration only, never the ``$HOME`` fallback). Roots that already have a
    pending or running job for this owner are reported in ``already_queued``.

    ``reread_older`` (LUM-972) makes the scan re-read unchanged files that an older
    ingest pipeline indexed. Only the admin Rescan route sets it; the start-up scan
    never does (no surprise full-library re-embed after an update).

    Coalescing is best-effort, not atomic (check, then insert, no uniqueness
    constraint), so two concurrent Rescans can both enqueue. That is harmless
    because unchanged files are hash-skipped, but nothing may rely on it for
    correctness. Roots are enqueued one by one: a store failure partway leaves
    earlier roots queued, and a retry coalesces them.

    NOTE (LUM-884): with no ``INGEST_PATHS_OWNER_USER_ID``, two different admins
    clicking Rescan index the library twice (once per admin, because
    ``file_index`` is unique per ``(user_id, file_path)``). Set the owner to
    avoid it. Once an admin has decided about the family folder this function is not
    used any more: ``services.family_sync`` keeps one owner per file (LUM-891).
    """
    if not isinstance(owner_user_id, str) or not owner_user_id:
        raise TypeError("enqueue_library_rescan: owner_user_id (keyword-only) is required")

    from services.batch_queue import enqueue
    from services.index_bootstrap import mark_scan_queued

    from services import batch_handlers as _batch_handlers_registered  # noqa: F401

    inflight = _inflight_ingest_folder_paths(owner_user_id, reread_older=reread_older)
    queued: list[str] = []
    already: list[str] = []
    for root_str in config.get_configured_ingest_paths():
        root = Path(root_str)
        if not root.is_dir():
            continue
        resolved = str(Path(root_str).expanduser().resolve(strict=False))
        if resolved in inflight:
            _log.info("Library rescan: %s already has a pending/running scan", resolved)
            already.append(resolved)
            continue
        mark_scan_queued()
        enqueue(
            user_id=owner_user_id,
            kind="ingest_folder",
            payload={"path": resolved, "reread_older": reread_older},
        )
        queued.append(resolved)
    return LibraryRescanResult(queued=queued, already_queued=already)


def enqueue_initial_ingest_scan() -> bool:
    """Enqueue the first bulk folder scan for each configured ingest root.

    Separated from :func:`start_ingest_path_watchers` so the bulk scan can be
    deferred until the embedding model is ready. Embedding every chunk requires
    a live embedder; running the scan against a cold Ollama (model still being
    pulled on a Hub first run) would fail every file and leave the index empty
    with nothing to re-trigger it. Idempotent: only the first successful call
    enqueues, so the startup path and the embedding-readiness retry can both
    invoke it safely.

    Returns ``True`` once the initial scan has been enqueued (now or earlier).
    """
    global _initial_ingest_scan_enqueued
    if _initial_ingest_scan_enqueued:
        return True
    from services import family_folder

    if family_folder.is_decided():
        from services import family_sync

        family_sync.request_sync()
        _initial_ingest_scan_enqueued = True
        return True
    if not config.get_ingest_paths_watch_enabled():
        return False
    owner = config.get_ingest_paths_owner_user_id()
    if not owner:
        return False

    # The start-up scan never re-reads for a pipeline change (LUM-972: no surprise
    # full-library re-embed); only the admin Rescan passes ``reread_older=True``.
    result = enqueue_library_rescan(owner_user_id=owner)
    if result.queued or result.already_queued:
        _initial_ingest_scan_enqueued = True
        _log.info("Initial library scan enqueued for owner_user_id=%s", owner)
    return _initial_ingest_scan_enqueued


def stop_ingest_path_watchers() -> None:
    """Stop watching the library folders. Call during shutdown."""
    from services import family_watch

    family_watch.stop()
    stop_legacy_library_watchers()


def stop_legacy_library_watchers() -> None:
    """Stop the per-file observers used until an admin decides about the family folder."""
    global _ingest_paths_observer, _ingest_paths_scheduled_roots
    global _initial_ingest_scan_enqueued
    _initial_ingest_scan_enqueued = False
    if _ingest_paths_observer is not None:
        _ingest_paths_observer.stop()
        _ingest_paths_observer.join(timeout=5)
        _ingest_paths_observer = None
        _ingest_paths_scheduled_roots = 0
        _log.info("Ingest path watchers stopped")


# A scan stops after this long and queues a continuation, so one job
# never holds the only batch worker past BATCH_QUEUE_STUCK_AFTER_SECONDS (1800 s).
_REREAD_SLICE_S = 300.0


def _supported_files_sorted(root: Path, supported_exts: set[str]) -> list[str]:
    """Relative POSIX paths of the supported files under ``root``, sorted by path parts.

    Hidden directories are skipped. The order is stable, so a continuation job can
    resume after a path by comparing ``PurePosixPath(rel).parts``.
    """
    rels: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for fname in filenames:
            if Path(fname).suffix.lower() in supported_exts:
                rels.append(Path(dirpath, fname).relative_to(root).as_posix())
    rels.sort(key=lambda r: PurePosixPath(r).parts)
    return rels


def ingest_folder(
    folder_path: str,
    *,
    user_id: str,
    reread_older: bool = False,
    resume_after: str | None = None,
) -> IngestStats:
    """Walk ``folder_path`` and ingest every supported file as ``user_id``.

    Phase 3: ``user_id`` is keyword-only and required. Bulk ingest of a
    folder must always declare an owner; "default" is no longer
    accepted.

    LUM-972: ``reread_older`` re-reads files an older pipeline indexed. Every scan
    runs in slices of ``_REREAD_SLICE_S``: after the slice it queues one
    continuation job carrying ``resume_after`` (the last relative path processed)
    and returns; the next slice skips, without hashing, every path sorting at or
    before the cursor. The chain ends when a slice reaches the end of the list.
    The throttle (:class:`_PerformanceGuard`) runs only before a file that follows
    a file that was actually read, so hash-skipped files are free.
    """
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("ingest_folder: user_id (keyword-only) is required")
    root = Path(folder_path).expanduser().resolve(strict=False)
    total = 0
    ingested = 0
    skipped = 0
    errors = 0
    transient_before = _transient_ingest_failures
    extractors = config.get_extractors()
    supported_exts = set(extractors.keys())
    guard = _PerformanceGuard()
    counter = resolve_token_counter(config.get_embedder())

    from services.index_bootstrap import begin_folder_scan
    from services.index_bootstrap import complete_folder_scan
    from services.index_bootstrap import report_folder_scan_progress

    files = _supported_files_sorted(root, supported_exts)
    expected_total = len(files)
    before = 0
    if resume_after:
        cursor = PurePosixPath(resume_after).parts
        todo = [f for f in files if PurePosixPath(f).parts > cursor]
        before = expected_total - len(todo)
    else:
        todo = files
        begin_folder_scan(total_files=expected_total)
    processed = before
    started = time.monotonic()
    last_was_read = False
    # NOTE (LUM-972, known, low): with several library folders a continuation job
    # queues behind the other roots' jobs, so /healthz ``index_scan`` can read
    # "ready" between slices. Recorded; not worth a second status model for it.

    for idx, rel in enumerate(todo):
        fpath = str(root / rel)
        total += 1
        if last_was_read:
            guard.wait_if_needed()
        last_was_read = False
        try:
            result = _ingest_file_safe(
                fpath,
                user_id=user_id,
                containment_root=root,
                source="folder",
                reread_older=reread_older,
                count_tokens=counter,
            )
            if result is None:
                skipped += 1
                # Not read, but extraction (and OCR) may have run before it failed:
                # keep the throttle on for the next file.
                last_was_read = True
            elif result.skipped:
                skipped += 1
            else:
                ingested += 1
                last_was_read = True
                try:
                    from services.projection import reproject_shared_on_reingest

                    reproject_shared_on_reingest(
                        user_id,
                        result.file_path,
                        removed_entity_ids=result.removed_document_entity_ids,
                    )
                except Exception:
                    _log.warning("ingest_folder_reproject_failed path=%s", fpath, exc_info=True)
        except Exception:
            _log.exception("Failed to ingest %s", fpath)
            errors += 1
            last_was_read = True
        processed += 1
        if processed == 1 or processed % 5 == 0 or processed == expected_total:
            report_folder_scan_progress(done=processed, total=expected_total)

        # Every slice has processed at least one file by now, so the chain advances.
        if idx < len(todo) - 1 and time.monotonic() - started > _REREAD_SLICE_S:
            from services.batch_queue import enqueue

            from services import batch_handlers as _batch_handlers_registered  # noqa: F401

            enqueue(
                user_id=user_id,
                kind="ingest_folder",
                payload={"path": str(root), "reread_older": reread_older, "resume_after": rel},
            )
            _log.info(
                "ingest_folder_continues root=%s done=%d after=%s",
                root,
                processed,
                rel,
            )
            return IngestStats(total_files=total, ingested=ingested, skipped=skipped, errors=errors)

    # NOTE (LUM-972, known, low): counts this slice's transient failures only, so a
    # chain whose Ollama outage ended before its last slice logs no warning. Those
    # files still keep ingest_version 1, and the next Rescan re-reads them.
    none_results = _transient_ingest_failures - transient_before
    if reread_older or resume_after:
        _log.info(
            "ingest_folder_reread_done root=%s reread=%d errors=%d transient=%d",
            root,
            ingested,
            errors,
            none_results,
        )
        if none_results:
            _log.warning(
                "ingest_folder_reread_incomplete root=%s transient=%d: Ollama or Qdrant "
                "was unavailable; those files keep their old index and the next Rescan "
                "re-reads them",
                root,
                none_results,
            )

    complete_folder_scan(
        total_files=expected_total,
        ingested=ingested,
        skipped=skipped,
        errors=errors,
    )
    return IngestStats(total_files=total, ingested=ingested, skipped=skipped, errors=errors)
