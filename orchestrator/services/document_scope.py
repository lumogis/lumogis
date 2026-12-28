# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Visible ``file_index`` lookups for chat: by id, by citation key (LUM-175, LUM-1015, LUM-1030)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from auth import UserContext
from visibility import visible_filter

import config

CitationKey = tuple[str, str, str]  # (file_path, scope, owner_user_id)


def resolve_citation_documents(
    user: UserContext, keys: Iterable[CitationKey]
) -> dict[CitationKey, int]:
    """(file_path, scope, owner) -> the ``file_index`` id this caller may open (LUM-1015).

    The key is unique: personal rows are unique on ``(user_id, file_path)`` and a shared
    or system projection carries its owner's ``user_id`` and is unique per
    ``(published_from, scope)``. Keys with no visible row are absent. One query; empty
    input returns ``{}`` without one. ``file_path`` alone is not unique across members.
    """
    wanted = {k for k in keys if k[0] and k[2]}
    if not wanted:
        return {}
    clause, params = visible_filter(user)
    rows = config.get_metadata_store().fetch_all(
        "SELECT id, file_path, scope, user_id FROM file_index "
        f"WHERE file_path = ANY(%s) AND {clause}",
        (sorted({k[0] for k in wanted}), *params),
    )
    found: dict[CitationKey, int] = {}
    for row in rows or []:
        key = (str(row["file_path"]), str(row["scope"]), str(row["user_id"]))
        if key not in wanted:
            continue
        rid = int(row["id"])
        if key not in found or rid < found[key]:
            found[key] = rid  # a duplicate key should not exist; keep the lowest id
    return found


@dataclass(frozen=True)
class VisibleDocument:
    """One ``file_index`` row a reader may see (LUM-1030). Add fields; never rename them."""

    id: int
    file_path: str
    scope: str
    owner_user_id: str
    chunk_count: int
    display_name: str | None
    file_type: str
    published_from: int | None = None
    updated_at: datetime | None = None


def whose_label(scope: str, owner_user_id: str | None, reader_id: str) -> str | None:
    """``"yours"`` / ``"household"`` for a document the reader can open, else ``None`` (LUM-1037).

    One rule for the chat stream and every chat read. A personal row of someone else is never
    labelled; the label is the reader's own view and is never stored.
    """
    if scope == "personal":
        return "yours" if owner_user_id == reader_id else None
    if scope in ("shared", "system"):
        return "household"
    return None


def visible_documents(user: UserContext, ids: Iterable[int]) -> dict[int, VisibleDocument]:
    """The ``file_index`` rows among ``ids`` this caller can see, by id. One query.

    Empty input returns ``{}`` without one. An id that does not exist and an id the
    caller may not see are both absent (indistinguishable by design).
    """
    wanted = sorted({int(i) for i in ids if isinstance(i, int) and i > 0})
    if not wanted:
        return {}
    clause, params = visible_filter(user)
    rows = config.get_metadata_store().fetch_all(
        "SELECT id, file_path, scope, user_id, chunk_count, display_name, file_type "
        f"FROM file_index WHERE id = ANY(%s) AND {clause}",
        (wanted, *params),
    )
    return {int(r["id"]): _visible_document(r) for r in rows or []}


def _visible_document(r: dict) -> VisibleDocument:
    return VisibleDocument(
        id=int(r["id"]),
        file_path=str(r["file_path"]),
        scope=str(r["scope"]),
        owner_user_id=str(r["user_id"]),
        chunk_count=int(r["chunk_count"] or 0),
        display_name=r.get("display_name"),
        file_type=str(r.get("file_type") or ""),
        published_from=r.get("published_from"),
        updated_at=r.get("updated_at"),
    )


