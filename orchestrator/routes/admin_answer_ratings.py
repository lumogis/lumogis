# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``GET /api/v1/admin/answer-ratings``: thumbs per model, counts only (LUM-1047).

Returns model ids and counts. No member ids, message text or conversation ids leave Core:
the Web resolves friendly model names itself.
"""

from __future__ import annotations

import logging

from authz import require_admin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import status
from models.api_v1 import AnswerRatingCount
from models.api_v1 import AnswerRatingsResponse

from services import conversations as conv_svc

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/answer-ratings",
    tags=["admin-answer-ratings"],
    dependencies=[Depends(require_admin)],
)


@router.get("", response_model=AnswerRatingsResponse)
def answer_ratings() -> AnswerRatingsResponse:
    """Up and down counts per model, added up across every member and every version."""
    try:
        rows = conv_svc.answer_rating_counts()
    except Exception as exc:  # a database without migration 095 lands here too
        _log.warning("admin.answer_ratings: failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "ratings_unavailable"},
        ) from exc
    return AnswerRatingsResponse(models=[AnswerRatingCount(**r) for r in rows])
