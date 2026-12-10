# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Safe storage of an uploaded file under a member's uploads folder (LUM-1017).

Lifted from ``routes/api_v1/ingest.py`` so the Library upload and the chat attachment
upload share one set of rules: a leaf-only name, a path that cannot leave the uploads
folder, a streamed size cap that never leaves a partial file behind, and one check that
every ``unlink`` of a member's file passes first.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import UploadFile
from services.media_storage import _reject_unsafe_path_component

import config

READ_CHUNK_BYTES = 1024 * 1024


class UploadTooLarge(Exception):
    """The upload went over ``max_bytes`` while it was being streamed."""


def sanitize_upload_basename(filename: str | None) -> str:
    """Single safe leaf name for ``{file_id}_{basename}`` storage."""
    leaf = Path(filename or "upload").name.strip()
    if not leaf or leaf in {".", ".."}:
        leaf = "upload"
    _reject_unsafe_path_component(leaf, field="filename")
    return leaf


def stored_upload_path(*, user_id: str, file_id: str, basename: str) -> Path:
    """The absolute, resolved path for a member's upload.

    A file stored here with no ``file_index`` row is reported by the Data check as
    ``file_untracked`` unless its row is one of the tracked sources in
    ``services/integrity/checks.py`` (``iter_file_untracked`` and ``_tracked``). A new
    caller must add its path column there (LUM-1051).
    """
    _reject_unsafe_path_component(user_id, field="user_id")
    dest_dir = config.get_uploads_path() / user_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{file_id}_{basename}"
    candidate = (dest_dir / stored_name).resolve(strict=False)
    root = config.get_uploads_path().resolve(strict=False)
    if not candidate.is_relative_to(root):
        raise ValueError(f"path traversal detected for upload destination {candidate!r}")
    return candidate


async def stream_to_path(
    file: UploadFile,
    dest: Path,
    *,
    max_bytes: int,
    chunk_bytes: int = READ_CHUNK_BYTES,
) -> int:
    """Write ``file`` to ``dest`` in chunks and return the byte count.

    Raises ``UploadTooLarge`` once more than ``max_bytes`` have been read. On that, or on
    any other error, the partial file is removed and the error re-raised, so the caller
    never has to clean up after this function.
    """
    total = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(chunk_bytes)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise UploadTooLarge(f"upload exceeds {max_bytes} bytes")
                out.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return total


def is_under_member_uploads(path: str | Path, user_id: str) -> bool:
    """True only for a file inside ``<uploads>/<user_id>/`` after symlinks and ``..``.

    Called before every ``unlink`` of a stored upload, so a bad row (or a bad path)
    can never delete anything outside the member's own folder. Never raises.
    """
    try:
        if not path:
            return False
        _reject_unsafe_path_component(user_id, field="user_id")
        member_root = (config.resolve_uploads_path() / user_id).resolve(strict=False)
        resolved = Path(path).resolve(strict=False)
        return resolved != member_root and resolved.is_relative_to(member_root)
    except (ValueError, OSError, RuntimeError, TypeError):
        return False
