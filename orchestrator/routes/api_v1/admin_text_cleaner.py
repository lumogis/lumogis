# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Admin text cleaner: status and Turn on / Turn off (LUM-1124).

Same shape as web search's routes. No confirmation is asked for: nothing leaves this computer
when it is on.
"""

from __future__ import annotations

from auth import UserContext
from authz import require_admin
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import BackgroundTasks
from fastapi import Depends
from fastapi import status
from fastapi.responses import JSONResponse
from models.api_v1 import AdminTextCleanerStatus
from models.api_v1 import AdminTextCleanerToggleResponse
from routes.api_v1._toggle_refusal import TOGGLE_RESPONSES
from routes.api_v1._toggle_refusal import refuse

from services import graph_toggle
from services import text_cleaner_toggle

router = APIRouter(
    prefix="/api/v1/admin/text-cleaner",
    tags=["v1-admin-text-cleaner"],
    dependencies=[Depends(require_admin)],
)


@router.get("", response_model=AdminTextCleanerStatus)
def get_text_cleaner_status() -> AdminTextCleanerStatus:
    return AdminTextCleanerStatus(**text_cleaner_toggle.status())


@router.post(
    "/enable",
    response_model=AdminTextCleanerToggleResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses=TOGGLE_RESPONSES,
    dependencies=[Depends(require_same_origin)],
)
def enable_text_cleaner(
    background: BackgroundTasks,
    user: UserContext = Depends(require_admin),
) -> AdminTextCleanerToggleResponse | JSONResponse:
    try:
        text_cleaner_toggle.enable(actor=user.user_id)
    except graph_toggle.ToggleError as exc:
        return refuse(exc)
    background.add_task(text_cleaner_toggle.run, "start")
    return AdminTextCleanerToggleResponse(state="starting")


@router.post(
    "/disable",
    response_model=AdminTextCleanerToggleResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses=TOGGLE_RESPONSES,
    dependencies=[Depends(require_same_origin)],
)
def disable_text_cleaner(
    background: BackgroundTasks,
    user: UserContext = Depends(require_admin),
) -> AdminTextCleanerToggleResponse | JSONResponse:
    try:
        text_cleaner_toggle.disable(actor=user.user_id)
    except graph_toggle.ToggleError as exc:
        return refuse(exc)
    background.add_task(text_cleaner_toggle.run, "stop")
    return AdminTextCleanerToggleResponse(state="stopping")
