# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Push document ingest — ``POST /api/v1/ingest/upload``."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Literal

from auth import UserContext
from authz import require_family_access
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import File
from fastapi import Form
from fastapi import Header
from fastapi import HTTPException
from fastapi import UploadFile
from fastapi import status
from models.api_v1 import IngestBatchSummaryResponse
from models.api_v1 import IngestJobProgressResponse
from models.api_v1 import IngestLimitsResponse
from models.api_v1 import IngestUploadQueuedResponse
from services.upload_storage import UploadTooLarge
from services.upload_storage import safe_stored_basename
from services.upload_storage import sanitize_upload_basename
from services.upload_storage import stored_upload_path
from services.upload_storage import stream_to_path

import config

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/ingest",
    tags=["v1-ingest"],
    dependencies=[Depends(require_user)],
)


# Aliases kept for callers that imported the route's private names (LUM-1017 lifted them).
_sanitize_upload_basename = sanitize_upload_basename
_stored_upload_path = stored_upload_path


@router.post(
    "/upload",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=IngestUploadQueuedResponse,
    responses={
        401: {"description": "Unauthenticated"},
        403: {"description": "`destination` is `family` and the caller has no Family access"},
        413: {"description": "Payload too large"},
        415: {"description": "Unsupported extension"},
        422: {"description": "Missing file"},
        500: {"description": "Enqueue failure"},
    },
    summary="Upload a document for queued ingest",
)
async def upload_ingest_file(
    file: UploadFile = File(...),
    user: UserContext = Depends(require_user),
    batch_id_header: str | None = Header(None, alias="X-Lumogis-Batch-Id"),
    destination: Literal["personal", "family"] = Form("personal"),
) -> IngestUploadQueuedResponse:
    """Stream upload to persistent storage and enqueue ``ingest_upload`` batch work.

    ``destination=family`` shares the document with the household once it has been read;
    the default keeps it in the caller's own documents.
    """
    if destination == "family":
        require_family_access(user)  # before anything is stored
    if file.filename is None and file.size in (None, 0):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="file is required",
        )

    ext = Path(file.filename or "").suffix.lower()
    extractors = config.get_extractors()
    if ext not in extractors:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"unsupported file extension: {ext or '(none)'}",
        )

    file_id = uuid.uuid4().hex
    basename = safe_stored_basename(file.filename)
    dest = stored_upload_path(user_id=user.user_id, file_id=file_id, basename=basename)
    max_bytes = config.get_inbox_max_file_bytes()

    try:
        total = await stream_to_path(file, dest, max_bytes=max_bytes)
    except UploadTooLarge as exc:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="file exceeds maximum upload size",
        ) from exc
    except Exception as exc:
        _log.exception("upload write failed for user=%s", user.user_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="failed to store upload",
        ) from exc

    if total == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="file is required",
        )

    try:
        from services.batch_queue import enqueue

        from services import batch_handlers as _batch_handlers_registered  # noqa: F401
        from services import ingest_progress as ip

        batch_id: str | None = None
        if batch_id_header is not None:
            try:
                batch_id = ip.validate_batch_id(batch_id_header)
            except ValueError as exc:
                dest.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="invalid X-Lumogis-Batch-Id",
                ) from exc

        payload: dict[str, object] = {
            "stored_path": str(dest),
            "file_id": file_id,
            # Postgres takes no NUL characters in the queued payload.
            "original_filename": (file.filename or "").replace("\x00", "")[:512],
        }
        if batch_id is not None:
            payload["batch_id"] = batch_id
        if destination == "family":
            payload["share_with_family"] = True

        job_id = enqueue(
            user_id=user.user_id,
            kind="ingest_upload",
            payload=payload,
        )
        ip.update_ingest_job_progress(
            job_id=job_id,
            user_id=user.user_id,
            stage="queued",
        )
    except HTTPException:
        raise
    except Exception as exc:
        dest.unlink(missing_ok=True)
        _log.exception("ingest_upload enqueue failed for user=%s", user.user_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="failed to queue ingest",
        ) from exc

    return IngestUploadQueuedResponse(file_id=file_id, job_id=job_id)


_LIMITS_IMAGE_EXTENSIONS = [".jpg", ".jpeg", ".png", ".webp"]
_LIMITS_IMAGE_MIME_TYPES = ["image/jpeg", "image/png", "image/webp"]


@router.get(
    "/limits",
    response_model=IngestLimitsResponse,
    responses={401: {"description": "Unauthenticated"}},
    summary="What a file picker may offer (types and size limits)",
)
def get_ingest_limits(user: UserContext = Depends(require_user)) -> IngestLimitsResponse:
    """One answer for the Library picker and the chat attachment picker (LUM-1017)."""
    from services.chat_attachments import MAX_ATTACHMENTS_PER_MESSAGE

    from services import image_prepare

    extractors = config.get_extractors() or {}
    return IngestLimitsResponse(
        max_file_bytes=config.get_inbox_max_file_bytes(),
        max_image_bytes=config.get_chat_attachment_max_image_bytes(),
        max_image_pixels=image_prepare.MAX_IMAGE_PIXELS,
        document_extensions=sorted(k for k in extractors if k not in _LIMITS_IMAGE_EXTENSIONS),
        image_extensions=list(_LIMITS_IMAGE_EXTENSIONS),
        image_mime_types=list(_LIMITS_IMAGE_MIME_TYPES),
        ocr_enabled=config.is_extractor_ocr_enabled()
        and all(ext in extractors for ext in _LIMITS_IMAGE_EXTENSIONS),
        max_attachments_per_message=MAX_ATTACHMENTS_PER_MESSAGE,
        chat_ocr_max_pages=config.get_chat_attachment_ocr_max_pages(),
    )


@router.get(
    "/jobs/{job_id}",
    response_model=IngestJobProgressResponse,
    responses={
        401: {"description": "Unauthenticated"},
        404: {"description": "Job not found"},
    },
    summary="Poll ingest job progress",
)
def get_ingest_job_progress(
    job_id: int,
    user: UserContext = Depends(require_user),
) -> IngestJobProgressResponse:
    from services import ingest_progress as ip

    row = ip.get_ingest_job_row(job_id=job_id, user_id=user.user_id)
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="job not found")
    return IngestJobProgressResponse.model_validate(ip.job_row_to_progress_response(row))


@router.get(
    "/batches/{batch_id}",
    response_model=IngestBatchSummaryResponse,
    responses={
        401: {"description": "Unauthenticated"},
        400: {"description": "Invalid batch id"},
    },
    summary="Poll multi-file upload batch counters",
)
def get_ingest_batch_summary(
    batch_id: str,
    user: UserContext = Depends(require_user),
) -> IngestBatchSummaryResponse:
    from services import ingest_progress as ip

    try:
        summary = ip.get_ingest_batch_summary(batch_id=batch_id, user_id=user.user_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid batch_id",
        ) from exc
    return IngestBatchSummaryResponse.model_validate(summary)
