# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Data endpoints: /ingest, /search, /session/end, /entities/extract, /entities."""

import logging
from pathlib import Path
from typing import List
from typing import Optional

from auth import UserContext
from auth import get_user
from authz import require_admin
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from models.sessions import SessionMessage
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import ValidationError
from pydantic import field_validator
from services.batch_queue import enqueue
from services.ingest import enqueue_library_rescan
from services.search import semantic_search
from visibility import not_hidden_sql
from visibility import visible_filter

import config
from services import family_folder
from services import family_sync

_ALLOWED_SCOPE_FILTERS = {None, "personal", "shared", "system"}


def _coerce_scope_filter(value: Optional[str]) -> Optional[str]:
    """Validate a `?scope=` query-string value before passing to visible_filter.

    The helper itself raises ValueError on unknown scope strings; we
    convert that into a 400 here so HTTP callers get a clean error
    rather than a 500. Empty string and missing param both mean "no
    narrowing" → returns the household union.
    """
    if value is None or value == "":
        return None
    if value not in _ALLOWED_SCOPE_FILTERS:
        raise HTTPException(
            status_code=400,
            detail=f"scope must be one of personal|shared|system, got {value!r}",
        )
    return value


_log = logging.getLogger(__name__)

router = APIRouter()


class RescanRequest(BaseModel):
    """Rescan takes no folder; an unknown field is a 422 (LUM-884)."""

    model_config = ConfigDict(extra="forbid")

    # LUM-891: remove documents whose files are missing and that were kept because there
    # were so many. Has no effect until an admin has decided about the family folder.
    confirm_removals: bool = False


@router.post("/ingest")
def rescan_endpoint(
    body: RescanRequest | None = None,
    user: UserContext = Depends(require_admin),
):
    """Admin-only Rescan of the configured library folders.

    Takes no folder argument (LUM-884): folders come from ``INGEST_PATHS`` /
    ``FILESYSTEM_ROOT`` only, and documents are filed under the configured
    library owner, otherwise under the calling admin.

    Also re-reads files an older ingest pipeline indexed, once (LUM-972): the
    start-up scan does not; this admin action does.

    Once an admin has decided about the family folder, Rescan compares every library
    folder with the documents: new, changed, renamed and deleted files (LUM-891).
    """
    layout = family_folder.load_layout()
    if layout is not None:
        folders = [r for r in layout.roots if Path(r).is_dir()]
        if not folders:
            raise HTTPException(status_code=409, detail="no_library_folders")
        queued = family_sync.request_sync(
            reread_older=True, confirm_removals=bool(body and body.confirm_removals)
        )
        return {
            "status": "rescan queued",
            "roots": folders if queued else [],
            "already_queued": [] if queued else folders,
            "user_id": layout.settings.owner_user_id,
        }
    owner = config.get_ingest_paths_owner_user_id() or user.user_id
    configured = config.get_configured_ingest_paths()
    if not any(Path(p).is_dir() for p in configured):
        _log.warning("Rescan refused: no library folder exists (%d configured)", len(configured))
        raise HTTPException(status_code=409, detail="no_library_folders")
    result = enqueue_library_rescan(owner_user_id=owner, reread_older=True)
    return {
        "status": "rescan queued",
        "roots": result.queued,
        "already_queued": result.already_queued,
        "user_id": owner,
    }


@router.get("/search")
def search_endpoint(
    q: str,
    limit: int = 5,
    scope: Optional[str] = Query(default=None, regex="^(personal|shared|system)$"),
    user: UserContext = Depends(require_user),
):
    """Semantic search across the household-visible document corpus.

    Default visibility (no `?scope=`) returns the household union
    (personal-mine + shared + system); narrow with `?scope=personal`,
    `?scope=shared`, or `?scope=system`. Per the headline-test invariant
    (plan §2.8): when an admin calls `?scope=personal`, the visibility
    helper still ANDs in `user_id = $admin_id` — admins do NOT get
    cross-user personal visibility on this surface.
    """
    results = semantic_search(
        q, limit=limit, user_id=user.user_id, scope_filter=_coerce_scope_filter(scope)
    )
    return [r.model_dump(exclude={"rerank_score", "point_id"}) for r in results]


