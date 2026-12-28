# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Admin in-app update: ``/api/v1/admin/update`` (LUM-1088).

``GET`` answers what the Software updates card needs (release notes, whether this
install can update itself and, if not, why); ``GET /run`` is the poll target and
reads local files only; ``POST`` (admin + same-origin) asks stack-control to launch
the updater. Every error body of the POST is an ``AppUpdateError``: the panel
switches on a code, not on prose.
"""

from __future__ import annotations

import logging

from auth import UserContext
from authz import require_admin
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import status
from fastapi.responses import JSONResponse
from models.api_v1 import AdminAppUpdateState
from models.api_v1 import AppUpdateError
from models.api_v1 import AppUpdateRunResponse
from models.api_v1 import AppUpdateStartRequest
from models.api_v1 import AppUpdateStartResponse

from services import app_update

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/update",
    tags=["v1-admin-update"],
    dependencies=[Depends(require_admin)],
)


@router.get("", response_model=AdminAppUpdateState)
def get_update_state() -> AdminAppUpdateState:
    return app_update.build_state()


@router.get("/run", response_model=AppUpdateRunResponse)
def get_update_run() -> AppUpdateRunResponse:
    return AppUpdateRunResponse(run=app_update.read_run())


def _error(http_status: int, error: AppUpdateError) -> JSONResponse:
    return JSONResponse(status_code=http_status, content=error.model_dump())


_START_RESPONSES: dict = {
    409: {"model": AppUpdateError, "description": "Refused, target changed, or in progress."},
    502: {"model": AppUpdateError, "description": "stack-control answered but did not start it."},
    503: {"model": AppUpdateError, "description": "stack-control could not be reached."},
}


@router.post(
    "",
    response_model=AppUpdateStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses=_START_RESPONSES,
    dependencies=[Depends(require_same_origin)],
)
def start_update(
    body: AppUpdateStartRequest,
    user: UserContext = Depends(require_admin),
) -> AppUpdateStartResponse | JSONResponse:
    try:
        run_id = app_update.start(body.target_version, actor=user.user_id)
    except app_update.InProgress:
        return _error(status.HTTP_409_CONFLICT, AppUpdateError(code="in_progress"))
    except app_update.Refused as exc:
        return _error(status.HTTP_409_CONFLICT, AppUpdateError(code=exc.code))  # type: ignore[arg-type]
    except app_update.TargetChanged as exc:
        return _error(
            status.HTTP_409_CONFLICT,
            AppUpdateError(code="target_changed", latest_version=exc.latest_version),
        )
    except app_update.LaunchFailed as exc:
        if exc.code == "no_stack_control":
            return _error(
                status.HTTP_503_SERVICE_UNAVAILABLE, AppUpdateError(code="no_stack_control")
            )
        return _error(
            status.HTTP_502_BAD_GATEWAY,
            AppUpdateError(code="launch_failed", detail_code=exc.detail_code),
        )
    return AppUpdateStartResponse(run_id=run_id)
