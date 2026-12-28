# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``POST /api/v1/house/conversation`` and ``GET /api/v1/house/speaker/check`` (LUM-907).

Called only by Lumogis's Home Assistant component, with a speaker token (``lspk_``). The
middleware (``auth._check_speaker_bearer``) is the gate; both handlers also check the surface it
sets, so a skipped middleware branch cannot open them to a member's JWT. A valid request always
gets a 200 with something to say, so Home Assistant speaks even when Lumogis cannot answer.
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter
from fastapi import Request
from fastapi.responses import JSONResponse
from models.speaker import SpeakerTurnIn
from pydantic import ValidationError
from rate_limit import RequestRateLimiter
from services.house.connection import house_available
from services.speaker import CONTRACT_VERSION
from services.speaker import SURFACE
from services.speaker import TURNS_PER_MINUTE
from services.speaker import turn
from starlette.concurrency import run_in_threadpool

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/house", tags=["house-speaker"])

MAX_BODY_BYTES = 16 * 1024
_limiter = RequestRateLimiter(max_requests=TURNS_PER_MINUTE, window_seconds=60.0)


def _token(request: Request):
    """The verified speaker token, or ``None`` when this request did not come through the gate."""
    user = getattr(request.state, "user", None)
    token = getattr(request.state, "speaker_token", None)
    if token is None or user is None or getattr(user, "surface", None) != SURFACE:
        return None
    return token


def _unauthorised() -> JSONResponse:
    return JSONResponse(status_code=401, content={"error": "speaker_token_required"})


@router.get("/speaker/check")
def speaker_check(request: Request):
    """Does this token work, and which request contract does Core speak? (The setup check.)"""
    if _token(request) is None:
        return _unauthorised()
    try:
        house = bool(house_available())
    except Exception:  # noqa: BLE001 - a settings read error is "not available", not a failed check
        house = False
    return {"ok": True, "house": house, "contract": CONTRACT_VERSION}


@router.post("/conversation")
async def speaker_conversation(request: Request):
    token = _token(request)
    if token is None:
        return _unauthorised()
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return JSONResponse(status_code=413, content={"error": "too_large"})
    # Read in chunks and stop at the cap: a chunked upload has no
    # Content-Length, and ``request.body()`` would buffer all of it.
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return JSONResponse(status_code=413, content={"error": "too_large"})
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not _limiter.check(token.id):
        return JSONResponse(status_code=429, content={"error": "rate_limited"})
    try:
        body = SpeakerTurnIn.model_validate(json.loads(raw))
    except (ValueError, ValidationError, RecursionError):
        return JSONResponse(status_code=422, content={"error": "invalid_request"})
    out = await run_in_threadpool(turn.run_turn, body, token)
    return out