def visible_rows(user: UserContext, ids: Iterable[int]) -> dict[int, VisibleDocument]:
    """:func:`visible_documents` with ``published_from`` and ``updated_at`` (LUM-173).

    The source row of the caller's own shared copy comes along, so a hit on the copy can be
    shown as their own document. One query; empty input returns ``{}`` without one.
    """
    wanted = sorted({int(i) for i in ids if isinstance(i, int) and i > 0})
    if not wanted:
        return {}
    clause, params = visible_filter(user)
    rows = config.get_metadata_store().fetch_all(
        "SELECT id, file_path, scope, user_id, chunk_count, display_name, file_type, "
        "published_from, updated_at FROM file_index "
        # SCOPE-EXEMPT: the inner read is of the caller's own rows, to find their sources
        "WHERE (id = ANY(%s) OR id IN (SELECT published_from FROM file_index "
        f"WHERE id = ANY(%s) AND user_id = %s)) AND {clause}",
        (wanted, wanted, user.user_id, *params),
    )
    return {int(r["id"]): _visible_document(r) for r in rows or []}


def visible_documents_by_path(
    user: UserContext, paths: Iterable[str]
) -> dict[str, VisibleDocument]:
    """The document this caller can see at each path; their own row before a household copy."""
    wanted = sorted({p for p in paths if p})
    if not wanted:
        return {}
    clause, params = visible_filter(user)
    rows = config.get_metadata_store().fetch_all(
        "SELECT id, file_path, scope, user_id, chunk_count, display_name, file_type "
        f"FROM file_index WHERE file_path = ANY(%s) AND {clause}",
        (wanted, *params),
    )
    docs = [_visible_document(r) for r in rows or []]
    docs.sort(key=lambda d: (d.scope != "personal", d.id), reverse=True)
    return {d.file_path: d for d in docs}


def visible_document_ids(user: UserContext, ids: Iterable[int]) -> set[int]:
    """The subset of ``ids`` this caller can still see (LUM-1015). One query; empty → set()."""
    return set(visible_documents(user, ids))


def readable_copies(user: UserContext, ids: Iterable[int]) -> dict[int, VisibleDocument]:
    """The copy of each requested document this reader can read, keyed by the requested id.

    A document has a personal source row and, once shared, a projection row with a new id
    and ``published_from`` = the source id. A row that stores a document id for someone
    other than the attacher (a project file, LUM-1040) stores the **source** id; each
    reader reads the copy they can see: the direct row when visible (the owner), else the
    visible shared row whose ``published_from`` is the id. Absent when neither is visible.

    **Rule for any new reader of ``chat_attachments`` rows:** say whose copy of
    ``document_id`` it resolves; a reader who is not the attacher resolves through here.
    One query; empty input returns ``{}`` without one.
    """
    wanted = sorted({int(i) for i in ids if isinstance(i, int) and i > 0})
    if not wanted:
        return {}
    clause, params = visible_filter(user)
    rows = config.get_metadata_store().fetch_all(
        "SELECT id, file_path, scope, user_id, chunk_count, display_name, file_type, "
        "published_from FROM file_index "
        "WHERE (id = ANY(%s) OR (published_from = ANY(%s) AND scope = 'shared')) "
        f"AND {clause}",
        (wanted, wanted, *params),
    )
    direct: dict[int, VisibleDocument] = {}
    via_share: dict[int, VisibleDocument] = {}
    wanted_set = set(wanted)
    for r in rows or []:
        pf = r.get("published_from")
        doc = VisibleDocument(
            id=int(r["id"]),
            file_path=str(r["file_path"]),
            scope=str(r["scope"]),
            owner_user_id=str(r["user_id"]),
            chunk_count=int(r["chunk_count"] or 0),
            display_name=r.get("display_name"),
            file_type=str(r.get("file_type") or ""),
            published_from=int(pf) if pf is not None else None,
        )
        if doc.id in wanted_set:
            direct[doc.id] = doc
        if doc.published_from in wanted_set and doc.scope == "shared":
            prev = via_share.get(doc.published_from)
            if prev is None or doc.id < prev.id:
                via_share[doc.published_from] = doc
    return {i: direct.get(i) or via_share[i] for i in wanted if i in direct or i in via_share}
