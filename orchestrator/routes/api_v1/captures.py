# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Phase-5 capture endpoints — 5B CRUD + **5C attachments** + **5D transcribe**.

Every capture is a note that chat can use (LUM-977). Each write commits through
``services.captures`` and then syncs chat recall once through
``services.capture_recall``. ``POST …/index`` is retired.

Route ordering: FastAPI matches routes in declaration order, so the literal
paths (/text, /upload, /older-notes) are declared before the ``/{id}`` group.
"""

from __future__ import annotations

import json
import logging
from typing import Literal
from typing import Optional

import psycopg2
from actions.audit import write_audit
from auth import UserContext
from authz import require_family_access
from authz import require_user
from fastapi import APIRouter
from fastapi import BackgroundTasks
from fastapi import Depends
from fastapi import File
from fastapi import Form
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi import UploadFile
from fastapi import status
from fastapi.responses import FileResponse
from models.actions import AuditEntry
from models.api_v1 import CaptureAttachmentSummary
from models.api_v1 import CaptureCreated
from models.api_v1 import CaptureCreateRequest
from models.api_v1 import CaptureDetail
from models.api_v1 import CaptureLinksReadResponse
from models.api_v1 import CaptureListResponse
from models.api_v1 import CapturePatchRequest
from models.api_v1 import CaptureTextRequest
from models.api_v1 import CaptureTranscribeRequest
from models.api_v1 import CaptureTranscriptSummary
from models.api_v1 import NoteLearnResponse
from models.api_v1 import OlderNotesAnswer
from models.api_v1 import OlderNotesOffer
from ports.metadata_store import MetadataStore
from ports.metadata_store import PoolExhaustedError
from rate_limit import RequestRateLimiter
from services.privacy_mode import PrivacyLevelUnreadable
from services.speech_to_text import SttDisabled
from services.speech_to_text import SttProcessingError
from services.speech_to_text import SttValidationError
from starlette.concurrency import run_in_threadpool

import config
from services import capture_recall
from services import captures as capture_svc
from services import media_storage
from services import note_learn
from services import note_links
from services import upload_storage

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/captures",
    tags=["v1-captures"],
    dependencies=[Depends(require_user)],
)

_COMMON_LIVE = {401: {"description": "Unauthenticated"}}
_COMMON_INDEX = {
    401: {"description": "Unauthenticated"},
    404: {"description": "Capture not found"},
    409: {"description": "capture_indexed — every note is already in chat"},
}
_STT_413 = getattr(status, "HTTP_413_CONTENT_TOO_LARGE", 413)
_STT_422 = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)
_ATTACHMENT_LIVE = {
    **_COMMON_LIVE,
    404: {"description": "Not found"},
    413: {"description": "File too large"},
    415: {"description": "MIME type not in allowlist"},
}


def _not_implemented():
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail={"error": "not_implemented", "since_phase": 5},
    )


def _sync_recall(ms: MetadataStore, user_id: str, capture_id: str) -> None:
    """Sync chat recall after a committed write.

    Never fails the request: the row is already marked ``catching_up``, so the
    sweep finishes whatever this could not.
    """
    try:
        capture_recall.sync_note_recall(ms, user_id=user_id, capture_id=capture_id)
    except Exception:  # noqa: BLE001
        _log.exception("capture recall sync failed capture_id=%s", capture_id)


def _schedule_links(ms: MetadataStore, user_id: str, capture_id: str) -> None:
    """Queue the read of the pages behind the note's links after a committed save.

    Never fails the request (``schedule_link_read`` never raises; this guards the import
    and any surprise): the next save, or "Read the page", schedules again.
    """
    try:
        note_links.schedule_link_read(ms, user_id=user_id, capture_id=capture_id)
    except Exception as exc:  # noqa: BLE001
        _log.warning(
            "capture link schedule failed capture_id=%s error=%s", capture_id, type(exc).__name__
        )


#: "Read the page" presses per member per minute.
_link_read_limiter = RequestRateLimiter(max_requests=10, window_seconds=60)


def _auto_transcribe(user_id: str, capture_id: str, attachment_id: str) -> None:
    """Transcribe a new recording after the upload response. Never raises.

    A plain ``def``: Starlette runs it in the threadpool. Not durable: a restart
    leaves no transcript, and ``POST …/transcribe`` retries.
    """
    ms = config.get_metadata_store()
    try:
        capture_svc.transcribe_attachment(
            ms, user_id=user_id, capture_id=capture_id, attachment_id=attachment_id
        )
    except SttDisabled:
        _log.info("auto-transcribe skipped: speech-to-text is off capture_id=%s", capture_id)
        return
    except Exception as exc:  # noqa: BLE001
        _log.warning(
            "auto-transcribe failed capture_id=%s attachment_id=%s error=%s",
            capture_id,
            attachment_id,
            type(exc).__name__,
        )
        return
    _sync_recall(ms, user_id, capture_id)


# ── Create / alias routes (fixed paths first) ─────────────────────────


@router.post(
    "",
    response_model=CaptureCreated,
    status_code=status.HTTP_201_CREATED,
    responses={
        **_COMMON_LIVE,
        200: {
            "description": "Replay — same client_id and no content (whatever the note holds now), "
            "or same client_id and same content"
        },
        201: {"description": "Created"},
        409: {"description": "Idempotency key conflict — same client_id with different content"},
        422: {"description": "Validation error"},
    },
    summary="Create a capture (canonical)",
)
def create_capture(
    request: Request,
    body: CaptureCreateRequest,
    response: Response,
    user: UserContext = Depends(require_user),
):
    """Create a note. Chat can use it as soon as it is saved.

    ``client_id`` in the body is the wire name for the client-generated
    UUID (``local_capture_id``). Same ``client_id`` and no content → 200
    replay with the original ``capture_id``, whatever the note holds now;
    same ``client_id`` with different content → 409.
    """
    if body.destination == "family":
        if getattr(request.state, "phone_key", False):
            # A phone key saves to its owner's own notes only (LUM-978).
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail={"error": "own_notes_only"}
            )
        require_family_access(user)
    ms = config.get_metadata_store()
    out, code = capture_svc.create_capture(ms, user_id=user.user_id, body=body)
    if code == status.HTTP_201_CREATED:
        _sync_recall(ms, user.user_id, out.capture_id)
        _schedule_links(ms, user.user_id, out.capture_id)
    response.status_code = code
    return out


@router.post(
    "/text",
    response_model=CaptureCreated,
    status_code=status.HTTP_201_CREATED,
    responses={
        **_COMMON_LIVE,
        200: {"description": "Idempotent replay"},
        201: {"description": "Created"},
        409: {"description": "Idempotency key conflict"},
        422: {"description": "Validation error"},
    },
    summary="Create a capture — text alias (backward-compat)",
)
def create_capture_text(
    body: CaptureTextRequest,
    response: Response,
    user: UserContext = Depends(require_user),
):
    """Thin alias for ``POST /api/v1/captures`` — same handler, same response.

    Exists for backward-compatibility with Phase-0 stubs. Do not diverge
    the behaviour from the canonical create route (plan §12.4).
    """
    if body.scope != "personal":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "capture_scope_not_supported"},
        )
    ms = config.get_metadata_store()
    canonical = CaptureCreateRequest(
        text=body.text,
        title=body.title,
        url=None,
        client_id=None,
        tags=body.tags,
    )
    out, code = capture_svc.create_capture(ms, user_id=user.user_id, body=canonical)
    if code == status.HTTP_201_CREATED:
        _sync_recall(ms, user.user_id, out.capture_id)
        _schedule_links(ms, user.user_id, out.capture_id)
    response.status_code = code
    return out


@router.post(
    "/upload",
    status_code=status.HTTP_501_NOT_IMPLEMENTED,
    responses={
        501: {"description": "Deprecated upload surface — use POST /captures/{id}/attachments"}
    },
    summary="Legacy upload stub (501)",
    include_in_schema=True,
)
def capture_upload_stub():
    """Permanently 501.

    Clients must use ``POST /api/v1/captures/{id}/attachments`` (multipart,
    after capture create). This stub is kept so existing OpenAPI snapshots
    do not drift (plan §12.4 "POST /upload" note).
    """
    _not_implemented()


# ── List ──────────────────────────────────────────────────────────────


@router.get(
    "",
    response_model=CaptureListResponse,
    responses={
        **_COMMON_LIVE,
        422: {"description": "Invalid scope or search query"},
    },
    summary="List my captures (paginated)",
)
def list_captures(
    user: UserContext = Depends(require_user),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    scope: Optional[Literal["personal", "shared", "system"]] = Query(
        default=None,
        description="MVP: only personal captures exist; shared/system return an empty page.",
    ),
    status: Optional[list[Literal["pending", "failed", "indexed"]]] = Query(
        default=None,
        description="Filter to these statuses; omit for all. The inbox passes "
        "pending+failed (LUM-606).",
    ),
    q: Optional[str] = Query(
        default=None,
        max_length=200,
        description="Search the notes: part of a word in the title, text, url or a "
        "voice transcript. At least 2 characters.",
    ),
):
    """Return summary rows for the authenticated user's captures.

    Ordered pinned first, then newest edit (``updated_at DESC``), with or
    without ``q``. Use ``limit`` / ``offset`` for pagination (plan §12.4).
    ``status`` (repeatable) restricts the set. ``q`` matches part of a word, any
    case, taken literally; search results are not ranked.
    """
    if q is not None:
        # Postgres text cannot hold NUL, so it can never match.
        q = q.replace("\x00", "").strip()
        if len(q) < 2:
            raise HTTPException(status_code=422, detail={"error": "query_too_short"})
    ms = config.get_metadata_store()
    items, total = capture_svc.list_captures(
        ms,
        user_id=user.user_id,
        scope=scope,
        limit=limit,
        offset=offset,
        status_filter=list(status) if status else None,
        q=q,
    )
    return CaptureListResponse(captures=items, total=total, limit=limit, offset=offset)


# ── Older notes (declared before ``/{capture_id}``) ───────────────────


@router.get(
    "/older-notes",
    response_model=OlderNotesOffer,
    responses=_COMMON_LIVE,
    summary="Count my older notes that are not in chat yet",
)
def get_older_notes(user: UserContext = Depends(require_user)):
    """Notes from before notes went into chat by themselves, still on offer."""
    ms = config.get_metadata_store()
    return OlderNotesOffer(count=capture_recall.older_notes_count(ms, user_id=user.user_id))


@router.post(
    "/older-notes",
    response_model=OlderNotesOffer,
    responses={**_COMMON_LIVE, 422: {"description": "Validation error"}},
    summary="Answer the older-notes offer",
)
def answer_older_notes(
    body: OlderNotesAnswer,
    background: BackgroundTasks,
    user: UserContext = Depends(require_user),
):
    """Use all my older notes in chat, or keep them out. Returns rows changed."""
    ms = config.get_metadata_store()
    count = capture_recall.answer_older_notes(
        ms, user_id=user.user_id, use_in_chat=body.use_in_chat
    )
    if body.use_in_chat and count:
        # One batch now; the periodic sweep drains the rest.
        background.add_task(capture_recall.sweep_recall_catch_up, user_id=user.user_id)
    return OlderNotesOffer(count=count)


# ── Per-capture CRUD ──────────────────────────────────────────────────


@router.get(
    "/{capture_id}",
    response_model=CaptureDetail,
    responses={**_COMMON_LIVE, 404: {"description": "Capture not found"}},
    summary="Get capture detail",
)
def get_capture(capture_id: str, user: UserContext = Depends(require_user)):
    """Return full capture with nested attachment and transcript summaries."""
    ms = config.get_metadata_store()
    return capture_svc.get_capture(ms, user_id=user.user_id, capture_id=capture_id)


@router.patch(
    "/{capture_id}",
    response_model=CaptureDetail,
    responses={
        **_COMMON_LIVE,
        404: {"description": "Capture not found"},
        422: {"description": "Validation error"},
    },
    summary="Update a capture",
)
def patch_capture(
    capture_id: str, body: CapturePatchRequest, user: UserContext = Depends(require_user)
):
    """Update a note's ``text``, ``title``, ``url``, ``tags``, ``in_chat`` or ``pinned``.

    The save always commits. ``recall_state`` is ``catching_up`` when chat could
    not be updated yet. Switching ``in_chat`` off also removes household copies.
    """
    ms = config.get_metadata_store()
    switched = capture_svc.patch_capture(ms, user_id=user.user_id, capture_id=capture_id, body=body)
    if switched:
        write_audit(
            AuditEntry(
                action_name="capture_chat_switch",
                connector="memory",
                mode="sync",
                input_summary=json.dumps({"capture_id": capture_id}),
                result_summary=json.dumps({"in_chat": body.in_chat}),
                user_id=user.user_id,
            ),
        )
    _sync_recall(ms, user.user_id, capture_id)
    # Before the answer's own read, so it already carries ``links_pending`` and the
    # first-link rows.
    _schedule_links(ms, user.user_id, capture_id)
    return capture_svc.get_capture(ms, user_id=user.user_id, capture_id=capture_id)


@router.delete(
    "/{capture_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        **_COMMON_LIVE,
        404: {"description": "Capture not found"},
        503: {"description": "note_delete_unavailable — nothing was deleted"},
    },
    summary="Delete a capture",
)
def delete_capture(capture_id: str, user: UserContext = Depends(require_user)):
    """Delete the note everywhere: chat recall, household copies, the capture,
    its attachments, transcripts and media files.
    """
    ms = config.get_metadata_store()
    try:
        capture_recall.delete_note(ms, user_id=user.user_id, capture_id=capture_id)
    except capture_recall.RecallDeleteUnavailable as exc:
        # No ``message`` key: Web would show its generic fallback instead.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "note_delete_unavailable"},
        ) from exc


# ── Attachments ───────────────────────────────────────────────────────


@router.post(
    "/{capture_id}/attachments",
    status_code=status.HTTP_201_CREATED,
    response_model=CaptureAttachmentSummary,
    responses={
        **_ATTACHMENT_LIVE,
        200: {"description": "Idempotent replay — same client_attachment_id"},
        201: {"description": "Created"},
        422: {"description": "Validation error"},
    },
    summary="Upload an attachment (multipart)",
)
async def upload_attachment(
    request: Request,
    capture_id: str,
    response: Response,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    client_attachment_id: Optional[str] = Form(default=None),
    user: UserContext = Depends(require_user),
):
    """Store an image or audio file for an existing capture.

    Multipart form fields (plan §12.4):
    - ``file`` — binary upload.
    - ``client_attachment_id`` — optional; client-side ``local_attachment_id``
      for idempotent replay (same triple ``(user_id, capture_id,
      client_attachment_id)`` → 200 with existing attachment).

    MIME allowlist: ``image/jpeg``, ``image/png``, ``image/webp``,
    ``audio/webm``, ``audio/mp4``, ``audio/mpeg``, ``audio/wav``.
    Size limits: images 10 MiB, audio 25 MiB (plan §12.2).

    A new recording is transcribed automatically after the response. A phone
    key (``capture:write``) may add photos only.
    """
    if getattr(request.state, "phone_key", False) and not (file.content_type or "").startswith(
        "image/"
    ):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail={"error": "photos_only"},
        )
    ms = config.get_metadata_store()
    limit = media_storage.max_upload_bytes(file.content_type)
    try:
        body = await upload_storage.read_capped(file, max_bytes=limit)
    except upload_storage.UploadTooLarge as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail={"error": "file_too_large", "limit_bytes": limit},
        ) from exc
    # Threadpool: the insert waits on the capture row lock while a sync embeds.
    out, code = await run_in_threadpool(
        capture_svc.add_capture_attachment,
        ms,
        user_id=user.user_id,
        capture_id=capture_id,
        content=body,
        mime_type=file.content_type,
        original_filename=file.filename,
        client_attachment_id=client_attachment_id,
    )
    if code == status.HTTP_201_CREATED and out.attachment_type == "audio":
        background.add_task(_auto_transcribe, user.user_id, capture_id, out.id)
    response.status_code = code
    return out


@router.get(
    "/{capture_id}/attachments/{attachment_id}",
    response_class=FileResponse,
    responses={
        **_COMMON_LIVE,
        404: {"description": "Attachment not found"},
    },
    summary="Download an attachment (authenticated)",
)
def download_attachment(
    capture_id: str,
    attachment_id: str,
    user: UserContext = Depends(require_user),
):
    """Stream the attachment binary with ``require_user`` auth.

    No anonymous static URLs (plan §12.2).
    """
    ms = config.get_metadata_store()
    path, mime, dl_name = capture_svc.get_attachment_download(
        ms,
        user_id=user.user_id,
        capture_id=capture_id,
        attachment_id=attachment_id,
    )
    if not path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "attachment_not_found"},
        )
    return FileResponse(
        path,
        media_type=mime,
        filename=dl_name,
        content_disposition_type="attachment",
    )


@router.delete(
    "/{capture_id}/attachments/{attachment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        **_COMMON_LIVE,
        404: {"description": "Attachment or capture not found"},
    },
    summary="Delete an attachment",
)
def delete_attachment(
    capture_id: str,
    attachment_id: str,
    user: UserContext = Depends(require_user),
):
    """Remove attachment metadata, transcript rows, and on-disk file."""
    ms = config.get_metadata_store()
    capture_svc.delete_capture_attachment(
        ms,
        user_id=user.user_id,
        capture_id=capture_id,
        attachment_id=attachment_id,
    )
    _sync_recall(ms, user.user_id, capture_id)


# ── Transcription + Index ─────────────────────────────────────────────


@router.post(
    "/{capture_id}/transcribe",
    response_model=CaptureTranscriptSummary,
    responses={
        **_COMMON_LIVE,
        404: {"description": "Capture, attachment, or blob missing"},
        422: {"description": "No pending audio or attachment is not audio"},
        503: {"description": "STT disabled or processing error"},
    },
    summary="Transcribe an audio attachment",
)
async def transcribe_capture(
    capture_id: str,
    body: CaptureTranscribeRequest,
    user: UserContext = Depends(require_user),
):
    """Call the SpeechToText foundation for an audio attachment.

    ``attachment_id`` in the body targets one attachment; omit to pick the
    first audio attachment (by ``created_at``) that lacks a **complete**
    transcript with non-empty text. Idempotent: repeats return the stored row
    without re-invoking STT. With speech-to-text off nothing is persisted; a
    processing error leaves a ``failed`` row that a retry updates.
    """
    ms = config.get_metadata_store()
    aid = body.attachment_id.strip() if body.attachment_id else None
    try:
        out = await run_in_threadpool(
            capture_svc.transcribe_attachment,
            ms,
            user_id=user.user_id,
            capture_id=capture_id,
            attachment_id=aid,
        )
    except SttDisabled as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except SttValidationError as exc:
        sc = (
            _STT_413
            if exc.code == "stt_audio_too_large"
            else (
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
                if exc.code == "stt_bad_mime"
                else (
                    status.HTTP_400_BAD_REQUEST if exc.code == "stt_duration_exceeded" else _STT_422
                )
            )
        )
        raise HTTPException(
            status_code=sc,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except SttProcessingError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": exc.code, "message": exc.message},
        ) from exc

    await run_in_threadpool(_sync_recall, ms, user.user_id, capture_id)
    return out


@router.post(
    "/{capture_id}/learn",
    response_model=NoteLearnResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **_COMMON_LIVE,
        404: {"description": "Capture not found"},
        409: {"description": "note_is_checklist — Lumogis does not learn from checklists"},
        503: {"description": "note_learn_unavailable — the store could not be reached"},
    },
    summary="Learn from this note",
)
def post_capture_learn(capture_id: str, user: UserContext = Depends(require_user)):
    """Pick out the people, organisations, projects and ideas in the note, in the background.

    Answers at once; ``learn_status`` on the note tells how it went.
    """
    ms = config.get_metadata_store()
    try:
        outcome = note_learn.queue_note_learn(ms, user_id=user.user_id, capture_id=capture_id)
    except note_learn.NoteIsChecklist as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail={"error": "note_is_checklist"}
        ) from exc
    except (psycopg2.Error, PoolExhaustedError) as exc:
        _log.warning("capture learn failed capture_id=%s error=%s", capture_id, type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "note_learn_unavailable"},
        ) from exc
    write_audit(
        AuditEntry(
            action_name="capture_learn",
            connector="memory",
            mode="sync",
            input_summary=json.dumps({"capture_id": capture_id}),
            result_summary=json.dumps({"status": outcome}),
            user_id=user.user_id,
        ),
    )
    return NoteLearnResponse(status=outcome)


@router.post(
    "/{capture_id}/links/{link_id}/read",
    response_model=CaptureLinksReadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **_COMMON_LIVE,
        404: {"description": "capture_not_found or link_not_found"},
        429: {"description": "rate_limited — too many presses"},
        503: {"description": "note_links_unavailable — the store or the privacy level"},
    },
    summary="Read the page behind one link of a note",
)
def post_capture_link_read(
    capture_id: str, link_id: str, user: UserContext = Depends(require_user)
):
    """Read the page behind **this** link now, in the background ("Read the page").

    The member's own choice for that one link, like opening it in a browser: it also
    reads a link that looks private or one-time. Answers at once; the note's ``links``
    tell how it went.
    """
    if not _link_read_limiter.check(user.user_id):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail={"error": "rate_limited"}
        )
    ms = config.get_metadata_store()
    try:
        outcome = note_links.request_read(
            ms, user_id=user.user_id, capture_id=capture_id, link_id=link_id
        )
    except (psycopg2.Error, PoolExhaustedError, PrivacyLevelUnreadable) as exc:
        _log.warning(
            "capture link read failed capture_id=%s error=%s", capture_id, type(exc).__name__
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "note_links_unavailable"},
        ) from exc
    return CaptureLinksReadResponse(status=outcome)


@router.post(
    "/{capture_id}/index",
    response_model=CaptureDetail,
    responses={
        **_COMMON_LIVE,
        **_COMMON_INDEX,
    },
    summary="Retired: add a capture to memory",
)
def post_capture_index(
    capture_id: str,
    user: UserContext = Depends(require_user),
):
    """Retired; answers 409 since LUM-977 step 2a: every note is already in chat.

    Only a capture an older Core wrote as ``pending`` or ``failed`` is switched
    into chat here.
    """
    ms = config.get_metadata_store()
    capture_svc.index_capture(ms, user_id=user.user_id, capture_id=capture_id)
    _sync_recall(ms, user.user_id, capture_id)
    return capture_svc.get_capture(ms, user_id=user.user_id, capture_id=capture_id)
