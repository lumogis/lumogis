# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/house/camera-events/*``: the picture of, or the link to, one camera event.

Plain ``def`` handlers, so the reads run in the thread pool. Every answer is ``no-store``.
Both are reads sent as POST, so that the event id stays in the body and out of access logs.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TypeVar

from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Response
from models.api_v1 import CameraEventLink
from models.api_v1 import CameraEventRequest
from services.house import pictures
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/house/camera-events", tags=["house"], dependencies=[Depends(require_user)]
)

_NO_STORE = {"Cache-Control": "no-store"}
_T = TypeVar("_T")


def _failed(status: int, code: str) -> HTTPException:
    # The web client reads ``detail.code``.
    return HTTPException(status_code=status, detail={"code": code}, headers=_NO_STORE)


def _read(read: Callable[[str], _T], event_id: str) -> _T:
    try:
        return read(event_id)
    except pictures.PictureGone:
        raise _failed(404, "picture_gone") from None
    except HouseNotConnected:
        raise _failed(404, "house_off") from None
    except HouseBusy:
        _log.info("house pictures: busy")
        raise _failed(503, "cameras_busy") from None
    except HouseReadError as exc:
        _log.warning("house pictures: read failed (%s)", exc.code)
        raise _failed(503, "cameras_unavailable") from None


@router.post(
    "/picture",
    response_class=Response,
    responses={
        200: {"content": {"image/jpeg": {}, "image/webp": {}}, "description": "The event's picture"}
    },
    summary="One camera event's picture, read from Frigate now",
)
def camera_event_picture(ask: CameraEventRequest) -> Response:
    """A read, sent as POST: Caddy and uvicorn log URLs, and the event id is never logged."""
    body, media_type = _read(pictures.picture, ask.event_id)
    return Response(
        content=body,
        media_type=media_type,
        headers={**_NO_STORE, "X-Content-Type-Options": "nosniff"},
    )


@router.post(
    "/link",
    response_model=CameraEventLink,
    summary="Where Frigate shows one camera event",
)
def camera_event_link(ask: CameraEventRequest, response: Response) -> CameraEventLink:
    """A read, sent as POST: Caddy and uvicorn log URLs, and the event id is never logged."""
    response.headers.update(_NO_STORE)
    return CameraEventLink(url=_read(pictures.link, ask.event_id))
