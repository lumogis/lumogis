# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Document library API — list, detail, delete, re-ingest (LUM-160)."""

from __future__ import annotations

import logging

from auth import UserContext
from authz import require_user
from fastapi import APIRouter
from fastapi import Body
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Path as PathParam
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi import status
from fastapi.responses import FileResponse
from models.api_v1 import DocumentDeleteResponse
from models.api_v1 import DocumentDetail
from models.api_v1 import DocumentListResponse
from models.api_v1 import DocumentSearchResponse
from models.api_v1 import ReingestQueuedResponse
from models.api_v1 import ReingestRequest
from models.api_v1 import ShareQueuedResponse
from models.api_v1 import UnreadFileListResponse
from services.document_purge import DocumentNotFoundError
from services.document_search import DocumentSearchUnavailable
from services.documents import DocumentListUnavailable
from services.documents import DocumentNotSharedError
from services.documents import SourceUnavailableError
from services.projects import ProjectNotFound

from services import document_search
from services import documents as doc_svc
from services import unread_files

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/documents",
    tags=["v1-documents"],
    dependencies=[Depends(require_user)],
)


def _parse_document_id(document_id: str) -> int:
    try:
        parsed = int(document_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_document_id"},
        ) from exc
    if parsed <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_document_id"},
        )
    return parsed


def _parse_limit(limit: int) -> int:
    if limit <= 0 or limit > 100:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_limit"},
        )
    return limit


@router.get("", response_model=DocumentListResponse)
def list_documents(
    user: UserContext = Depends(require_user),
    limit: int = 50,
    q: str | None = Query(default=None, max_length=200),
    offset: int = Query(default=0, ge=0, le=100_000),
    shared: bool = False,
) -> DocumentListResponse:
    lim = _parse_limit(limit)
    try:
        rows, has_more = doc_svc.list_document_page(
            user, limit=lim, offset=offset, q=q, shared_only=shared
        )
    except DocumentListUnavailable as exc:
        raise _search_error(status.HTTP_503_SERVICE_UNAVAILABLE, "documents_unavailable") from exc
    return DocumentListResponse(documents=rows, has_more=has_more)


_NO_STORE = {"Cache-Control": "no-store"}  # the answer names a member's own files


def _search_error(status_code: int, code: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"error": code}, headers=_NO_STORE)


# Declared before ``/{document_id}``, which would otherwise take ``search`` for an id.
@router.get("/search", response_model=DocumentSearchResponse)
def search_documents(
    request: Request,
    response: Response,
    q: str = Query(..., max_length=512),
    limit: int = Query(default=10, ge=1, le=50),
    project_id: str | None = None,
    user: UserContext = Depends(require_user),
) -> DocumentSearchResponse:
    """Find documents by name and by content, one row per document (LUM-173)."""
    response.headers.update(_NO_STORE)
    words = q.strip()
    if len(words) < 2:
        raise _search_error(status.HTTP_422_UNPROCESSABLE_ENTITY, "query_too_short")
    try:
        return document_search.search_documents(
            user,
            words,
            limit=limit,
            project_id=project_id,
            embedder_ready=bool(getattr(request.app.state, "embedding_ready", True)),
        )
    except ProjectNotFound as exc:
        raise _search_error(status.HTTP_404_NOT_FOUND, "project_not_found") from exc
    except DocumentSearchUnavailable as exc:
        raise _search_error(status.HTTP_503_SERVICE_UNAVAILABLE, "search_unavailable") from exc


# Also before ``/{document_id}``.
@router.get("/unread", response_model=UnreadFileListResponse)
def list_unread_files(
    response: Response,
    limit: int = Query(default=200, ge=1, le=10_000),
    user: UserContext = Depends(require_user),
) -> UnreadFileListResponse:
    """The member's files Lumogis has no document for, each with its reason."""
    response.headers.update(_NO_STORE)
    try:
        files, has_more = unread_files.list_page(user.user_id, limit)
    except Exception as exc:  # noqa: BLE001 - the text may name a file
        _log.warning("unread files not listed (%s)", type(exc).__name__)
        raise _search_error(
            status.HTTP_503_SERVICE_UNAVAILABLE, "unread_files_unavailable"
        ) from exc
    return UnreadFileListResponse(files=files, has_more=has_more)


