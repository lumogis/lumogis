# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Files and photos attached in a chat — ``/api/v1/chat/attachments`` (LUM-1017).

Every route is scoped to the caller. A row that is not the caller's answers 404
``attachment_not_found``, so existence is never revealed. There is deliberately no file
route: thumbnails come from a local object URL in the browser, and a saved message links
to the Library document.
"""

from __future__ import annotations

import logging
import uuid

from auth import UserContext
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import File
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi import UploadFile
from fastapi import status
from models.api_v1 import ChatAttachmentResponse

import config
from services import chat_attachments as svc

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/chat/attachments",
    tags=["v1-chat-attachments"],
    dependencies=[Depends(require_user)],
)


def _detail(code: str) -> dict[str, str]:
    return {"error": code}


def _attachment_uuid(raw: str) -> str:
    try:
        return str(uuid.UUID(raw))
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_detail("invalid_attachment_id"),
        ) from exc


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail=_detail("attachment_not_found")
    )


def to_response(row: svc.AttachmentRow) -> ChatAttachmentResponse:
    """The member-facing view of a row (never the stored path or the text itself)."""
    return ChatAttachmentResponse(
        attachment_id=row.id,
        filename=row.original_filename,
        kind=row.kind,  # type: ignore[arg-type]
        mime_type=row.mime_type,
        size_bytes=row.size_bytes,
        status=row.status,  # type: ignore[arg-type]
        error=row.error,  # type: ignore[arg-type]
        has_text=row.status == "ready" and bool(row.text),
        text_truncated=row.text_truncated,
        ocr_pages_skipped=row.ocr_pages_skipped,
        pages_read_limit=(
            config.get_chat_attachment_ocr_max_pages() if row.ocr_pages_skipped > 0 else None
        ),
    )


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ChatAttachmentResponse,
    responses={
        401: {"description": "Unauthenticated"},
        413: {"description": "file_too_large or image_too_large"},
        415: {"description": "unsupported_type or unsupported_image"},
        422: {"description": "file_required"},
        429: {"description": "too_many_pending"},
        507: {"description": "storage_full"},
        500: {"description": "store_failed"},
    },
    summary="Attach a file or photo to a chat (stored and read in the background)",
)
async def upload_chat_attachment(
    request: Request,
    file: UploadFile | None = File(None),
    user: UserContext = Depends(require_user),
) -> ChatAttachmentResponse:
    if file is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=_detail("file_required")
        )
    try:
        content_length = int(request.headers.get("content-length", ""))
    except ValueError:
        content_length = None
    try:
        row = await svc.create(user_id=user.user_id, file=file, content_length=content_length)
    except svc.TooManyPending as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=_detail("too_many_pending")
        ) from exc
    except svc.AttachmentUploadError as exc:
        raise HTTPException(status_code=exc.http_status, detail=_detail(exc.code)) from exc
    return to_response(row)


@router.get(
    "/{attachment_id}",
    response_model=ChatAttachmentResponse,
    responses={404: {"description": "attachment_not_found"}},
    summary="Poll one attachment",
)
def get_chat_attachment(
    attachment_id: str, user: UserContext = Depends(require_user)
) -> ChatAttachmentResponse:
    aid = _attachment_uuid(attachment_id)
    try:
        return to_response(svc.get_for_poll(user.user_id, aid))
    except svc.AttachmentNotFound as exc:
        raise _not_found() from exc


@router.delete(
    "/{attachment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        404: {"description": "attachment_not_found"},
        409: {"description": "attachment_sent"},
    },
    summary="Remove an attachment that was never sent",
)
def delete_chat_attachment(
    attachment_id: str, user: UserContext = Depends(require_user)
) -> Response:
    aid = _attachment_uuid(attachment_id)
    try:
        svc.delete_unsent(user.user_id, aid)
    except svc.AttachmentNotFound as exc:
        raise _not_found() from exc
    except svc.AttachmentAlreadySent as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=_detail("attachment_sent")
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{attachment_id}/retry",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ChatAttachmentResponse,
    responses={
        404: {"description": "attachment_not_found"},
        409: {"description": "not_failed or not_retryable"},
    },
    summary="Read a failed attachment again",
)
def retry_chat_attachment(
    attachment_id: str, user: UserContext = Depends(require_user)
) -> ChatAttachmentResponse:
    aid = _attachment_uuid(attachment_id)
    try:
        return to_response(svc.retry(user.user_id, aid))
    except svc.AttachmentNotFound as exc:
        raise _not_found() from exc
    except svc.AttachmentNotRetryable as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=_detail("not_retryable")
        ) from exc
    except svc.AttachmentNotFailed as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=_detail("not_failed")
        ) from exc
