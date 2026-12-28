# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What a speaker asked an admin's phone to approve: open it, approve it, decline it (LUM-907).

Signed-in members only. A request is visible only to its candidates (enabled admins): anyone else
gets the same 404 as for an id that does not exist, so a request's existence never leaks.
"""

from __future__ import annotations

from auth import get_user
from authz import require_user
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi.responses import JSONResponse
from models.speaker import SpeakerRequestOpen
from models.speaker import SpeakerRequestsOpen
from models.speaker import SpeakerRequestView
from services.speaker import requests as speaker_requests

router = APIRouter(
    prefix="/api/v1/speaker-requests",
    tags=["speaker-requests"],
    dependencies=[Depends(require_user)],
)


def _reply(acted: speaker_requests.Acted) -> JSONResponse:
    return JSONResponse(status_code=acted.status, content=acted.body)


@router.get("", response_model=SpeakerRequestsOpen)
def list_open_requests(request: Request) -> SpeakerRequestsOpen:
    """For the line in Lumogis Web. Empty, not 403, for anyone who may answer nothing."""
    return SpeakerRequestsOpen(
        requests=[
            SpeakerRequestOpen(id=str(row["id"]), expires_at=row["expires_at"])
            for row in speaker_requests.open_for(get_user(request).user_id)
        ]
    )


@router.get("/{request_id}", response_model=SpeakerRequestView)
def get_request(request_id: str, request: Request) -> SpeakerRequestView:
    view = speaker_requests.get_for_member(request_id, get_user(request).user_id)
    if view is None:
        raise HTTPException(status_code=404, detail="not_found")
    return view


@router.post("/{request_id}/approve", dependencies=[Depends(require_same_origin)])
def approve(request_id: str, request: Request) -> JSONResponse:
    return _reply(speaker_requests.approve(request_id, get_user(request).user_id))


@router.post("/{request_id}/decline", dependencies=[Depends(require_same_origin)])
def decline(request_id: str, request: Request) -> JSONResponse:
    return _reply(speaker_requests.decline(request_id, get_user(request).user_id))
