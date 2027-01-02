# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Files Lumogis looked at but has no document for, one row per account and path.

The table is a note for the member. Nothing asks it whether to read a file, so a wrong
or missing row can never keep a file out. :func:`list_page` checks every row again, so
nothing has to be cleaned up at the right moment.
"""

from __future__ import annotations

import logging
import os
import re
import stat
from pathlib import Path
from typing import Literal

from models.api_v1 import UnreadFile
from services.point_ids import document_chunk_point_id
from services.upload_storage import BEFORE_SIGN_IN_FOLDER
from services.upload_storage import is_inside
from services.upload_storage import is_under_member_uploads

import config
from services import family_folder

_log = logging.getLogger(__name__)

Reason = Literal["too_large", "no_text", "blocked", "unreadable"]

# The time stamp in front of a quarantined file's name.
_QUARANTINE_STAMP = re.compile(r"^\d{10,}-(?=.)")


class UnreadFileError(Exception):
    """A refused delete; the route answers ``status_code`` with ``code``."""

    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code


def note(user_id: str, path: str, reason: Reason) -> None:
    """Remember why ``path`` gave no document. Never raises: the read goes on.

    Do not call it inside a transaction: a failed statement would spoil it.
    """
    try:
        try:
            size = os.stat(path).st_size
        except OSError:
            size = None
        config.get_metadata_store().execute(
            "INSERT INTO unread_files (user_id, file_path, reason, size_bytes) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (user_id, file_path) DO UPDATE SET "
            "reason = EXCLUDED.reason, size_bytes = EXCLUDED.size_bytes, "
            # The same answer about the same size is not news: it keeps its place.
            "noted_at = CASE WHEN (unread_files.reason, unread_files.size_bytes) "
            "IS NOT DISTINCT FROM (EXCLUDED.reason, EXCLUDED.size_bytes) "
            "THEN unread_files.noted_at ELSE NOW() END",
            (user_id, path, reason, size),
        )
    except Exception as exc:  # noqa: BLE001 - a note must never stop a read
        _log.warning("unread_files: could not note a file (%s)", type(exc).__name__)


def forget(user_id: str, path: str) -> None:
    """Drop the note for ``path``. Never raises; same rule about transactions as :func:`note`."""
    try:
        config.get_metadata_store().execute(
            # SCOPE-EXEMPT: unread_files has no scope column; keyed to the owner.
            "DELETE FROM unread_files WHERE user_id = %s AND file_path = %s",
            (user_id, path),
        )
    except Exception as exc:  # noqa: BLE001 - the list checks each row again anyway
        _log.warning("unread_files: could not drop a note (%s)", type(exc).__name__)


def reason_for(user_id: str, paths: list[str]) -> dict[str, str]:
    """``{path: reason}`` for those of ``paths`` that have a note."""
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: unread_files has no scope column; keyed to the owner.
        "SELECT file_path, reason FROM unread_files WHERE user_id = %s AND file_path = ANY(%s)",
        (user_id, paths),
    )
    return {r["file_path"]: r["reason"] for r in rows or []}


def _documents_at(user_id: str, paths: list[str]) -> set[str]:
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: the caller's own rows only, which file a document came from.
        "SELECT file_path FROM file_index "
        "WHERE user_id = %s AND scope = 'personal' AND file_path = ANY(%s)",
        (user_id, paths),
    )
    return {r["file_path"] for r in rows or []}


def _chat_files_at(user_id: str, paths: list[str]) -> set[str]:
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
        "SELECT stored_path FROM chat_attachments WHERE user_id = %s AND stored_path = ANY(%s)",
        (user_id, paths),
    )
    return {r["stored_path"] for r in rows or []}


class _Places:
    """Which area a path is in, for one account. ``None``: not this account's to see."""

    def __init__(self, user_id: str) -> None:
        self.user_id = user_id
        self.uploads = config.resolve_uploads_path()
        self.inbox = config.get_inbox_path()
        self.quarantine = config.get_quarantine_path().resolve(strict=False)
        self.inbox_owner = config.get_inbox_owner_user_id()
        self.layout = family_folder.load_layout()
        self.roots: list[str] = []
        self.library_owner = ""
        if self.layout is None:
            self.roots = family_folder.configured_roots()
            self.library_owner = family_folder.library_owner()

    def of(self, path: str) -> tuple[str, Path] | None:
        """``(area, the folder the area starts at)``."""
        resolved = Path(path).resolve(strict=False)
        if is_under_member_uploads(path, self.user_id):
            own = (self.uploads / self.user_id).resolve(strict=False)
            if is_inside(resolved, own):
                return "upload", own
            return "upload", (self.uploads / BEFORE_SIGN_IN_FOLDER).resolve(strict=False)
        if is_inside(resolved, self.uploads):
            return None  # another member's upload
        for area, folder in (("quarantine", self.quarantine), ("inbox", self.inbox)):
            if is_inside(resolved, folder):
                if self.user_id != self.inbox_owner:
                    return None
                return area, folder.resolve(strict=False)
        return self._in_library(str(resolved))

    def _in_library(self, path: str) -> tuple[str, Path] | None:
        if self.layout is not None:
            place = self.layout.placement_for(path)
            if place is None or place.owner_user_id != self.user_id:
                return None
            return "library", Path(place.root)
        root = next((r for r in self.roots if family_folder.is_within(path, r)), None)
        # Without a configured owner, Rescan files under the admin who started it, and only
        # that admin has notes.
        if root is None or self.library_owner not in ("", self.user_id):
            return None
        return "library", Path(root)