class SessionEndRequest(BaseModel):
    session_id: str
    messages: List[SessionMessage]

    @field_validator("session_id")
    @classmethod
    def session_id_must_be_uuid_v4(cls, value: str) -> str:
        import uuid

        try:
            parsed = uuid.UUID(value)
        except ValueError as exc:
            raise ValueError("invalid_session_id") from exc
        if parsed.version != 4:
            raise ValueError("invalid_session_id")
        return str(parsed)


# Follow-up (LUM-1139), not done here: retire this route. Lumogis Web no longer calls it
# (ADR 281); the e2e ``session-harness.ts`` and ``scripts/demo-session-seed.sh`` still do.
# Retiring it needs a handler, or a clean failure, for ``session_end`` jobs already queued
# (as ADR 281 did for ``chat_summary`` on rollback). The owner rule lives in the job and in
# ``store_session``, never here: a 404 for a foreign id would tell the caller it exists.
@router.post("/session/end")
def session_end(body: SessionEndRequest, request: Request):
    user_id = get_user(request).user_id

    try:
        enqueue(
            user_id=user_id,
            kind="session_end",
            payload={
                "session_id": body.session_id,
                "messages": [m.model_dump() for m in body.messages],
            },
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()) from exc
    except ValueError as exc:
        if str(exc) == "invalid_session_id":
            raise HTTPException(
                status_code=422,
                detail={"error": "invalid_session_id"},
            ) from exc
        raise
    return {"status": "session end queued", "session_id": body.session_id}


class EntityExtractRequest(BaseModel):
    text: str
    evidence_id: str
    evidence_type: str = "SESSION"


@router.post("/entities/extract")
def entities_extract(body: EntityExtractRequest, request: Request):
    """Extract entities from arbitrary text and store them asynchronously.

    evidence_type must be SESSION or DOCUMENT.
    evidence_id is the session UUID or file_path that serves as provenance.
    """
    user_id = get_user(request).user_id

    try:
        enqueue(
            user_id=user_id,
            kind="entities_extract",
            payload={
                "text": body.text,
                "evidence_id": body.evidence_id,
                "evidence_type": body.evidence_type,
            },
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()) from exc
    return {"status": "extraction queued", "evidence_id": body.evidence_id}


@router.get("/entities")
def list_entities(
    request: Request,
    type: Optional[str] = Query(
        default=None, description="Filter by entity_type (e.g. Person, ORG)"
    ),
    scope: Optional[str] = Query(
        default=None,
        regex="^(personal|shared|system)$",
        description="Narrow to one scope; default is household union.",
    ),
    limit: int = Query(default=20, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    """Return known entities, optionally filtered by type and/or scope.

    Default visibility = household union via :func:`visibility.visible_filter`
    (personal-mine + shared + system). The headline-test invariant
    applies: admins requesting `?scope=personal` see only their OWN
    personal entities, not cross-user personal data.

    Ordered by mention_count descending. Paginated via limit/offset.
    Used by the dashboard Entities panel.
    """
    import logging as _logging

    _log = _logging.getLogger(__name__)

    user = get_user(request)
    ms = config.get_metadata_store()
    where_clause, where_params = visible_filter(user, _coerce_scope_filter(scope))
    # LUM-966: an entry the caller hid stays out of the dashboard Entities panel.
    hidden_clause, hidden_params = not_hidden_sql(user.user_id)
    where_clause = f"{where_clause} AND {hidden_clause}"
    where_params = (*where_params, *hidden_params)

    try:
        if type:
            rows = ms.fetch_all(
                "SELECT name, entity_type, mention_count, aliases, context_tags, scope "
                "FROM entities "
                f"WHERE {where_clause} AND upper(entity_type) = upper(%s) "
                "ORDER BY mention_count DESC "
                "LIMIT %s OFFSET %s",
                (*where_params, type, limit, offset),
            )
        else:
            rows = ms.fetch_all(
                "SELECT name, entity_type, mention_count, aliases, context_tags, scope "
                "FROM entities "
                f"WHERE {where_clause} "
                "ORDER BY mention_count DESC "
                "LIMIT %s OFFSET %s",
                (*where_params, limit, offset),
            )
    except Exception as exc:
        _log.warning("list_entities: DB query failed — %s", exc)
        return []

    return [
        {
            "name": r["name"],
            "entity_type": r["entity_type"],
            "mention_count": r["mention_count"],
            "aliases": r["aliases"],
            "context_tags": r["context_tags"],
            "scope": r.get("scope", "personal"),
        }
        for r in rows
    ]
