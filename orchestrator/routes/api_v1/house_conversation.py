# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The speaker routes: ``conversation``, ``speaker/check`` (LUM-907), ``speak`` (LUM-1218) and
``automation`` (ADR 454).

All under ``/api/v1/house``, called only by Lumogis's Home Assistant component with a speaker
token (``lspk_``). The middleware (``auth._check_speaker_bearer``) is the gate; every handler
also checks the surface it sets, so a skipped middleware branch cannot open them to a member's
JWT. A valid conversation request always gets a 200 with something to say, so Home Assistant
speaks even when Lumogis cannot answer. ``speak`` turns text into sound and reads nothing about
the house; when it fails, the component falls back to another voice. ``automation`` hands over
the automation behind a one-time number, which only a member's press makes.
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter
from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.responses import Response
from models.speaker import SpeakerSpeakIn
from models.speaker import SpeakerTurnIn
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import ValidationError
from rate_limit import RequestRateLimiter
from services.house import automations
from services.house.connection import house_available
from services.speaker import CONTRACT_VERSION
from services.speaker import SPEAKER_USER_ID
from services.speaker import SURFACE
from services.speaker import TURNS_PER_MINUTE
from services.speaker import turn
from services.text_to_speech import TtsDisabled
from services.text_to_speech import TtsProcessingError
from services.text_to_speech import TtsValidationError
from services.text_to_speech import speak_text
from services.text_to_speech import voice_language
from starlette.concurrency import run_in_threadpool

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/house", tags=["house-speaker"])

MAX_BODY_BYTES = 16 * 1024
_limiter = RequestRateLimiter(max_requests=TURNS_PER_MINUTE, window_seconds=60.0)
# An answer is spoken in pieces, so one turn makes several requests.
_speak_limiter = RequestRateLimiter(max_requests=120, window_seconds=60.0)
# Longer than one piece takes to make, so someone else speaking doesn't cost the voice.
_SPEAK_WAIT_SEC = 6.0
# Only fetches that found nothing count: junk numbers never stand in the way of a real save.
_automation_limiter = RequestRateLimiter(max_requests=30, window_seconds=60.0)


class _AutomationTicket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


def _token(request: Request):
    """The verified speaker token, or ``None`` when this request did not come through the gate."""
    user = getattr(request.state, "user", None)
    token = getattr(request.state, "speaker_token", None)
    if token is None or user is None or getattr(user, "surface", None) != SURFACE:
        return None
    return token


def _unauthorised() -> JSONResponse:
    return JSONResponse(status_code=401, content={"error": "speaker_token_required"})


async def _read_body(request: Request) -> bytes | None:
    """The request body, or ``None`` when it is over the cap."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return None
    # Read in chunks and stop at the cap: a chunked upload has no
    # Content-Length, and ``request.body()`` would buffer all of it.
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code})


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
    raw = await _read_body(request)
    if raw is None:
        return JSONResponse(status_code=413, content={"error": "too_large"})
    if not _limiter.check(token.id):
        return JSONResponse(status_code=429, content={"error": "rate_limited"})
    try:
        body = SpeakerTurnIn.model_validate(json.loads(raw))
    except (ValueError, ValidationError, RecursionError):
        return JSONResponse(status_code=422, content={"error": "invalid_request"})
    out = await run_in_threadpool(turn.run_turn, body, token)
    return out


@router.post("/speak", response_class=Response)
async def speaker_speak(request: Request):
    """One piece of an answer as ``audio/wav`` in the household voice."""
    token = _token(request)
    if token is None:
        return _unauthorised()
    raw = await _read_body(request)
    if raw is None:
        return _error(413, "too_large")
    if not _speak_limiter.check(token.id):
        return _error(429, "rate_limited")
    try:
        body = SpeakerSpeakIn.model_validate(json.loads(raw))
    except (ValueError, ValidationError, RecursionError):
        return _error(422, "invalid_request")
    if body.language:
        spoken_by = voice_language()
        if spoken_by and body.language.replace("_", "-").split("-")[0].lower() != spoken_by:
            return _error(422, "voice_language")
    try:
        spoken = await run_in_threadpool(
            speak_text,
            body.text,
            user_id=SPEAKER_USER_ID,
            audio_format="wav",
            gate_wait_sec=_SPEAK_WAIT_SEC,
        )
    except TtsValidationError as exc:
        return _error(422, exc.code)
    except (TtsDisabled, TtsProcessingError) as exc:
        return _error(503, exc.code)
    return Response(
        content=spoken.audio,
        media_type=spoken.media_type,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/automation")
async def speaker_automation(request: Request):
    """The automation a member just saved, once, for the number the service call carried."""
    token = _token(request)
    if token is None:
        return _unauthorised()
    raw = await _read_body(request)
    if raw is None:
        return _error(413, "too_large")
    try:
        body = _AutomationTicket.model_validate(json.loads(raw))
    except (ValueError, ValidationError, RecursionError):
        return _error(422, "invalid_request")
    payload = automations.redeem(body.ticket)
    if payload is None:
        if not _automation_limiter.check(token.id):
            return _error(429, "rate_limited")
        return _error(404, "unknown_ticket")
    return payload
