# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/house/automations`` — the press on "Save automation" (ADR 454).

Any signed-in member. The request repeats what the card showed; all of it is checked again on
fresh facts (``services.house.automations``), so a made-up request saves nothing a card could
not. An error body carries a ``code`` and nothing else.
"""

from __future__ import annotations

from auth import get_user
from authz import require_user
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from models.house_automations import SaveAutomationRequest
from models.house_automations import SaveAutomationResponse
from rate_limit import RequestRateLimiter
from services.house import automations
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError

router = APIRouter(
    prefix="/api/v1/house",
    tags=["v1-house"],
    dependencies=[Depends(require_user)],
)

_save_limiter = RequestRateLimiter(max_requests=10, window_seconds=60.0)


def _error(status: int, code: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code})


def _limit(request: Request) -> None:
    if not _save_limiter.check(get_user(request).user_id):
        raise _error(429, "rate_limited")


@router.post(
    "/automations",
    response_model=SaveAutomationResponse,
    dependencies=[Depends(require_same_origin), Depends(_limit)],
)
def save_automation(body: SaveAutomationRequest, request: Request) -> SaveAutomationResponse:
    try:
        result = automations.save(get_user(request).user_id, body.id, body.automation, body.lines)
    except automations.SaveError as exc:
        raise _error(exc.status, exc.code) from None
    except HouseNotConnected:
        raise _error(409, "house_not_connected") from None
    except HouseReadError:
        raise _error(503, "home_assistant_unreachable") from None
    except HouseBusy:
        raise _error(503, "house_busy") from None
    return SaveAutomationResponse(result=result)
