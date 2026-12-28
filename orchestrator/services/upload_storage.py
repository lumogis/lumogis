# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Safe storage of an uploaded file under a member's uploads folder (LUM-1017).

Lifted from ``routes/api_v1/ingest.py`` so the Library upload and the chat attachment
upload share one set of rules: a leaf-only name, a path that cannot leave the uploads
folder, a streamed size cap that never leaves a partial file behind, and one check that
every ``unlink`` of a member's file passes first.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import UploadFile
from services.media_storage import _reject_unsafe_path_component

import config

READ_CHUNK_BYTES = 1024 * 1024
# The member folder of the time before sign-in existed, under uploads and captures.
BEFORE_SIGN_IN_FOLDER = "default"
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_MAX_STEM_BYTES = 200


class UploadTooLarge(Exception):
    """The upload went over ``max_bytes`` while it was being streamed."""


def sanitize_upload_basename(filename: str | None) -> str:
    """Single safe leaf name for ``{file_id}_{basename}`` storage."""
    leaf = Path(filename or "upload").name.strip()
    if not leaf or leaf in {".", ".."}:
        leaf = "upload"
    _reject_unsafe_path_component(leaf, field="filename")
    return leaf


def safe_stored_basename(filename: str | None) -> str:
    """The sanitised leaf, without control characters and short enough for the filesystem."""
    leaf = sanitize_upload_basename(CONTROL_CHARS.sub("", filename or ""))
    path = Path(leaf)
    # In bytes: 33 for the id prefix, the stem and the suffix must fit 255.
    suffix = path.suffix.encode("utf-8")[:16].decode("utf-8", errors="ignore")
    stem = path.stem if suffix else leaf
    cut = stem.encode("utf-8")[:_MAX_STEM_BYTES].decode("utf-8", errors="ignore")
    return (cut or "upload") + suffix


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


async def read_capped(
    file: UploadFile, *, max_bytes: int, chunk_bytes: int = READ_CHUNK_BYTES
) -> bytes:
    """Return the body of ``file``, holding at most ``max_bytes`` plus one chunk.

    Raises ``UploadTooLarge`` once more than ``max_bytes`` have been read. This
    bounds memory only: the multipart parser has already spooled the whole body to
    a temporary file before a route runs.
    """
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(chunk_bytes):
        total += len(chunk)
        if total > max_bytes:
            raise UploadTooLarge(f"upload exceeds {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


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
    """True only for a file that is the member's to read or delete, after symlinks and ``..``.

    That is a file inside ``<uploads>/<user_id>/``, or one inside ``<uploads>/default/``
    that no other account's row names: files uploaded before sign-in existed stayed there
    when their rows moved to an account (LUM-31), and no account is called ``default``.
    Pass only a path taken from a row of this member. Called before every ``unlink`` of a
    stored upload, so a bad row (or a bad path) can never delete anything else. Never raises.
    """
    try:
        if not path:
            return False
        _reject_unsafe_path_component(user_id, field="user_id")
        root = config.resolve_uploads_path()
        resolved = Path(path).resolve(strict=False)
        if is_inside(resolved, root / user_id):
            return True
        return is_inside(resolved, root / BEFORE_SIGN_IN_FOLDER) and not _named_by_another(
            {str(path), str(resolved)}, user_id
        )
    except Exception:  # noqa: BLE001 - "not yours" is the safe answer, a failed lookup included
        return False


def is_inside(resolved: Path, folder: Path) -> bool:
    folder = folder.resolve(strict=False)
    return resolved != folder and resolved.is_relative_to(folder)


def _named_by_another(paths: set[str], user_id: str) -> bool:
    """Whether a document or chat file of another account names one of ``paths``."""
    wanted = sorted(paths)
    return bool(
        config.get_metadata_store().fetch_one(
            # SCOPE-EXEMPT: existence only, so that one account cannot reach another's file.
            "SELECT 1 AS x FROM file_index WHERE file_path = ANY(%s) AND user_id <> %s "
            "UNION ALL SELECT 1 FROM chat_attachments "
            "WHERE stored_path = ANY(%s) AND user_id <> %s LIMIT 1",
            (wanted, user_id, wanted, user_id),
        )
    )
