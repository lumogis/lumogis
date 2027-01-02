# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Files and photos attached in a chat: the record, its reading and its life cycle (LUM-1017).

A member attaches a file; Core stores it the way a Library upload is stored
(``services/upload_storage``), records a ``chat_attachments`` row and reads the file
straight away on one worker thread, outside the batch queue. Pass 2 (turn context, binding
on send, the read model) builds on the rows and constants defined here.

A second kind (LUM-1030), ``source = 'library'``, is a document that is already in the
Library, attached by its ``file_index`` id: the row holds that id and nothing else (no file,
no text), and every turn reads the document's text again within what the reader can still
see. A row of this kind never has a ``stored_path``, so no hook that unlinks, files or
purges by path can reach a Library file.

Rules this module holds (see the plan, "Security decisions"):

* every query carries ``user_id``; a row that is not the caller's reads as not found;
* SQL is parameterised only;
* every ``unlink`` goes through ``is_under_member_uploads`` first;
* nothing is logged but ids, suffixes, sizes and exception type names (never text or
  filenames);
* a read writes only its own attempt (``status = 'reading' AND read_attempt = %s``), so a
  late read never overwrites a retry, a stale mark or a deleted row.
"""

from __future__ import annotations

import base64
import errno
import logging
import mimetypes
import os
import re
import threading
import time
import unicodedata
import uuid
from collections import OrderedDict
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from dataclasses import replace
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path
from typing import Any
from typing import NamedTuple
from typing import Sequence

from auth import UserContext
from fastapi import UploadFile
from models.api_v1 import MessageAttachmentDTO
from services.context_budget import estimate_tokens
from services.context_budget import truncate_text
from services.document_scope import VisibleDocument
from services.document_scope import readable_copies
from services.document_scope import visible_documents
from services.extract_read import read_text
from services.image_constants import IMAGE_BUDGET_SHARE  # noqa: F401 - re-exported for Pass 2
from services.image_constants import IMAGE_TOKENS  # noqa: F401
from services.image_constants import MAX_IMAGE_PART_BYTES  # noqa: F401
from services.image_constants import MAX_IMAGES_PER_REQUEST  # noqa: F401
from services.image_constants import MODEL_IMAGE_LONG_EDGE_CLOUD  # noqa: F401
from services.image_constants import MODEL_IMAGE_LONG_EDGE_OLLAMA  # noqa: F401
from services.query_words import WORD
from services.query_words import question_words
from services.upload_storage import CONTROL_CHARS
from services.upload_storage import UploadTooLarge
from services.upload_storage import is_under_member_uploads
from services.upload_storage import safe_stored_basename
from services.upload_storage import stored_upload_path
from services.upload_storage import stream_to_path
from visibility import owned_or_visible_filter

import config
from services import image_prepare

_log = logging.getLogger(__name__)

# ── constants ────────────────────────────────────────────────────────────────

MAX_ATTACHMENTS_PER_MESSAGE = 10
# The photo planning numbers (images per request, token cost, long edges, byte ceiling) are
# shared with the LLM adapters, so they live in ``services/image_constants``.
OCR_LONG_EDGE = image_prepare.OCR_LONG_EDGE
READ_OCR_TIME_BUDGET_S = 120.0
TEXT_MAX_CHARS = 200_000
# A long text that does not fit: this share for its beginning, the rest for the best parts.
BEGINNING_SHARE = 0.6
PASSAGES_SEPARATOR = "\n\n…\n\n"
MAX_PENDING_PER_MEMBER = 20
MAX_PENDING_BYTES_PER_MEMBER = 1 << 30
MODEL_COPY_CACHE_ENTRIES = 16
MAX_READER_REPLACEMENTS = 3
UNSENT_TTL = timedelta(hours=24)
READING_STALE_AFTER = timedelta(minutes=5)

# Suffixes treated as a photo (even when Core then refuses it: HEIC and GIF get a clear 415).
_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif"})
_MAX_FILENAME_CHARS = 512

# ── errors ───────────────────────────────────────────────────────────────────


class AttachmentNotFound(Exception):
    """No such attachment for this member (also: someone else's)."""


class _IdsError(Exception):
    def __init__(self, ids: Sequence[str]) -> None:
        super().__init__(",".join(ids))
        self.ids = list(ids)


class AttachmentNotReady(_IdsError):
    """The named attachments are still being read."""


class AttachmentFailed(_IdsError):
    """The named attachments failed to read."""


class AttachmentInOtherChat(_IdsError):
    """The named attachments belong to another chat."""


class DuplicateDocument(_IdsError):
    """One message names the same Library document twice (the later rows are listed)."""


class DocumentNotFound(Exception):
    """No Library document with this id is visible to the member (also: not there at all)."""


class DocumentNotIndexed(Exception):
    """The Library document is visible but has no chunks yet."""


class AttachmentAlreadySent(Exception):
    """The attachment is already on a message (delete: remove it in Library instead).

    ``ids`` names the attachments of a turn that are on a kept message (empty for a delete).
    """

    def __init__(self, ids: Sequence[str] = ()) -> None:
        super().__init__(",".join(ids))
        self.ids = list(ids)


class TooManyPending(Exception):
    """The member has too many unsent or still-reading attachments (rows or bytes)."""


class AttachmentNotFailed(Exception):
    """Retry was asked for an attachment that has not failed."""


class AttachmentNotRetryable(Exception):
    """Retry was asked for a failure that a retry cannot fix (``storage_missing``)."""


class AttachmentUploadError(Exception):
    """An upload was refused. ``code`` and ``http_status`` are the route's answer."""

    code = "store_failed"
    http_status = 500


class FileRequired(AttachmentUploadError):
    code = "file_required"
    http_status = 422


class UnsupportedType(AttachmentUploadError):
    code = "unsupported_type"
    http_status = 415


class UnsupportedImageType(AttachmentUploadError):
    code = "unsupported_image"
    http_status = 415


class FileTooLarge(AttachmentUploadError):
    code = "file_too_large"
    http_status = 413


class ImagePixelsTooLarge(AttachmentUploadError):
    code = "image_too_large"
    http_status = 413


class StorageFull(AttachmentUploadError):
    code = "storage_full"
    http_status = 507


class StoreFailed(AttachmentUploadError):
    code = "store_failed"
    http_status = 500


# ── records ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class AttachmentRow:
    id: str
    user_id: str
    conversation_id: str | None
    message_id: str | None
    stored_path: str | None
    original_filename: str
    stored_suffix: str
    mime_type: str
    kind: str
    size_bytes: int
    status: str
    error: str | None
    text: str | None
    text_truncated: bool
    read_attempt: int
    read_started_at: datetime | None
    ocr_used: bool
    ocr_pages_skipped: int
    ingest_job_id: int | None
    filed_at: datetime | None
    removed_from_library: bool
    created_at: datetime
    updated_at: datetime
    # LUM-1030: ``upload`` (a file Core stored) or ``library`` (a document attached by id).
    source: str = "upload"
    document_id: int | None = None

    @classmethod
    def from_row(cls, row: dict) -> "AttachmentRow":
        def _s(v: Any) -> str | None:
            return None if v is None else str(v)

        return cls(
            id=str(row["id"]),
            user_id=row["user_id"],
            conversation_id=_s(row["conversation_id"]),
            message_id=_s(row["message_id"]),
            stored_path=row["stored_path"],
            original_filename=row["original_filename"],
            stored_suffix=row["stored_suffix"],
            mime_type=row["mime_type"],
            kind=row["kind"],
            size_bytes=int(row["size_bytes"]),
            status=row["status"],
            error=row["error"],
            text=row["text"],
            text_truncated=bool(row["text_truncated"]),
            read_attempt=int(row["read_attempt"]),
            read_started_at=row["read_started_at"],
            ocr_used=bool(row["ocr_used"]),
            ocr_pages_skipped=int(row["ocr_pages_skipped"]),
            ingest_job_id=row["ingest_job_id"],
            filed_at=row["filed_at"],
            removed_from_library=bool(row["removed_from_library"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            source=row.get("source") or "upload",
            document_id=None if row.get("document_id") is None else int(row["document_id"]),
        )


@dataclass(frozen=True)
class TurnAttachment:
    """One attachment as the turn's context builder sees it (Pass 2)."""

    id: str
    filename: str
    kind: str
    stored_path: str | None
    stored_suffix: str
    mime_type: str
    text: str | None
    text_truncated: bool
    current: bool
    created_at: datetime
    # LUM-1030: a Library row has no ``stored_path``; ``context_attachments`` fills the
    # ``doc_*`` fields from the document the reader can see right now.
    source: str = "upload"
    document_id: int | None = None
    doc_file_path: str | None = None
    doc_scope: str | None = None
    doc_owner: str | None = None
    doc_chunk_count: int = 0
    # LUM-1040: set on a project's file rows (read as the reader through their own copy).
    project_id: str | None = None

    @property
    def index_path(self) -> str | None:
        """The ``file_index`` path of the document this attachment stands for."""
        return self.doc_file_path if self.source == "library" else self.stored_path


@dataclass(frozen=True)
class ModelImage:
    """A metadata-free, resized photo ready for a model (Pass 2)."""

    mime_type: str
    data_b64: str


@dataclass(frozen=True)
class AttachmentNoteInfo:
    """What the system note may say: counts only, never a filename (plan D1)."""

    files: int
    photos: int
    images_sent: bool


# Columns every query selects, so ``AttachmentRow.from_row`` always has what it needs.
_COLS = (
    "id, user_id, conversation_id, message_id, stored_path, original_filename, "
    "stored_suffix, mime_type, kind, size_bytes, status, error, text, text_truncated, "
    "read_attempt, read_started_at, ocr_used, ocr_pages_skipped, ingest_job_id, filed_at, "
    "removed_from_library, created_at, updated_at, source, document_id"
)

# LUM-1014: the columns a copy carries to a replaced question or a fork. Derived from
# ``_COLS`` so an attachment column added later is copied without touching the helper.
_COPY_COLS = tuple(
    c
    for c in (part.strip() for part in _COLS.split(","))
    if c not in {"id", "conversation_id", "message_id", "created_at", "updated_at"}
)

# Process LRU of model copies, keyed ``(attachment_id, long_edge)`` (Pass 2 fills it). It lives
# here so delete, the sweep and the Library purge can evict without knowing how it is used.
_MODEL_COPIES: "OrderedDict[tuple[str, int], tuple[str, bytes]]" = OrderedDict()
_MODEL_COPIES_LOCK = threading.Lock()


def _evict_model_copies(ids: Sequence[str]) -> None:
    wanted = {str(i) for i in ids}
    if not wanted:
        return
    with _MODEL_COPIES_LOCK:
        for key in [k for k in _MODEL_COPIES if k[0] in wanted]:
            del _MODEL_COPIES[key]


# ── file helpers ─────────────────────────────────────────────────────────────


def _unlink_member_file(user_id: str, path: str | Path | None) -> bool:
    """Unlink ``path`` only when it lies under the member's own uploads folder."""
    if not path or not is_under_member_uploads(path, user_id):
        return False
    try:
        Path(path).unlink(missing_ok=True)
        return True
    except OSError as exc:
        _log.warning("chat_attachment_unlink_failed exc=%s", type(exc).__name__)
        return False


def unlink_member_files(user_id: str, paths: Sequence[str]) -> int:
    """Unlink each path that is under the member's uploads folder. Never raises.

    Called by ``memory_purge`` after the chat delete has committed, for files that were
    never filed in Library. Returns how many files were removed.
    """
    removed = 0
    for path in paths:
        try:
            if _unlink_member_file(user_id, path):
                removed += 1
        except Exception as exc:  # noqa: BLE001 - a purge must not fail on a stray file
            _log.warning("chat_attachment_unlink_failed exc=%s", type(exc).__name__)
    return removed


# ── create ───────────────────────────────────────────────────────────────────


def _pending(ms, user_id: str) -> tuple[int, int]:
    """``(rows, bytes)`` of the member's rows that are reading, or never sent and young."""
    cutoff = datetime.now(timezone.utc) - UNSENT_TTL
    # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
    row = ms.fetch_one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(size_bytes), 0) AS total FROM chat_attachments "
        "WHERE user_id = %s "
        # project rows are not composer rows (LUM-1040)
        "AND project_id IS NULL "
        "AND (status = 'reading' OR (conversation_id IS NULL AND created_at > %s))",
        (user_id, cutoff),
    )
    return int(row["n"]), int(row["total"])


async def create(
    *, user_id: str, file: UploadFile, content_length: int | None = None
) -> AttachmentRow:
    """Store ``file``, record it as ``reading`` and queue its read.

    Raises an ``AttachmentUploadError`` subclass (the route maps ``code`` / ``http_status``)
    or ``TooManyPending``. A failure in the stream, the sniff, the rename or the insert
    unlinks the stored file first, so no file is ever left without a row. A failure of
    ``_submit`` after the insert leaves the row and marks it ``failed`` / ``interrupted``.
    """
    filename = file.filename
    if filename is not None:
        # Control characters (NUL above all) cannot be stored in a Postgres TEXT column or
        # a file name; without this a NUL in the name was a 500 instead of a stored file.
        filename = CONTROL_CHARS.sub("", filename)
    if filename is None and file.size in (None, 0):
        raise FileRequired()

    ext = Path(filename or "").suffix.lower()
    content_type = (file.content_type or "").lower()
    is_image = ext in _IMAGE_SUFFIXES or content_type.startswith("image/")
    if not is_image and ext not in (config.get_extractors() or {}):
        raise UnsupportedType()

    ms = config.get_metadata_store()
    rows, pending_bytes = _pending(ms, user_id)
    if rows >= MAX_PENDING_PER_MEMBER:
        raise TooManyPending()
    if content_length is not None and pending_bytes + content_length > MAX_PENDING_BYTES_PER_MEMBER:
        raise TooManyPending()

    attachment_id = str(uuid.uuid4())
    file_id = uuid.UUID(attachment_id).hex
    basename = safe_stored_basename(filename)
    max_bytes = (
        config.get_chat_attachment_max_image_bytes()
        if is_image
        else config.get_inbox_max_file_bytes()
    )

    # ``path`` is whichever file is on disk right now; the one cleanup below removes it.
    path: Path | None = None
    try:
        if is_image:
            path = stored_upload_path(user_id=user_id, file_id=file_id, basename="upload")
            size = await _stream(file, path, max_bytes)
            info = image_prepare.sniff_image(path)
            canonical = image_prepare.ALLOWED_FORMATS[info.format]
            stem = Path(basename).stem or "image"
            final = stored_upload_path(
                user_id=user_id, file_id=file_id, basename=f"{stem}{canonical}"
            )
            os.replace(path, final)
            path = final
            kind, stored_suffix, mime = "image", canonical, image_prepare.MIME_FOR[info.format]
        else:
            path = stored_upload_path(user_id=user_id, file_id=file_id, basename=basename)
            size = await _stream(file, path, max_bytes)
            kind, stored_suffix = "document", ext
            mime = mimetypes.guess_type(basename)[0] or "application/octet-stream"
        if size == 0:
            raise FileRequired()
        if pending_bytes + size > MAX_PENDING_BYTES_PER_MEMBER:
            raise TooManyPending()
        row = ms.fetch_one(
            "INSERT INTO chat_attachments (id, user_id, stored_path, original_filename, "
            "stored_suffix, mime_type, kind, size_bytes, status) "
            "VALUES (%s::uuid, %s, %s, %s, %s, %s, %s, %s, 'reading') RETURNING " + _COLS,
            (
                attachment_id,
                user_id,
                str(path),
                (filename or "upload")[:_MAX_FILENAME_CHARS],
                stored_suffix,
                mime,
                kind,
                size,
            ),
        )
    except AttachmentUploadError:
        _unlink_member_file(user_id, path)
        raise
    except TooManyPending:
        _unlink_member_file(user_id, path)
        raise
    except image_prepare.UnsupportedImage as exc:
        _unlink_member_file(user_id, path)
        _log.debug("chat_attachment_unsupported_image")
        raise UnsupportedImageType() from exc
    except image_prepare.ImageTooLarge as exc:
        _unlink_member_file(user_id, path)
        _log.info("chat_attachment_image_too_large")
        raise ImagePixelsTooLarge() from exc
    except OSError as exc:
        _unlink_member_file(user_id, path)
        if exc.errno == errno.ENOSPC:
            _log.warning("chat_attachment_storage_full")
            raise StorageFull() from exc
        _log.warning("chat_attachment_store_failed exc=%s", type(exc).__name__)
        raise StoreFailed() from exc
    except Exception as exc:
        _unlink_member_file(user_id, path)
        _log.warning("chat_attachment_store_failed exc=%s", type(exc).__name__)
        raise StoreFailed() from exc

    result = AttachmentRow.from_row(row)
    try:
        _submit(result.id, result.read_attempt)
    except Exception as exc:  # noqa: BLE001 - the row stays, retryable
        _log.warning("chat_attachment_submit_failed exc=%s", type(exc).__name__)
        _mark_failed(result.id, result.read_attempt, "interrupted")
    return result


async def _stream(file: UploadFile, dest: Path, max_bytes: int) -> int:
    try:
        return await stream_to_path(file, dest, max_bytes=max_bytes)
    except UploadTooLarge as exc:
        raise FileTooLarge() from exc


def create_from_library(*, user: UserContext, document_id: int) -> AttachmentRow:
    """Attach a Library document the member can see; nothing is stored or read (LUM-1030).

    The row is ``ready`` at once and holds the ``file_index`` id only: ``size_bytes`` is 0
    (``file_index`` has no size, and the reader may have no access to the file). An id
    that is missing and one the member may not see both raise ``DocumentNotFound``.
    """
    if document_id <= 0:
        raise DocumentNotFound()
    doc = visible_documents(user, [document_id]).get(document_id)
    if doc is None:
        raise DocumentNotFound()
    if doc.chunk_count <= 0:
        raise DocumentNotIndexed()
    ms = config.get_metadata_store()
    rows, _bytes = _pending(ms, user.user_id)
    if rows >= MAX_PENDING_PER_MEMBER:
        raise TooManyPending()
    return _insert_library_row(ms, user=user, doc=doc, document_id=document_id, project_id=None)


def create_project_row(
    *, user: UserContext, project_id: str, document_id: int, ms=None
) -> AttachmentRow:
    """A project's file link (LUM-1040): a Library row with ``project_id`` and no chat.

    Same visibility and indexed checks as ``create_from_library`` (``DocumentNotFound`` /
    ``DocumentNotIndexed``), no pending cap. Stores the document's **source** id
    (``published_from or id``) so every reader resolves their own copy
    (``document_scope.readable_copies``) and a re-share never breaks the link. A duplicate
    raises the unique-index violation unchanged; ``projects.add_file`` maps it.
    """
    if document_id <= 0:
        raise DocumentNotFound()
    doc = readable_copies(user, [document_id]).get(document_id)
    if doc is None:
        raise DocumentNotFound()
    if doc.chunk_count <= 0:
        raise DocumentNotIndexed()
    source_id = doc.published_from or doc.id
    return _insert_library_row(
        ms or config.get_metadata_store(),
        user=user,
        doc=doc,
        document_id=source_id,
        project_id=project_id,
    )


def _insert_library_row(
    ms, *, user: UserContext, doc: VisibleDocument, document_id: int, project_id: str | None
) -> AttachmentRow:
    from services.documents import display_name_for

    name = display_name_for({"display_name": doc.display_name, "file_path": doc.file_path})
    filename = CONTROL_CHARS.sub("", name)[:_MAX_FILENAME_CHARS] or "document"
    suffix = Path(doc.file_path).suffix.lower()
    if not suffix and doc.file_type.startswith("."):
        suffix = doc.file_type.lower()
    kind = "image" if suffix in _IMAGE_SUFFIXES else "document"
    mime = mimetypes.guess_type("x" + suffix)[0] or "application/octet-stream"
    row = ms.fetch_one(
        "INSERT INTO chat_attachments (id, user_id, source, document_id, original_filename, "
        "stored_suffix, mime_type, kind, size_bytes, status, project_id) "
        "VALUES (%s::uuid, %s, 'library', %s, %s, %s, %s, %s, 0, 'ready', %s::uuid) "
        "RETURNING " + _COLS,
        (str(uuid.uuid4()), user.user_id, document_id, filename, suffix, mime, kind, project_id),
    )
    _log.info("chat_attachment_library_attached id=%s", row["id"])
    return AttachmentRow.from_row(row)


# ── get / delete / retry ─────────────────────────────────────────────────────


def get(user_id: str, attachment_id: str) -> AttachmentRow:
    """The member's own row, else ``AttachmentNotFound``."""
    row = config.get_metadata_store().fetch_one(
        # project rows are not composer rows (LUM-1040)
        "SELECT " + _COLS + " FROM chat_attachments WHERE id = %s::uuid AND user_id = %s "
        "AND project_id IS NULL",
        (attachment_id, user_id),
    )
    if row is None:
        raise AttachmentNotFound()
    return AttachmentRow.from_row(row)


def get_for_poll(user_id: str, attachment_id: str) -> AttachmentRow:
    """``get`` for the poll route: runs the reader watchdog and the stale rule first.

    A ``reading`` row whose read started more than ``READING_STALE_AFTER`` ago is written
    ``failed`` / ``interrupted`` (attempt-guarded). A queued row (``read_started_at IS
    NULL``) is waiting, not stuck, so it is never marked stale here.
    """
    current = get(user_id, attachment_id)
    if current.status != "reading":
        return current
    check_reader()
    current = get(user_id, attachment_id)
    if (
        current.status == "reading"
        and current.read_started_at is not None
        and datetime.now(timezone.utc) - current.read_started_at > READING_STALE_AFTER
    ):
        _mark_failed(current.id, current.read_attempt, "interrupted")
        current = get(user_id, attachment_id)
    return current


def delete_unsent(user_id: str, attachment_id: str) -> None:
    """Delete a never-sent attachment and its file.

    Raises ``AttachmentAlreadySent`` for a sent one, ``AttachmentNotFound`` for none of yours.
    """
    ms = config.get_metadata_store()
    rows = ms.fetch_all(
        "DELETE FROM chat_attachments "
        "WHERE id = %s::uuid AND user_id = %s AND conversation_id IS NULL "
        "AND project_id IS NULL "  # project rows are not composer rows (LUM-1040)
        "RETURNING stored_path",
        (attachment_id, user_id),
    )
    if not rows:
        # Distinguish "not yours / not there" (404) from "already sent" (409).
        get(user_id, attachment_id)
        raise AttachmentAlreadySent()
    _evict_model_copies([attachment_id])
    _unlink_member_file(user_id, rows[0]["stored_path"])


def retry(user_id: str, attachment_id: str) -> AttachmentRow:
    """Re-read a failed attachment (not ``storage_missing``): a new attempt, queued again."""
    ms = config.get_metadata_store()
    row = ms.fetch_one(
        "UPDATE chat_attachments SET status = 'reading', error = NULL, read_started_at = NULL, "
        "read_attempt = read_attempt + 1, text = NULL, text_truncated = FALSE, "
        "ocr_used = FALSE, ocr_pages_skipped = 0 "
        "WHERE id = %s::uuid AND user_id = %s AND status = 'failed' "
        "AND project_id IS NULL "  # project rows are not composer rows (LUM-1040)
        "AND error IS DISTINCT FROM 'storage_missing' RETURNING " + _COLS,
        (attachment_id, user_id),
    )
    if row is None:
        existing = get(user_id, attachment_id)
        if existing.status == "failed":
            raise AttachmentNotRetryable()
        raise AttachmentNotFailed()
    result = AttachmentRow.from_row(row)
    try:
        _submit(result.id, result.read_attempt)
    except Exception as exc:  # noqa: BLE001
        _log.warning("chat_attachment_submit_failed exc=%s", type(exc).__name__)
        _mark_failed(result.id, result.read_attempt, "interrupted")
    return result


# ── the read worker ──────────────────────────────────────────────────────────


@dataclass
class _Running:
    attachment_id: str
    attempt: int
    started: float
    token: object


_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chat-attachment-read")
_state_lock = threading.Lock()
_current: _Running | None = None
_replacements = 0
# Set once the watchdog has used up its replacements: the executor's only thread is then a
# hung read that will never free it, so a new read would wait until a restart.
_reader_wedged = False


def _submit(attachment_id: str, attempt: int) -> None:
    """Queue ``_read`` on the worker, recording what is running for the watchdog.

    Once the reader is wedged (``check_reader`` used up its replacements) nothing is
    queued: the row is marked ``failed`` / ``interrupted`` at once, the same state as the
    rows that were queued at that moment, and a restart clears it. (LUM-1017 /verify-plan:
    before this, a later upload stayed "Reading…" until a restart.)
    """
    with _state_lock:
        wedged = _reader_wedged
    if wedged:
        _mark_failed(attachment_id, attempt, "interrupted")
        _log.warning("chat_attachment_reader_wedged id=%s", attachment_id)
        return

    def _run() -> None:
        global _current
        me = _Running(attachment_id, attempt, time.monotonic(), object())
        with _state_lock:
            _current = me
        try:
            _read(attachment_id, attempt)
        finally:
            with _state_lock:
                if _current is not None and _current.token is me.token:
                    _current = None

    _EXECUTOR.submit(_run)


def _mark_failed(attachment_id: str, attempt: int, error: str) -> bool:
    """``failed`` with ``error`` for this attempt only. True when a row changed."""
    rows = config.get_metadata_store().fetch_all(
        "UPDATE chat_attachments SET status = 'failed', error = %s "
        "WHERE id = %s::uuid AND status = 'reading' AND read_attempt = %s RETURNING id",
        (error, attachment_id, attempt),
    )
    return bool(rows)


def _read(attachment_id: str, attempt: int) -> None:
    """Read one attachment and write the result. Never raises."""
    try:
        _read_unguarded(attachment_id, attempt)
    except Exception as exc:  # noqa: BLE001 - a worker thread must never die
        _log.warning("chat_attachment_read_failed exc=%s", type(exc).__name__)
        try:
            _mark_failed(attachment_id, attempt, "extract_failed")
        except Exception as exc2:  # noqa: BLE001
            _log.warning("chat_attachment_read_failed_mark exc=%s", type(exc2).__name__)


def _read_unguarded(attachment_id: str, attempt: int) -> None:
    ms = config.get_metadata_store()
    # Claim this attempt. No row back: deleted, retried or marked stale, or another thread
    # already started it. ``read_started_at IS NULL`` makes a duplicate submission a no-op.
    row = ms.fetch_one(
        "UPDATE chat_attachments SET read_started_at = NOW() "
        "WHERE id = %s::uuid AND status = 'reading' AND read_attempt = %s "
        "AND read_started_at IS NULL "
        "RETURNING id, user_id, stored_path, stored_suffix, kind",
        (attachment_id, attempt),
    )
    if row is None:
        _log.debug("chat_attachment_read_skipped")
        return
    path = row["stored_path"]
    if not path or not os.path.isfile(path):
        _log.warning("chat_attachment_storage_missing")
        _mark_failed(attachment_id, attempt, "storage_missing")
        return

    text: str | None
    ocr_used = False
    ocr_pages_skipped = 0
    if row["kind"] == "image":
        if not config.is_extractor_ocr_enabled():
            text = None  # D5: still usable by a vision model, no text to read
        else:
            text = _ocr_image(path)
            ocr_used = True
    else:
        outcome = read_text(
            path,
            row["stored_suffix"],
            ocr_time_budget_s=READ_OCR_TIME_BUDGET_S,
            ocr_max_pages=config.get_chat_attachment_ocr_max_pages(),
        )
        if outcome.error is not None:
            _log.info(
                "chat_attachment_read_failed suffix=%s error=%s",
                row["stored_suffix"],
                outcome.error,
            )
            _mark_failed(attachment_id, attempt, "extract_failed")
            return
        text = outcome.text
        ocr_used = outcome.ocr_used
        ocr_pages_skipped = outcome.ocr_pages_skipped

    truncated = False
    if text is not None:
        # Postgres TEXT cannot hold NUL; an extractor can emit it from a binary-ish file.
        text = text.replace("\x00", "")
        if len(text) > TEXT_MAX_CHARS:
            text, truncated = text[:TEXT_MAX_CHARS], True
        if not text.strip():
            text = None
    written = ms.fetch_all(
        "UPDATE chat_attachments SET status = 'ready', error = NULL, text = %s, "
        "text_truncated = %s, ocr_used = %s, ocr_pages_skipped = %s "
        "WHERE id = %s::uuid AND status = 'reading' AND read_attempt = %s RETURNING id",
        (text, truncated, ocr_used, ocr_pages_skipped, attachment_id, attempt),
    )
    if not written:
        _log.debug("chat_attachment_result_dropped")


def _ocr_image(path: str) -> str | None:
    """OCR a photo through the same ``ocr_copy`` the Library extractor uses."""
    from adapters.ocr_extractor import group_paragraphs
    from adapters.ocr_extractor import ocr_image_lines

    lines = ocr_image_lines(
        image_prepare.ocr_copy(path), min_conf=60, timeout=int(READ_OCR_TIME_BUDGET_S)
    )
    paragraphs = group_paragraphs(lines)
    return "\n\n".join(paragraphs) if paragraphs else None


# ── watchdog, start-up, sweep ────────────────────────────────────────────────


def check_reader() -> None:
    """Abandon a hung read and give the household a fresh reader thread.

    A Python thread cannot be killed, so a stuck read is left to finish (its late write
    matches no row) while the stuck row is marked ``failed`` / ``interrupted``, ``_EXECUTOR``
    is replaced, and every queued row is resubmitted. After ``MAX_READER_REPLACEMENTS`` in
    one process it stops replacing and marks the queued rows interrupted too (a restart
    clears it), so a pathological file cannot grow threads without bound. A queued row is
    otherwise never marked stale: it is waiting, not stuck.
    """
    global _EXECUTOR, _current, _replacements, _reader_wedged
    with _state_lock:
        running = _current
        if running is None:
            return
        if time.monotonic() - running.started <= READING_STALE_AFTER.total_seconds():
            return
        _current = None
        exhausted = _replacements >= MAX_READER_REPLACEMENTS
        old = _EXECUTOR
        if exhausted:
            _reader_wedged = True
        else:
            _replacements += 1
            _EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chat-attachment-read")
    _mark_failed(running.attachment_id, running.attempt, "interrupted")
    ms = config.get_metadata_store()
    if exhausted:
        ms.execute(
            "UPDATE chat_attachments SET status = 'failed', error = 'interrupted' "
            "WHERE status = 'reading' AND read_started_at IS NULL"
        )
        _log.warning("chat_attachment_reader_replacements_exhausted")
        return
    _log.warning("chat_attachment_reader_replaced id=%s", running.attachment_id)
    old.shutdown(wait=False, cancel_futures=True)
    for queued in ms.fetch_all(
        "SELECT id, read_attempt FROM chat_attachments "
        "WHERE status = 'reading' AND read_started_at IS NULL ORDER BY created_at, id"
    ):
        _submit(str(queued["id"]), int(queued["read_attempt"]))


def mark_interrupted_on_startup() -> int:
    """Rows still ``reading`` when the process starts lost their reader: mark them failed."""
    rows = config.get_metadata_store().fetch_all(
        "UPDATE chat_attachments SET status = 'failed', error = 'interrupted' "
        "WHERE status = 'reading' RETURNING id"
    )
    if rows:
        _log.info("chat_attachments_interrupted_at_startup count=%d", len(rows))
    return len(rows)


def sweep_chat_attachments(*, now: datetime | None = None) -> dict:
    """Delete never-sent and unbound-never-filed rows after 24 h, then their files.

    One statement per kind; files are unlinked only after the row delete has committed.
    No ``SKIP LOCKED``: ``bind_for_turn`` and ``delete_unsent`` lock the row first, and
    under READ COMMITTED this ``DELETE`` waits and re-checks its ``WHERE`` against the
    committed row, so a row bound meanwhile is not deleted. Unbound rows that **were**
    filed are kept: their file is Library's.
    """
    check_reader()
    ms = config.get_metadata_store()
    cutoff = (now or datetime.now(timezone.utc)) - UNSENT_TTL
    stale_cutoff = (now or datetime.now(timezone.utc)) - READING_STALE_AFTER

    marked = ms.fetch_all(
        "UPDATE chat_attachments SET status = 'failed', error = 'interrupted' "
        "WHERE status = 'reading' AND read_started_at IS NOT NULL AND read_started_at < %s "
        "RETURNING id",
        (stale_cutoff,),
    )
    unsent = ms.fetch_all(
        # project rows are not composer rows (LUM-1040): a project's files outlive 24 h
        "DELETE FROM chat_attachments WHERE conversation_id IS NULL AND project_id IS NULL "
        "AND created_at < %s RETURNING id, user_id, stored_path",
        (cutoff,),
    )
    unbound = ms.fetch_all(
        "DELETE FROM chat_attachments WHERE conversation_id IS NOT NULL AND message_id IS NULL "
        "AND filed_at IS NULL AND updated_at < %s RETURNING id, user_id, stored_path",
        (cutoff,),
    )
    removed = unsent + unbound
    _evict_model_copies([str(r["id"]) for r in removed])
    # LUM-1014: a replace copy or a fork may still name the same file; keep it then.
    still_named = _paths_still_named(ms, removed)
    unlinked = sum(
        1
        for r in removed
        if (r["user_id"], r["stored_path"]) not in still_named
        and _unlink_member_file(r["user_id"], r["stored_path"])
    )
    return {
        "stale_marked": len(marked),
        "unsent_deleted": len(unsent),
        "unbound_unfiled_deleted": len(unbound),
        "files_unlinked": unlinked,
    }


# ── hooks for other services ─────────────────────────────────────────────────


def on_document_purged(ms, *, user_id: str, file_path: str) -> None:
    """A Library document was deleted: its chat chips read "Removed from Library".

    Runs inside ``document_purge``'s transaction (``ms`` is the bound store). The row
    keeps its place in the chat; the text drops out of later context because it is NULL.
    """
    # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
    rows = ms.fetch_all(
        "UPDATE chat_attachments SET stored_path = NULL, text = NULL, removed_from_library = TRUE "
        "WHERE user_id = %s AND stored_path = %s RETURNING id",
        (user_id, file_path),
    )
    _evict_model_copies([str(r["id"]) for r in rows])


def unfiled_paths_for_conversation(ms, *, user_id: str, conversation_id: str) -> list[str]:
    """Delete a chat's rows that never reached Library (``filed_at IS NULL``); return their files.

    Called inside the chat purge's transaction, before the chat's rows are deleted; the
    files are unlinked after the commit. A ``DELETE`` rather than a ``SELECT`` on purpose:
    a turn binding one of these rows at the same moment holds it ``FOR UPDATE`` and files
    it, so this statement waits, re-checks ``filed_at IS NULL`` against the committed row
    and skips it. A plain read would return the path and the purge would unlink a file
    Library had just taken over. (LUM-1017 /verify-plan.)

    LUM-1014: the file is shared by a fork or a replace copy. A path still named by
    another row of the member (in another chat) is left out, so deleting one chat never
    unlinks a file another chat still shows.
    """
    # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
    rows = ms.fetch_all(
        "DELETE FROM chat_attachments "
        "WHERE user_id = %s AND conversation_id = %s::uuid "
        "AND filed_at IS NULL AND stored_path IS NOT NULL RETURNING user_id, stored_path",
        (user_id, conversation_id),
    )
    still_named = _paths_still_named(ms, rows)
    return [r["stored_path"] for r in rows if (r["user_id"], r["stored_path"]) not in still_named]


def _paths_still_named(ms, rows: Sequence[Any]) -> set[tuple[str, str]]:
    """``(user_id, stored_path)`` pairs from ``rows`` that a remaining row still names."""
    named: set[tuple[str, str]] = set()
    by_user: dict[str, list[str]] = {}
    for r in rows:
        if r.get("stored_path"):
            by_user.setdefault(r["user_id"], []).append(r["stored_path"])
    for uid, paths in by_user.items():
        # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
        found = ms.fetch_all(
            "SELECT DISTINCT stored_path FROM chat_attachments "
            "WHERE user_id = %s AND stored_path = ANY(%s)",
            (uid, paths),
        )
        named.update((uid, f["stored_path"]) for f in found)
    return named


# ── the turn: pre-check, context, photos, binding (Pass 2) ──────────────────

MAX_CONTEXT_ATTACHMENTS = 30
# Chunk indexes one Library read asks for at a time (``library_text``).
_LIBRARY_WINDOW = 100
# The attachments share of the context budget (routes/chat.py's reserve table) and the
# characters one token stands for (``estimate_tokens``): together they bound how much of a
# long text a turn can ever use, so the loader never reads more than that.
ATTACHMENTS_BUDGET_SHARE = 0.43
_CHARS_PER_TOKEN = 4
_PASSAGE_WINDOW_FACTOR = 8

_TURN_COLS = (
    "a.id, a.original_filename, a.kind, a.stored_path, a.stored_suffix, a.mime_type, "
    "a.text_truncated, a.created_at, a.source, a.document_id, a.project_id"
)

# Slots of the 30 a chat's own earlier files keep when a project's files are read (LUM-1040).
EARLIER_RESERVE = 10
# Most file rows one project holds (``projects.MAX_FILES_PER_PROJECT`` is this value).
MAX_FILES_PER_PROJECT = 20
# Floor of one project file's read, so 20 small shares still say something (LUM-1040).
_LIBRARY_PROJECT_MIN_CHARS = 2_000


def context_text_chars(budget_tokens: int) -> int:
    """How many characters of one attachment's text a turn loads (see ``context_attachments``).

    The share of the budget the files get is about ``4 x 0.43 x budget`` characters. A long
    file that does not fit also needs the rest of its text, so ``select_passages`` can pick
    the parts that match the question: eight times the share, never more than what is
    stored (``TEXT_MAX_CHARS``).
    """
    share = int(_CHARS_PER_TOKEN * ATTACHMENTS_BUDGET_SHARE * budget_tokens)
    return max(1, min(TEXT_MAX_CHARS, _PASSAGE_WINDOW_FACTOR * share))


def _turn_attachment(row: dict, *, current: bool, max_chars: int | None) -> TurnAttachment:
    text = row.get("text")
    truncated = bool(row["text_truncated"])
    if max_chars is not None and int(row.get("text_len") or 0) > max_chars:
        truncated = True
    return TurnAttachment(
        id=str(row["id"]),
        filename=row["original_filename"],
        kind=row["kind"],
        stored_path=row["stored_path"],
        stored_suffix=row["stored_suffix"],
        mime_type=row["mime_type"],
        text=text,
        text_truncated=truncated,
        current=current,
        created_at=row["created_at"],
        source=row.get("source") or "upload",
        document_id=None if row.get("document_id") is None else int(row["document_id"]),
        project_id=None if row.get("project_id") is None else str(row["project_id"]),
    )


def _check_ids_state(rows: dict[str, dict], ids: Sequence[str], conversation_id: str) -> None:
    """The refusals shared by the pre-check and the bind, in the order the contract lists them.

    A missing row (also: someone else's) is ``AttachmentNotFound``; then still-reading or
    failed rows; then rows that belong to another chat.
    """
    if any(i not in rows for i in ids):
        raise AttachmentNotFound()
    failed = [i for i in ids if rows[i]["status"] == "failed"]
    if failed:
        raise AttachmentFailed(failed)
    reading = [i for i in ids if rows[i]["status"] != "ready"]
    if reading:
        raise AttachmentNotReady(reading)
    elsewhere = [
        i
        for i in ids
        if rows[i]["conversation_id"] is not None
        and str(rows[i]["conversation_id"]) != conversation_id
    ]
    if elsewhere:
        raise AttachmentInOtherChat(elsewhere)


def load_for_turn(
    *, user_id: str, ids: Sequence[str], conversation_id: str
) -> list[TurnAttachment]:
    """The pre-check before context: every id is the member's, ready, and free for this chat.

    It does not check ``message_id``: a replace re-sends ids bound to the message it
    deletes, and ``bind_for_turn`` decides under the lock. The returned rows carry no text
    (``context_attachments`` loads it, capped); order follows ``ids``.
    """
    if not ids:
        return []
    ms = config.get_metadata_store()
    # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
    found = ms.fetch_all(
        "SELECT " + _TURN_COLS + ", a.status, a.conversation_id FROM chat_attachments a "
        "WHERE a.id = ANY(%s::uuid[]) AND a.user_id = %s "
        "AND a.project_id IS NULL",  # project rows are not composer rows (LUM-1040)
        (list(ids), user_id),
    )
    rows = {str(r["id"]): r for r in found}
    _check_ids_state(rows, ids, conversation_id)
    # One Library document once per message. Visibility is not checked here: a document the
    # reader can no longer see is dropped where its text is read (``_fill_library``), so an
    # Edit or Retry of an older message is never blocked for good.
    seen_documents: set[int] = set()
    repeated: list[str] = []
    for i in ids:
        doc_id = rows[i].get("document_id")
        if rows[i].get("source") != "library" or doc_id is None:
            continue
        if int(doc_id) in seen_documents:
            repeated.append(i)
        seen_documents.add(int(doc_id))
    if repeated:
        raise DuplicateDocument(repeated)
    return [_turn_attachment({**rows[i], "text": None}, current=True, max_chars=None) for i in ids]


def context_attachments(
    *,
    user_id: str,
    conversation_id: str,
    current: Sequence[TurnAttachment],
    path_message_ids: Sequence[str],
    max_chars: int,
    reader: UserContext | None = None,
    project_id: str | None = None,
) -> list[TurnAttachment]:
    """This turn's attachments, then the project's, then the chat's earlier ones (at most 30).

    Order (LUM-1040): this turn's rows, the project's file rows (``project_id``; at most
    ``MAX_FILES_PER_PROJECT`` and always leaving ``EARLIER_RESERVE`` slots for the chat's
    own earlier rows), then the earlier rows newest first. Project rows are the owner's, so
    they carry no ``user_id`` filter: the same statement re-checks that the project is
    visible to ``reader`` and ``_fill_library`` reads each document through the reader's
    own copy.

    Texts are read as ``left(text, max_chars)`` with the full ``char_length``, so a turn never
    loads text it cannot use, and ``text_truncated`` still says the whole was longer.
    Earlier rows are the chat's own, bound to a message **on the path this turn follows**
    (``path_message_ids``: the shown path, or a replace target's ancestors; LUM-1014),
    ``ready``, and either with text or a photo whose file is still there; they exclude every
    id in ``current``. An abandoned version's files are never offered. Empty
    ``path_message_ids`` means no earlier rows.

    A Library row (LUM-1030) has no text of its own: its document is looked up as ``reader``
    (default: the member, with no admin read rights), read in chunk order and put in the
    row's ``text`` here (``_fill_library``). One that the reader can no longer see is dropped.
    """
    ms = config.get_metadata_store()
    current_ids = [a.id for a in current]
    out: list[TurnAttachment] = []
    if current_ids:
        # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
        rows = {
            str(r["id"]): r
            for r in ms.fetch_all(
                "SELECT " + _TURN_COLS + ", left(a.text, %s) AS text, "
                "char_length(a.text) AS text_len "
                "FROM chat_attachments a WHERE a.id = ANY(%s::uuid[]) AND a.user_id = %s "
                "AND a.status = 'ready'",
                (max_chars, current_ids, user_id),
            )
        }
        out.extend(
            _turn_attachment(rows[i], current=True, max_chars=max_chars)
            for i in current_ids
            if i in rows
        )
    if project_id:
        proj_limit = max(
            0, min(MAX_FILES_PER_PROJECT, MAX_CONTEXT_ATTACHMENTS - len(out) - EARLIER_RESERVE)
        )
        if proj_limit > 0:
            vis_sql, vis_params = owned_or_visible_filter(
                reader or UserContext(user_id=user_id), "p"
            )
            # SCOPE-EXEMPT: project rows are household-readable by design: the same statement
            # re-checks the project is visible to the reader (owned_or_visible_filter); their
            # documents are read as the reader by _fill_library
            proj_rows = ms.fetch_all(
                "SELECT " + _TURN_COLS + ", NULL AS text, 0 AS text_len "
                "FROM chat_attachments a WHERE a.project_id = %s::uuid AND a.status = 'ready' "
                "AND NOT (a.id = ANY(%s::uuid[])) "
                "AND EXISTS (SELECT 1 FROM projects p WHERE p.project_id = a.project_id "
                f"AND {vis_sql}) "
                "ORDER BY a.created_at, a.id LIMIT %s",
                (project_id, current_ids, *vis_params, proj_limit),
            )
            out.extend(_turn_attachment(r, current=False, max_chars=max_chars) for r in proj_rows)
    limit = MAX_CONTEXT_ATTACHMENTS - len(out)
    if limit > 0 and path_message_ids:
        # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
        earlier = ms.fetch_all(
            "SELECT " + _TURN_COLS + ", left(a.text, %s) AS text, "
            "char_length(a.text) AS text_len "
            "FROM chat_attachments a "
            "JOIN web_messages m ON m.message_id = a.message_id AND m.user_id = a.user_id "
            "WHERE a.user_id = %s AND a.conversation_id = %s::uuid AND a.status = 'ready' "
            "AND NOT (a.id = ANY(%s::uuid[])) "
            "AND a.message_id = ANY(%s::uuid[]) "
            "AND (a.source = 'library' "
            "     OR (a.text IS NOT NULL AND a.text <> '') "
            "     OR (a.kind = 'image' AND a.stored_path IS NOT NULL))"
            " ORDER BY m.seq DESC, a.created_at DESC, a.id LIMIT %s",
            (max_chars, user_id, conversation_id, current_ids, list(path_message_ids), limit),
        )
        out.extend(_turn_attachment(r, current=False, max_chars=max_chars) for r in earlier)
    return _fill_library(reader or UserContext(user_id=user_id), out, max_chars)


def library_text(doc: VisibleDocument, *, max_chars: int) -> tuple[str | None, bool]:
    """A Library document's text in chunk order, cut at ``max_chars``: ``(text, truncated)``.

    Reads the one copy the reader was allowed to see (``doc.owner_user_id``, ``doc.scope``:
    the owner of a shared document has a personal and a shared copy under one path) in
    windows of ``_LIBRARY_WINDOW`` chunk indexes and stops once the text passes the cap, so
    a long manual costs one or two windows a turn, not every chunk. ``chunk_count`` is the
    number of chunks **written** and a blocked chunk keeps its gap (``services/ingest``), so
    indexes can run past it: the loop counts points seen, and a stale count cannot loop (an
    empty window past ``chunk_count`` ends it). No text: ``(None, False)``. A scroll failure
    propagates; the caller decides.

    A Library photo contributes its read text only. Sending it to a vision model as an
    image is a revisit condition of the decision record (LUM-1030; a vision default is
    LUM-1008).
    """
    scroll = getattr(config.get_vector_store(), "scroll_collection", None)
    if scroll is None:
        _log.warning("chat_attachment_library_no_scroll")
        return None, False
    cap = min(max_chars, TEXT_MAX_CHARS)
    parts: list[str] = []
    length = 0
    seen = 0
    lo = 0
    while seen < doc.chunk_count:
        points = scroll(
            "documents",
            user_id=doc.owner_user_id,
            file_path=doc.file_path,
            scope=doc.scope,
            chunk_index_range=(lo, lo + _LIBRARY_WINDOW),
            with_vectors=False,
        )
        window: list[tuple[int, str]] = []
        for pt in points or []:
            pl = pt.get("payload") or {}
            # Belt and braces for an adapter that ignores the scope or owner filter.
            if pl.get("scope") != doc.scope or str(pl.get("user_id")) != doc.owner_user_id:
                continue
            idx = pl.get("chunk_index")
            if isinstance(idx, bool) or not isinstance(idx, int):
                continue
            window.append((idx, str(pl.get("text") or "").replace("\x00", "").strip()))
        seen += len(window)
        for _idx, text in sorted(window):
            if text:
                length += len(text) + (2 if parts else 0)
                parts.append(text)
        if length > cap:
            break
        if not window and lo >= doc.chunk_count:
            break
        lo += _LIBRARY_WINDOW
    if not parts:
        return None, False
    joined = "\n\n".join(parts)
    return joined[:cap], len(joined) > cap


def _fill_library(
    reader: UserContext, atts: list[TurnAttachment], max_chars: int
) -> list[TurnAttachment]:
    """Read each Library row's document as ``reader`` and put its text on the row.

    A row whose document the reader cannot see (deleted, unshared, no chunks) or whose read
    fails is dropped. Rows keep their order (this turn first, then earlier ones newest
    first), and two rules apply in that order: one read per document (D11: the first row
    per owner and path wins, so the same id in two messages, or the owner's personal id and
    the projection id, is read once), and a turn budget: once the Library text loaded so far
    reaches ``max_chars`` a further row keeps no text (the group reports it ``none``), so a
    turn loads about ``2 x max_chars`` of Library text, not 30 times that.

    Accepted: a turn that runs during a re-ingest of the document may read old and new
    chunks mixed (upsert, then prune; LUM-972) and the next turn reads the new ones; the
    label of a chat row uses the name stored at attach time, so a later rename is not picked
    up (cosmetic); a project row (LUM-1040) is relabelled with the live name of the copy the
    reader can open.

    Also accepted: a row dropped here still took one of the 30 earlier-attachment slots of
    ``context_attachments`` and is not back-filled, so a chat with many Library rows whose
    documents are gone can push older uploads out of the turn.
    """
    wanted = sorted({a.document_id for a in atts if a.source == "library" and a.document_id})
    if not wanted:
        return atts
    # The copy each document the reader can read: their own row, or (a project file stores
    # the source id, LUM-1040) the visible shared copy. For a chat's own rows this is what
    # ``visible_documents`` returned: the attacher stored an id they could see.
    docs = readable_copies(reader, wanted)
    n_project = sum(1 for a in atts if a.source == "library" and a.project_id)
    project_cap = (
        max(_LIBRARY_PROJECT_MIN_CHARS, max_chars // (2 * n_project)) if n_project else max_chars
    )
    out: list[TurnAttachment] = []
    taken: set[tuple[str, str]] = set()
    loaded = 0
    for att in atts:
        if att.source != "library":
            out.append(att)
            continue
        doc = docs.get(att.document_id or 0)
        if doc is None or doc.chunk_count <= 0:
            _log.debug("chat_attachment_library_dropped id=%s", att.id)
            continue
        key = (doc.owner_user_id, doc.file_path)
        if key in taken:
            _log.debug("chat_attachment_library_duplicate id=%s", att.id)
            continue
        taken.add(key)
        filled = replace(
            att,
            doc_file_path=doc.file_path,
            doc_scope=doc.scope,
            doc_owner=doc.owner_user_id,
            doc_chunk_count=doc.chunk_count,
        )
        row_cap = max_chars
        if att.project_id:
            # The model-facing label is the name this reader's Library shows, never a
            # title stored when the file was added; the read is a fair share (LUM-1040).
            from services.documents import display_name_for

            live = display_name_for({"display_name": doc.display_name, "file_path": doc.file_path})
            filled = replace(
                filled, filename=CONTROL_CHARS.sub("", live)[:_MAX_FILENAME_CHARS] or "document"
            )
            row_cap = project_cap
        if loaded >= max_chars:
            out.append(filled)
            continue
        try:
            text, truncated = library_text(doc, max_chars=row_cap)
        except Exception as exc:  # noqa: BLE001 - one unreadable document must not fail the turn
            _log.warning(
                "chat_attachment_library_read_failed id=%s exc=%s", att.id, type(exc).__name__
            )
            continue
        loaded += len(text or "")
        out.append(replace(filled, text=text, text_truncated=truncated))
    return out


class ImageSelection(NamedTuple):
    """What ``images_for_model`` chose: the photos, their planned token cost, and whose they are."""

    images: list[ModelImage]
    image_tokens: int
    attachment_ids: list[str]


_NO_IMAGES = ImageSelection([], 0, [])


def _model_copy_cached(att: TurnAttachment, long_edge: int) -> tuple[str, bytes]:
    key = (att.id, long_edge)
    with _MODEL_COPIES_LOCK:
        hit = _MODEL_COPIES.get(key)
        if hit is not None:
            _MODEL_COPIES.move_to_end(key)
            return hit
    copy = image_prepare.model_copy(att.stored_path, long_edge=long_edge)
    with _MODEL_COPIES_LOCK:
        _MODEL_COPIES[key] = copy
        _MODEL_COPIES.move_to_end(key)
        while len(_MODEL_COPIES) > MODEL_COPY_CACHE_ENTRIES:
            _MODEL_COPIES.popitem(last=False)
    return copy


def images_for_model(
    attachments: Sequence[TurnAttachment], *, model: str, budget_tokens: int
) -> ImageSelection:
    """The photos this model may be sent: a blind model gets none.

    ``model`` is the effective model (after any privacy fallback), so a model the member
    may not use never receives bytes. Order is the order of ``attachments`` (this turn
    first, then earlier photos newest first). The first photo of this turn is always sent;
    each further one only while ``n x IMAGE_TOKENS`` stays within ``IMAGE_BUDGET_SHARE`` of
    the budget, and never more than ``MAX_IMAGES_PER_REQUEST``. A photo whose copy cannot
    be made is skipped (its text stays in context).
    """
    photos = [a for a in attachments if a.kind == "image" and a.stored_path]
    if not photos or not config.model_accepts_images(model):
        return _NO_IMAGES
    try:
        kind = "ollama" if config.is_ollama_config(config.get_model_config(model)) else "cloud"
    except Exception as exc:  # noqa: BLE001 - an unreadable model config means no photos
        _log.warning("chat_attachment_model_config_failed exc=%s", type(exc).__name__)
        return _NO_IMAGES
    per_image = IMAGE_TOKENS[kind]
    long_edge = MODEL_IMAGE_LONG_EDGE_OLLAMA if kind == "ollama" else MODEL_IMAGE_LONG_EDGE_CLOUD
    images: list[ModelImage] = []
    ids: list[str] = []
    for att in photos:
        if len(images) >= MAX_IMAGES_PER_REQUEST:
            break
        first_of_turn = not images and att.current
        if not first_of_turn and (len(images) + 1) * per_image > IMAGE_BUDGET_SHARE * budget_tokens:
            break
        try:
            mime, data = _model_copy_cached(att, long_edge)
        except Exception as exc:  # noqa: BLE001 - one bad photo must not fail the turn
            _log.warning(
                "chat_attachment_model_copy_failed id=%s exc=%s", att.id, type(exc).__name__
            )
            continue
        images.append(ModelImage(mime_type=mime, data_b64=base64.b64encode(data).decode("ascii")))
        ids.append(att.id)
    return ImageSelection(images, len(images) * per_image, ids)


def _question_words(question: str) -> set[str]:
    return set(question_words(question))


def _around_words(para: str, words: set[str], *, max_tokens: int) -> str:
    """The part of a too long paragraph that holds the most of ``words``.

    Its beginning when that holds as many; text from a PDF often has no blank line, so a
    whole bill can be one paragraph.
    """

    def held(part: str) -> int:
        return len(words & {m.lower() for m in WORD.findall(part)})

    beginning = truncate_text(para, max_tokens)
    matches = [m for m in WORD.finditer(para) if m.group().lower() in words]
    size = max_tokens * 4  # as ``truncate_text`` counts
    best, best_held = beginning, held(beginning)
    for match in matches:
        start = max(0, min(match.start() - size // 4, len(para) - size))
        end = start + size
        # Whole words at both edges.
        if start:
            space = re.compile(r"\s").search(para, start, match.start())
            start = space.end() if space else match.start()
        part = para[start:end]
        if end < len(para) and not para[end].isspace():
            whole = part.rsplit(maxsplit=1)[0]
            part = whole if start + len(whole) >= match.end() else part
        if held(part) > best_held:
            best, best_held = part.strip(), held(part)
    return best


def select_passages(text: str, question: str, *, max_tokens: int) -> str:
    """The parts of a long text that best match the question, in their original order.

    For an attachment that is not indexed yet (its first turn). Paragraphs are split on
    blank lines and scored by how many distinct question words they hold; the best are kept
    until ``max_tokens``. No index and no model call. Nothing matches: an empty string.
    """
    words = _question_words(question)
    if not words or max_tokens <= 0 or not text:
        return ""
    scored: list[tuple[int, int, str]] = []
    for pos, para in enumerate(p.strip() for p in re.split(r"\n\s*\n", text)):
        if not para:
            continue
        lowered = set(m.lower() for m in WORD.findall(para))
        hits = len(words & lowered)
        if hits:
            scored.append((hits, pos, para))
    scored.sort(key=lambda s: (-s[0], s[1]))
    kept: list[tuple[int, str]] = []
    used = 0
    for _hits, pos, para in scored:
        cost = estimate_tokens(para)
        if used + cost > max_tokens:
            if not kept:
                kept.append((pos, _around_words(para, words, max_tokens=max_tokens)))
            break
        kept.append((pos, para))
        used += cost
    kept.sort()
    return "\n\n".join(p for _pos, p in kept)


def one_line_name(filename: str) -> str:
    """The filename as a single line: control and line-separator characters out, at most 120."""
    flat = "".join(
        " " if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") else c for c in filename
    )
    return (" ".join(flat.split()))[:120] or "file"


def beginning_and_passages(text: str, question: str, *, max_tokens: int) -> str:
    """A long text cut to its beginning plus the later parts that match the question."""
    begin_room = int(max_tokens * BEGINNING_SHARE)
    beginning = truncate_text(text, begin_room)
    if max_tokens - begin_room <= 0:
        return beginning
    passages = select_passages(text[len(beginning) :], question, max_tokens=max_tokens - begin_room)
    return beginning + PASSAGES_SEPARATOR + passages if passages else beginning


def copy_bound_rows(
    ms,
    *,
    user_id: str,
    conversation_id: str,
    message_map: Mapping[str, str],
    ids: Sequence[str] | None = None,
) -> dict[str, str]:
    """Copy the member's attachment rows bound to ``message_map``'s keys onto its values.

    LUM-1014: a replaced question keeps its chips and the new version gets its own, and a
    fork copies the path's rows into the new chat. A copy shares ``stored_path`` (and
    ``filed_at``, so nothing is filed twice); every column but the ids and times is copied
    (``_COPY_COLS``). ``ids`` limits the copy to those rows (a replace copies only the
    files the member sent again). Owner-keyed: another member's rows never match, and the
    ``message_map`` keys come from the caller's own messages.

    Only **bound** rows are copied, and a bound row is ``status = 'ready'`` by construction
    (``_check_ids_state`` refuses to bind anything else), so ``status``, ``read_attempt``
    and ``read_started_at`` are copied as a finished read, never a half-read row. A change
    that lets an unfinished row bind must revisit this helper. Returns ``{old_id: new_id}``.
    """
    if not message_map:
        return {}
    sql = (
        # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
        "SELECT id, message_id FROM chat_attachments "
        "WHERE user_id = %s AND message_id = ANY(%s::uuid[])"
    )
    params: list[Any] = [user_id, list(message_map)]
    if ids is not None:
        sql += " AND id = ANY(%s::uuid[])"
        params.append(list(ids))
    # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
    sources = ms.fetch_all(sql + " ORDER BY created_at, id", tuple(params))
    cols = ", ".join(_COPY_COLS)
    copied: dict[str, str] = {}
    for src in sources:
        new_id = str(uuid.uuid4())
        ms.execute(
            # SCOPE-EXEMPT: chat_attachments is personal-only; the source row is the owner's.
            "INSERT INTO chat_attachments (id, conversation_id, message_id, " + cols + ") "
            "SELECT %s::uuid, %s::uuid, %s::uuid, " + cols + " FROM chat_attachments "
            "WHERE id = %s::uuid AND user_id = %s",
            (new_id, conversation_id, message_map[str(src["message_id"])], str(src["id"]), user_id),
        )
        copied[str(src["id"])] = new_id
    return copied


def bind_for_turn(
    *,
    ms,
    user_id: str,
    ids: Sequence[str],
    conversation_id: str,
    user_message_id: str,
    replaces_message_id: str | None = None,
) -> None:
    """Bind attachments to the question and file them in Library (inside ``begin_turn``).

    Called after the question row exists. Locks the rows, re-checks them (they may have
    changed since ``load_for_turn``), points them at the chat and the message, and for each
    one not yet filed whose suffix has an extractor enqueues the ``ingest_upload`` job. Any
    refusal raises, which rolls the question back too. A row whose ``message_id`` is still
    set belongs to a kept message: ``AttachmentAlreadySent`` — except (LUM-1014) a row bound
    to ``replaces_message_id``: the replaced question stays as an earlier version, so the
    row is **copied** onto the new question and the old one keeps its chip. A copy keeps
    ``filed_at``, so nothing is filed twice.
    """
    if not ids:
        return
    import services.batch_handlers  # noqa: F401 - registers the ``ingest_upload`` kind

    from services import batch_queue
    from services import ingest_progress

    # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
    found = ms.fetch_all(
        "SELECT id, status, conversation_id, message_id, stored_path, stored_suffix, "
        "original_filename, filed_at, kind, source FROM chat_attachments "
        # Locked in id order, so two turns naming the same files never deadlock.
        "WHERE id = ANY(%s::uuid[]) AND user_id = %s AND project_id IS NULL "
        "ORDER BY id FOR UPDATE",  # project rows are not composer rows (LUM-1040)
        (list(ids), user_id),
    )
    rows = {str(r["id"]): r for r in found}
    _check_ids_state(rows, ids, conversation_id)
    resent = [
        i
        for i in ids
        if replaces_message_id is not None
        and rows[i]["message_id"] is not None
        and str(rows[i]["message_id"]) == replaces_message_id
    ]
    sent = [i for i in ids if rows[i]["message_id"] is not None and i not in resent]
    if sent:
        raise AttachmentAlreadySent(sent)
    if resent:
        copy_bound_rows(
            ms,
            user_id=user_id,
            conversation_id=conversation_id,
            message_map={str(replaces_message_id): user_message_id},
            ids=resent,
        )
    unbound = [i for i in ids if i not in resent]
    if unbound:
        ms.execute(
            "UPDATE chat_attachments SET conversation_id = %s::uuid, message_id = %s::uuid "
            "WHERE id = ANY(%s::uuid[]) AND user_id = %s",
            (conversation_id, user_message_id, unbound, user_id),
        )
    extractors = config.get_extractors() or {}
    for attachment_id in unbound:
        row = rows[attachment_id]
        if row["source"] == "library":
            continue  # a Library document is already filed; never file or unlink it
        if row["filed_at"] is not None or not row["stored_path"]:
            continue
        if row["stored_suffix"] not in extractors:
            continue  # nothing can read it in Library (photo reading is off): not filed
        stored_name = Path(row["stored_path"]).name
        job_id = batch_queue.enqueue(
            user_id=user_id,
            kind="ingest_upload",
            payload={
                "stored_path": row["stored_path"],
                "file_id": stored_name.split("_", 1)[0],
                "original_filename": row["original_filename"],
            },
        )
        # No SSE: it would announce the job before this transaction commits (and for
        # nothing on a rollback). The Library page's poll shows the queued job.
        ingest_progress.update_ingest_job_progress(
            job_id=job_id, user_id=user_id, stage="queued", emit_sse=False
        )
        ms.execute(
            "UPDATE chat_attachments SET ingest_job_id = %s, filed_at = NOW() "
            "WHERE id = %s::uuid AND user_id = %s",
            (job_id, attachment_id, user_id),
        )


def ids_of_question(user_id: str, conversation_id: str, message_id: str) -> list[str]:
    """The attachments on one of the member's questions, to send them again with it (LUM-1126)."""
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
        "SELECT id FROM chat_attachments WHERE user_id = %s AND conversation_id = %s::uuid "
        "AND message_id = %s::uuid AND project_id IS NULL ORDER BY created_at, id",
        (user_id, conversation_id, message_id),
    )
    return [str(r["id"]) for r in rows]


def message_attachments(
    user, conversation_id: str, message_ids: Sequence[str]
) -> dict[str, list[MessageAttachmentDTO]]:
    """The read model: each message's attachments with their Library state, owner only.

    ``document_id`` is resolved for this reader at read time (never stored as a grant).
    ``library`` is decided in this order: removed, never filed, a visible Library document
    (kept), a dead job (failed), a pending or running job (filing), otherwise not filed (a
    job that is done with no Library row, or a pruned job). A Library attachment
    (``source = 'library'``, LUM-1030) is decided first: ``kept`` while its document is
    visible to this reader, else ``removed`` (never ``not_filed``, though it has no
    ``filed_at``).
    """
    if not message_ids:
        return {}
    from services.document_scope import resolve_citation_documents

    ms = config.get_metadata_store()
    # SCOPE-EXEMPT: chat_attachments is personal-only (no scope column); keyed to the owner.
    rows = ms.fetch_all(
        "SELECT a.id, a.message_id, a.original_filename, a.kind, a.stored_path, a.filed_at, "
        "a.removed_from_library, a.source, a.document_id, j.status AS job_status "
        "FROM chat_attachments a "
        "LEFT JOIN user_batch_jobs j ON j.id = a.ingest_job_id AND j.user_id = a.user_id "
        "WHERE a.user_id = %s AND a.conversation_id = %s::uuid "
        "AND a.message_id = ANY(%s::uuid[]) ORDER BY a.created_at, a.id",
        (user.user_id, conversation_id, list(message_ids)),
    )
    docs: dict = {}
    keys = [
        (r["stored_path"], "personal", user.user_id)
        for r in rows
        if r["stored_path"] and r["filed_at"] is not None and not r["removed_from_library"]
    ]
    if keys:
        try:
            docs = resolve_citation_documents(user, keys)
        except Exception as exc:  # noqa: BLE001 - a lookup failure must not fail the chat read
            _log.warning("chat_attachment_document_lookup_failed exc=%s", type(exc).__name__)
    visible_library: set[int] = set()
    library_ids = [int(r["document_id"]) for r in rows if r["source"] == "library"]
    if library_ids:
        try:
            visible_library = set(visible_documents(user, library_ids))
        except Exception as exc:  # noqa: BLE001 - a failure leaves them reading "removed"
            _log.warning("chat_attachment_document_lookup_failed exc=%s", type(exc).__name__)
    out: dict[str, list[MessageAttachmentDTO]] = {}
    for r in rows:
        doc_id = (
            docs.get((r["stored_path"], "personal", user.user_id)) if r["stored_path"] else None
        )
        if r["source"] == "library":
            if int(r["document_id"]) in visible_library:
                library, doc_id = "kept", int(r["document_id"])
            else:
                library, doc_id = "removed", None
        elif r["removed_from_library"]:
            library, doc_id = "removed", None
        elif r["filed_at"] is None:
            library, doc_id = "not_filed", None
        elif doc_id is not None:
            library = "kept"
        elif r["job_status"] == "dead":
            library = "failed"
        elif r["job_status"] in ("pending", "running"):
            library = "filing"
        else:
            library = "not_filed"
        out.setdefault(str(r["message_id"]), []).append(
            MessageAttachmentDTO(
                attachment_id=str(r["id"]),
                filename=r["original_filename"],
                kind=r["kind"],
                document_id=doc_id,
                library=library,
                source=r["source"],
            )
        )
    return out
