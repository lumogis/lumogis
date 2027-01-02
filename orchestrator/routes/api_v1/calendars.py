# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/calendars``: check a calendar, then add it.

Listing, renaming, pausing, reading now and removing are the ``/sources`` routes. No
answer carries a link, a password or words from the calendar server.

OpenAPI: no docstrings on the handlers (FastAPI copies them into the document).
"""

from __future__ import annotations

import logging

from auth import UserContext
from authz import require_user
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Response
from models.calendars import CalendarCheckRequest
from models.calendars import CalendarCheckResponse
from models.calendars import CalendarCreated
from models.calendars import CalendarCreateRequest
from rate_limit import RequestRateLimiter

from services import calendars

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/me/calendars",
    tags=["v1-me-calendars"],
    dependencies=[Depends(require_user), Depends(require_same_origin)],
)

# Both routes make outbound requests with what the member typed.
_limiter = RequestRateLimiter(max_requests=10, window_seconds=60.0)


def _limit(user: UserContext) -> None:
    if not _limiter.check(user.user_id):
        raise HTTPException(status_code=429, detail={"code": "rate_limited"})


def _at_cap(user_id: str) -> bool:
    from routes.signals import _source_cap
    from routes.signals import _source_count

    try:
        return _source_count(user_id) >= _source_cap()
    except Exception as exc:  # noqa: BLE001 - a resource guard must not block a create
        _log.warning("source_cap_check_failed reason=%s", type(exc).__name__)
        return False


@router.post("/check", response_model=CalendarCheckResponse)
def check_calendar(
    body: CalendarCheckRequest,
    user: UserContext = Depends(require_user),
) -> CalendarCheckResponse:
    _limit(user)
    return calendars.check(user.user_id, body.access)


@router.post("", status_code=201, response_model=CalendarCreated)
def create_calendar(
    body: CalendarCreateRequest,
    response: Response,
    user: UserContext = Depends(require_user),
) -> CalendarCreated:
    _limit(user)
    try:
        made = calendars.add(
            user.user_id,
            body.access,
            body.name,
            at_cap=lambda: _at_cap(user.user_id),
            replaces=body.replaces,
        )
    except calendars.NoSuchCalendar:
        raise HTTPException(status_code=404, detail={"code": "not_found"}) from None
    except calendars.AlreadyAdded:
        raise HTTPException(status_code=409, detail={"code": "already_added"}) from None
    except calendars.CalendarRefused as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code}) from None
    except calendars.SourceCapReached:
        raise HTTPException(status_code=422, detail={"code": "source_cap_reached"}) from None
    except calendars.CouldNotSave:
        raise HTTPException(status_code=500, detail={"code": "could_not_save"}) from None
    if made.replaced:
        response.status_code = 200
    return made
