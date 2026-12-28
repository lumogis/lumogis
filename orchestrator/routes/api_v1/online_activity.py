# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/online-activity`` and ``/api/v1/admin/online-activity`` (LUM-1038).

The member route reads the caller's own week; the admin route returns online counts only
(no titles, kinds, times or local counts). Both are read-only. ``tz`` only selects a zone
for date arithmetic when the member has not saved one; a name over 64 characters is a 422,
any other unusable name is ignored (UTC).
"""

from __future__ import annotations

import logging
from dataclasses import asdict

from auth import get_user
from authz import require_admin
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import status
from models.api_v1 import HouseholdOnlineActivityResponse
from models.api_v1 import OnlineActivityResponse

from services import online_activity

_log = logging.getLogger(__name__)

me_router = APIRouter(
    prefix="/api/v1/me/online-activity",
    tags=["v1-online-activity"],
    dependencies=[Depends(require_user)],
)
admin_router = APIRouter(
    prefix="/api/v1/admin/online-activity",
    tags=["admin-online-activity"],
    dependencies=[Depends(require_admin)],
)


def _unavailable(exc: Exception) -> HTTPException:
    _log.warning("online_activity: read failed (%s)", type(exc).__name__)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"error": "online_activity_unavailable"},
    )


@me_router.get("", response_model=OnlineActivityResponse)
def get_my_online_activity(
    request: Request,
    week: int = Query(1, ge=0, le=online_activity.MAX_WEEK),
    tz: str | None = Query(None, max_length=64),
) -> OnlineActivityResponse:
    user = get_user(request)
    try:
        result = online_activity.member_week(user.user_id, week, browser_tz=tz)
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return OnlineActivityResponse(**asdict(result))


@admin_router.get("", response_model=HouseholdOnlineActivityResponse)
def get_household_online_activity(
    request: Request,
    week: int = Query(1, ge=0, le=online_activity.MAX_WEEK),
    tz: str | None = Query(None, max_length=64),
) -> HouseholdOnlineActivityResponse:
    user = get_user(request)
    try:
        result = online_activity.household_week(user.user_id, week, browser_tz=tz)
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return HouseholdOnlineActivityResponse(**asdict(result))
