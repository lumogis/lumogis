# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Voice endpoints: ``POST /api/v1/voice/transcribe`` (speech in) and ``/speak`` (speech out).

STT‑1 ships ``fake_stt`` scaffolding only — see ``speech_to_text`` exploration + ADR.
"""

from __future__ import annotations

import logging

from auth import get_user
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import File
from fastapi import Form
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi import UploadFile
from fastapi import status
from models.api_v1 import VoiceSpeakRequest
from models.api_v1 import VoiceTranscribeResponse
from rate_limit import RequestRateLimiter
from services.speech_to_text import SttDisabled
from services.speech_to_text import SttProcessingError
from services.speech_to_text import SttValidationError
from services.speech_to_text import transcribe_blob
from services.text_to_speech import TtsDisabled
from services.text_to_speech import TtsProcessingError
from services.text_to_speech import TtsValidationError
from services.text_to_speech import speak_text
from starlette.concurrency import run_in_threadpool

import config

_log = logging.getLogger(__name__)

# Starlette 0.38+ introduced new constant names; use ints so importing legacy
# names (which warn) is never required for the fallback path.
_STT_413 = getattr(status, "HTTP_413_CONTENT_TOO_LARGE", 413)
_STT_422 = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)

# A piece takes about 1 to 4 s to make and the Web asks for one at a time, so a spoken
# conversation needs well under this. The gate in the service is process-wide: one member
# speaking keeps another waiting up to TTS_TIMEOUT_SEC, accepted under the household trust
# model (ADR).
_speak_limiter = RequestRateLimiter(max_requests=60, window_seconds=60)

router = APIRouter(
    prefix="/api/v1/voice",
    tags=["v1-voice"],
    dependencies=[Depends(require_user)],
)


@router.post(
    "/transcribe",
    response_model=VoiceTranscribeResponse,
    summary="Upload short audio for speech-to-text transcription",
)
async def transcribe_voice(
    request: Request,
    file: UploadFile | None = File(default=None),
    language: str | None = Form(default=None),
):
    """Return a transcript payload when ``STT_BACKEND`` is wired; ``503`` when disabled."""

    ctx = get_user(request)
    user_id = ctx.user_id

    if file is None:
        raise HTTPException(
            status_code=_STT_422,
            detail={
                "code": "stt_multipart_invalid",
                "message": "Multipart field 'file' is required.",
            },
        )

    ctype = file.content_type or "application/octet-stream"

    max_bytes = config.get_stt_max_audio_bytes()
    chunks: list[bytes] = []
    total = 0
    while True:
        part = await file.read(min(65536, max_bytes + 1 - total))
        if not part:
            break
        total += len(part)
        chunks.append(part)
        if total > max_bytes:
            raise HTTPException(
                status_code=_STT_413,
                detail={
                    "code": "stt_audio_too_large",
                    "message": f"Audio exceeds STT_MAX_AUDIO_BYTES ({max_bytes})",
                },
            )

    payload = b"".join(chunks)

    # A transcription the browser already gave up on (a tap while "Getting your words…")
    # must not run Whisper ahead of the next utterance. A run already inside the gate is
    # not cancelled.
    if await request.is_disconnected():
        raise HTTPException(status_code=499, detail={"code": "client_closed", "message": ""})

    try:
        result = await run_in_threadpool(
            transcribe_blob,
            payload,
            mime_type=ctype,
            language=language,
            user_id=user_id,
            house=True,
        )
    except SttDisabled as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except SttValidationError as exc:
        sc = (
            _STT_413
            if exc.code == "stt_audio_too_large"
            else (
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
                if exc.code == "stt_bad_mime"
                else (
                    status.HTTP_400_BAD_REQUEST if exc.code == "stt_duration_exceeded" else _STT_422
                )
            )
        )
        raise HTTPException(
            status_code=sc,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except SttProcessingError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": exc.code, "message": exc.message},
        ) from exc

    return VoiceTranscribeResponse(
        text=result.text,
        language=result.language,
        duration_seconds=result.duration_seconds,
        provider=result.provider,
        model=result.model,
        segments=list(result.segments),
    )


@router.post(
    "/speak",
    response_class=Response,
    responses={
        200: {"content": {"audio/mpeg": {}, "audio/wav": {}}, "description": "Spoken audio"}
    },
    summary="Turn a short text into spoken audio with the household's voice",
)
async def speak_voice(request: Request, body: VoiceSpeakRequest) -> Response:
    """Return the audio for ``body.text``; ``503 tts_disabled`` when there is no home voice.

    A synthesis already running when the browser aborts is not cancelled: it holds the
    gate for at most one sentence (about 1.5 s warm, ``TTS_TIMEOUT_SEC`` worst case). A
    request the browser already abandoned (a barge-in's prefetch) never takes the gate.
    """
    ctx = get_user(request)
    if not _speak_limiter.check(ctx.user_id):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "tts_rate_limited",
                "message": "Too many requests to speak. Wait a moment.",
            },
        )
    if await request.is_disconnected():
        raise HTTPException(status_code=499, detail={"code": "client_closed", "message": ""})
    try:
        spoken = await run_in_threadpool(speak_text, body.text, user_id=ctx.user_id)
    except TtsDisabled as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except TtsValidationError as exc:
        raise HTTPException(
            status_code=_STT_422,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except TtsProcessingError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    return Response(
        content=spoken.audio,
        media_type=spoken.media_type,
        headers={"Cache-Control": "no-store"},
    )
