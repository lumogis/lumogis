# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/research`` (LUM-48): stop a deep research run. Signed-in members only, no
device key (``auth._DEVICE_KEY_RULES`` names no path here)."""

from __future__ import annotations

from uuid import UUID

from auth import UserContext
from authz import require_user
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Response

from services import research_runs

router = APIRouter(
    prefix="/api/v1/research", tags=["research"], dependencies=[Depends(require_user)]
)


@router.post("/{run_id}/stop", status_code=204, dependencies=[Depends(require_same_origin)])
def stop_research(run_id: UUID, user: UserContext = Depends(require_user)):
    if not research_runs.stop(user.user_id, str(run_id)):
        raise HTTPException(404, detail={"error": "research_not_found"})
    return Response(status_code=204)