@router.delete("/unread/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_unread_file(
    entry_id: int = PathParam(ge=1, le=2**63 - 1),
    user: UserContext = Depends(require_user),
) -> None:
    """Delete the member's own upload that gave no document."""
    try:
        unread_files.delete_upload(user.user_id, entry_id)
    except unread_files.UnreadFileError as exc:
        raise _search_error(exc.status_code, exc.code) from exc


@router.get("/{document_id}", response_model=DocumentDetail)
def get_document(
    document_id: str,
    user: UserContext = Depends(require_user),
) -> DocumentDetail:
    doc_id = _parse_document_id(document_id)
    try:
        return doc_svc.get_document(user, doc_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "document_not_found"},
        ) from exc


@router.get("/{document_id}/download", response_class=FileResponse)
def download_document(
    document_id: str,
    user: UserContext = Depends(require_user),
) -> FileResponse:
    """The file the document was read from, unchanged."""
    doc_id = _parse_document_id(document_id)
    try:
        path, name = doc_svc.original_file(user, doc_id)
    except DocumentNotFoundError as exc:
        raise _search_error(status.HTTP_404_NOT_FOUND, "document_not_found") from exc
    except SourceUnavailableError as exc:
        raise _search_error(status.HTTP_404_NOT_FOUND, "source_unavailable") from exc
    # Never a type the browser would show: an uploaded web page must not run on this address.
    return FileResponse(
        path, filename=name, media_type="application/octet-stream", headers=_NO_STORE
    )


@router.delete("/{document_id}", response_model=DocumentDeleteResponse)
def delete_document(
    document_id: str,
    user: UserContext = Depends(require_user),
) -> DocumentDeleteResponse:
    doc_id = _parse_document_id(document_id)
    try:
        result = doc_svc.delete_document(user.user_id, doc_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "document_not_found"},
        ) from exc
    if not result.postgres_deleted:
        # ``result.errors`` can hold database text: it goes in no answer.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "document_delete_unavailable"},
        )
    return DocumentDeleteResponse(
        document_id=doc_id,
        deleted=result.postgres_deleted,
        partial=result.partial,
        errors=result.errors,
    )


@router.post(
    "/{document_id}/reingest",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ReingestQueuedResponse,
)
def reingest_document(
    document_id: str,
    body: ReingestRequest | None = None,
    user: UserContext = Depends(require_user),
) -> ReingestQueuedResponse:
    doc_id = _parse_document_id(document_id)
    force = body.force if body is not None else False
    try:
        return doc_svc.reingest_document(user.user_id, doc_id, force=force)
    except DocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "document_not_found"},
        ) from exc
    except SourceUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "source_unavailable"},
        ) from exc


@router.post(
    "/{document_id}/publish",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ShareQueuedResponse,
)
def publish_document(
    document_id: str,
    body: dict = Body(default={}),
    user: UserContext = Depends(require_user),
) -> ShareQueuedResponse:
    """Share a personal document with the household (LUM-157).

    Owner-only, ``scope='personal'`` source (validated synchronously → 404 on a
    foreign/non-personal document; 400 on an invalid scope), then enqueues the
    background ``share_document`` projection job (→ 202 + job_id).
    """
    doc_id = _parse_document_id(document_id)
    scope = (body or {}).get("scope", "shared")
    if scope != "shared":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": "invalid_scope"},
        )
    try:
        return doc_svc.share_document(user.user_id, doc_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "document_not_found"},
        ) from exc
    except ValueError as exc:
        # LUM-724 D1: an external document. This is the THIRD publish door and
        # the one the web ShareToggle actually calls — it has no size branch, so
        # a guard placed only on the scope route would leave it open. Without
        # this mapping the refusal would surface as a 500.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "external_document", "message": str(exc)},
        ) from None


@router.delete(
    "/{document_id}/publish",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ShareQueuedResponse,
)
def unpublish_document(
    document_id: str,
    user: UserContext = Depends(require_user),
) -> ShareQueuedResponse:
    """Stop sharing a document with the household (LUM-157)."""
    doc_id = _parse_document_id(document_id)
    try:
        return doc_svc.unshare_document(user.user_id, doc_id)
    except (DocumentNotFoundError, DocumentNotSharedError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "document_not_found"},
        ) from exc
