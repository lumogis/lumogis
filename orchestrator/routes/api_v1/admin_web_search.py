# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Admin web search: status and Turn on / Turn off (LUM-56).

Same shape as the knowledge graph's routes: ``GET`` is read-only; ``POST /enable`` and
``POST /disable`` (admin + same-origin) write ``.env``, record the operation, answer
``202`` and then ask the stack-control sidecar to start or stop SearXNG in the background
(the sequence ends by recreating Core). Codes and booleans only — never URLs or secrets.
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
from models.api_v1 import AdminWebSearchStatus
from models.api_v1 import AdminWebSearchToggleRequest
from models.api_v1 import AdminWebSearchToggleResponse
from routes.api_v1._toggle_refusal import TOGGLE_RESPONSES
from routes.api_v1._toggle_refusal import refuse

from services import web_search
from services import web_search_toggle

router = APIRouter(
    prefix="/api/v1/admin/web-search",
    tags=["v1-admin-web-search"],
    dependencies=[Depends(require_admin)],
)


@router.get("", response_model=AdminWebSearchStatus)
def get_web_search_status() -> AdminWebSearchStatus:
    body = web_search_toggle.status()
    body["household_level_allows"] = web_search._lookup_allowed(None)
    return AdminWebSearchStatus(**body)


@router.post(
    "/enable",
    response_model=AdminWebSearchToggleResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses=TOGGLE_RESPONSES,
    dependencies=[Depends(require_same_origin)],
)
def enable_web_search(
    body: AdminWebSearchToggleRequest,
    background: BackgroundTasks,
    user: UserContext = Depends(require_admin),
) -> AdminWebSearchToggleResponse | JSONResponse:
    try:
        web_search_toggle.enable(confirm=body.confirm, actor=user.user_id)
    except web_search_toggle.ToggleError as exc:
        return refuse(exc)
    background.add_task(web_search_toggle.run, "start")
    return AdminWebSearchToggleResponse(state="starting")


@router.post(
    "/disable",
    response_model=AdminWebSearchToggleResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses=TOGGLE_RESPONSES,
    dependencies=[Depends(require_same_origin)],
)
def disable_web_search(
    background: BackgroundTasks,
    user: UserContext = Depends(require_admin),
) -> AdminWebSearchToggleResponse | JSONResponse:
    try:
        web_search_toggle.disable(actor=user.user_id)
    except web_search_toggle.ToggleError as exc:
        return refuse(exc)
    background.add_task(web_search_toggle.run, "stop")
    return AdminWebSearchToggleResponse(state="stopping")
