# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Documents by name and by content, one row per document (LUM-173).

Names come from Postgres (:mod:`services.document_names`), passages from Qdrant
(:func:`services.search.semantic_search`). Every id passes ``visible_filter``, and a passage
with no visible row is dropped. The searched words are never logged by this code (the web
server's access log holds the address, as for every search).

Only what has a Library row is found: a file attached in a chat that was never read (no
text) has none.
"""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Iterable
from dataclasses import replace

from auth import UserContext
from models.api_v1 import DocumentSearchHit
from models.api_v1 import DocumentSearchResponse
from models.api_v1 import TextSpan
from services.chat_search import passage_excerpt
from services.document_names import find_by_name
from services.document_names import name_spans
from services.document_names import name_words
from services.document_scope import CitationKey
from services.document_scope import VisibleDocument
from services.document_scope import resolve_citation_documents
from services.document_scope import visible_documents
from services.document_scope import visible_rows
from services.documents import display_name_for
from services.search import semantic_search
from visibility import _effective_allows_shared

from services import projects

_log = logging.getLogger(__name__)

# One row per document needs more chunks than the limit of rows.
_CHUNKS = 40
_MAX_PARTIAL_NAMES = 2


class DocumentSearchUnavailable(RuntimeError):
    """The metadata store could not be read, so no answer can be trusted."""


def search_documents(
    user: UserContext,
    q: str,
    *,
    limit: int,
    project_id: str | None = None,
    embedder_ready: bool = True,
    passages: int = _CHUNKS,
) -> DocumentSearchResponse:
    """The documents this caller can see that match ``q``, optionally within a project.

    Order: names with every word, then up to two names with some words whole, then content
    matches in the search's order. Content matches come from the best ``passages`` chunks,
    so a higher number reaches further than a higher ``limit`` alone.
    Raises ``projects.ProjectNotFound`` and
    :class:`DocumentSearchUnavailable`.
    """
    words = name_words(q)
    degraded_reason = None if embedder_ready else "embedder_not_ready"
    try:
        # Read once here, not again by every visibility clause below.
        user = replace(user, allows_shared=_effective_allows_shared(user))
        ids = None
        if project_id is not None:
            ids = projects.document_ids(user, project_id)
            if not ids:
                return DocumentSearchResponse(hits=[])
        names = find_by_name(user, words, limit=limit, ids=ids)

        chunks = []
        if embedder_ready:
            paths = None
            if ids is not None:
                paths = sorted({d.file_path for d in visible_documents(user, ids).values()})
            try:
                chunks = semantic_search(
                    q,
                    limit=passages,
                    candidates=passages,
                    user_id=user.user_id,
                    file_paths=paths,
                    name_fallback=False,
                )
            except Exception as exc:  # noqa: BLE001 - names still answer
                # The type only: a message can repeat the searched words.
                _log.warning("document search: content unavailable (%s)", type(exc).__name__)
                degraded_reason = "vector_store_unavailable"
        content, rows = _content_matches(user, chunks, ids)
    except projects.ProjectNotFound:
        raise
    except Exception as exc:
        _log.warning("document search failed (%s)", type(exc).__name__)
        raise DocumentSearchUnavailable() from exc

    by_name = {d.id: d for d in names}
    order = [d.id for d in names if d.all_words]
    order += [d.id for d in names if not d.all_words and d.whole_words][:_MAX_PARTIAL_NAMES]
    order += list(content)
    shown: list[VisibleDocument] = [
        by_name.get(i) or rows[i] for i in list(dict.fromkeys(order))[:limit]
    ]

    try:
        labels = projects.projects_of_documents(user, shown)
    except Exception as exc:  # noqa: BLE001 - a missing label is not a failed search
        _log.warning("document search: project labels unavailable (%s)", type(exc).__name__)
        labels = {}

    hits = []
    for doc in shown:
        name = display_name_for({"display_name": doc.display_name, "file_path": doc.file_path})
        # Composed, as the words are, so that the marks sit on the name that is sent.
        name = unicodedata.normalize("NFC", name)
        matched: list[str] = []
        spans: list[tuple[int, int]] = []
        if doc.id in by_name:
            matched.append("name")
            spans = name_spans(name, words)
        excerpt, marks = "", []
        if doc.id in content:
            matched.append("content")
            try:
                excerpt, marks = passage_excerpt(content[doc.id], words)
            except Exception as exc:  # noqa: BLE001 - the row stands without its line
                _log.warning("document search: excerpt failed (%s)", type(exc).__name__)
        hits.append(
            DocumentSearchHit(
                document_id=doc.id,
                display_name=name,
                file_path=doc.file_path,
                file_type=doc.file_type,
                scope=doc.scope,
                is_owner=doc.owner_user_id == user.user_id,
                indexed_at=doc.updated_at,
                matched_in=matched,
                name_highlights=[TextSpan(start=s, end=e) for s, e in spans],
                excerpt=excerpt,
                highlights=marks,
                projects=labels.get(doc.id, []),
            )
        )
    return DocumentSearchResponse(
        hits=hits, degraded=degraded_reason is not None, reason=degraded_reason
    )


def documents_of(
    user: UserContext, keys: Iterable[CitationKey]
) -> tuple[dict[CitationKey, VisibleDocument], dict[int, VisibleDocument]]:
    """``(chunk key -> the document this caller sees it as; id -> row)``.

    A key is a chunk's ``(file_path, scope, owner)``. Keys with no visible row are absent.
    """
    keys = list(keys)
    found = resolve_citation_documents(user, keys)
    rows = visible_rows(user, found.values())
    out = {}
    for key, document_id in found.items():
        doc = rows.get(document_id)
        if doc is not None and doc.published_from and doc.owner_user_id == user.user_id:
            doc = rows.get(doc.published_from)  # their own shared copy is their document
        if doc is not None:
            out[key] = doc
    return out, rows


def _content_matches(
    user: UserContext, chunks: list, ids: set[int] | None
) -> tuple[dict[int, str], dict[int, VisibleDocument]]:
    """``(document id -> its best passage, in search order; id -> row)`` for ``chunks``."""
    keys = [
        (
            c.file_path,
            str(c.metadata.get("scope") or "personal"),
            str(c.metadata.get("user_id") or ""),
        )
        for c in chunks
    ]
    docs, rows = documents_of(user, keys)
    best: dict[int, str] = {}
    for key, chunk in zip(keys, chunks):
        doc = docs.get(key)
        # ``ids`` again: another member's row can sit at the same path as a project file.
        if doc is None or (ids is not None and doc.id not in ids):
            continue
        best.setdefault(doc.id, chunk.chunk_text)
    return best, rows