def list_page(user_id: str, limit: int) -> tuple[list[UnreadFile], bool]:
    """The member's files without a document, and whether more follow.

    Their own uploads come first, then newest first. A row whose file is not to be
    shown stays where it is.
    """
    from services.documents import upload_leaf_name

    uploads = config.resolve_uploads_path()
    # All rows: hidden ones must not crowd out those behind them.
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: unread_files has no scope column; keyed to the owner.
        "SELECT id, file_path, reason, noted_at FROM unread_files WHERE user_id = %s "
        "ORDER BY (starts_with(file_path, %s) OR starts_with(file_path, %s)) DESC, "
        "noted_at DESC, id DESC",
        (user_id, f"{uploads / user_id}{os.sep}", f"{uploads / BEFORE_SIGN_IN_FOLDER}{os.sep}"),
    )
    if not rows:
        return [], False
    paths = [r["file_path"] for r in rows]
    taken = _documents_at(user_id, paths) | _chat_files_at(user_id, paths)
    places = _Places(user_id)
    files: list[UnreadFile] = []
    for row in rows:
        path = row["file_path"]
        if path in taken:
            continue
        try:
            st = os.lstat(path)
        except OSError:
            continue  # gone, or on a disk that is not connected
        if not stat.S_ISREG(st.st_mode):
            continue
        place = places.of(path)
        if place is None:
            continue
        if len(files) == limit:
            return files, True
        area, top = place
        name = upload_leaf_name(path)
        if area == "quarantine":
            name = _QUARANTINE_STAMP.sub("", name)
        folder = Path(path).resolve(strict=False).parent.relative_to(top).as_posix()
        files.append(
            UnreadFile(
                id=row["id"],
                name=name,
                folder="" if folder == "." else folder,
                area=area,
                reason=row["reason"],
                size_bytes=st.st_size,
                noted_at=row["noted_at"],
                can_delete=area == "upload",
            )
        )
    return files, False


def delete_upload(user_id: str, entry_id: int) -> None:
    """Delete the member's own uploaded file that gave no document, and its note."""
    from services.chat_attachments import unlink_member_files
    from services.document_purge import forget_names
    from services.ingest import _delete_document_vectors_for_path

    row = config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: unread_files has no scope column; keyed to the owner.
        "SELECT file_path FROM unread_files WHERE id = %s AND user_id = %s",
        (entry_id, user_id),
    )
    if not row:
        raise UnreadFileError(404, "unread_file_not_found")
    path = row["file_path"]
    if not is_under_member_uploads(path, user_id):
        raise UnreadFileError(409, "not_an_upload")
    if _documents_at(user_id, [path]):
        raise UnreadFileError(409, "is_a_document")
    if _chat_files_at(user_id, [path]):
        raise UnreadFileError(409, "used_in_chat")
    # A file that was held back can have search text and names, but no document.
    _delete_document_vectors_for_path(
        user_id=user_id,
        file_path=path,
        chunk_count_fallback=0,
        point_id_for_chunk=lambda i: document_chunk_point_id(user_id, path, i),
    )
    if not forget_names(user_id, path) or not unlink_member_files(user_id, [path]):
        raise UnreadFileError(500, "delete_failed")
    forget(user_id, path)
