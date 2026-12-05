# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Resolve file_index.id to file_path for document-scoped chat (LUM-175)."""

from __future__ import annotations

from typing import Iterable

from auth import UserContext
from visibility import visible_filter

import config


class DocumentNotFoundError(LookupError):
    """No visible file_index row exists for the requested document id."""


def resolve_document_file_path(user: UserContext, document_id: int) -> str:
    """Return canonical file_path for a library document visible to the user."""
    if document_id <= 0:
        raise ValueError("document_id must be positive")

    clause, params = visible_filter(user)
    row = config.get_metadata_store().fetch_one(
        f"SELECT file_path FROM file_index WHERE id = %s AND {clause}",
        (document_id, *params),
    )
    if not row or not row.get("file_path"):
        raise DocumentNotFoundError(document_id)
    return str(row["file_path"])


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


def visible_document_ids(user: UserContext, ids: Iterable[int]) -> set[int]:
    """The subset of ``ids`` this caller can still see (LUM-1015). One query; empty → set()."""
    wanted = sorted({int(i) for i in ids if isinstance(i, int) and i > 0})
    if not wanted:
        return set()
    clause, params = visible_filter(user)
    rows = config.get_metadata_store().fetch_all(
        f"SELECT id FROM file_index WHERE id = ANY(%s) AND {clause}",
        (wanted, *params),
    )
    return {int(r["id"]) for r in rows or []}
