# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Validation + orchestration for text-to-speech (no web framework imports).

``routes/api_v1/voice.py`` maps domain failures to HTTP. Provider wiring stays in
:mod:`config` only; this module does not load provider implementation code. The text
being spoken is never logged (only its length).
"""

from __future__ import annotations

import logging
import re
import threading
import time

from ports.text_to_speech import AudioFormat
from ports.text_to_speech import SpokenAudio
from ports.text_to_speech import TtsModelMissing
from ports.text_to_speech import TtsUnreachable

import config as app_config

_log = logging.getLogger(__name__)

# Separate from the STT gate: dictation and spoken answers must not block each other.
_tts_gate = threading.BoundedSemaphore(1)

_NOT_SET_UP_MSG = "Spoken answers are not set up correctly. See the server log."


class TtsDisabled(Exception):
    """No home voice (``TTS_BACKEND=none`` or a bad ``TTS_*`` setting): 503 ``tts_disabled``."""

    def __init__(self, message: str = "Spoken answers are not enabled on this Lumogis server"):
        self.code = "tts_disabled"
        self.message = message
        super().__init__(message)


class TtsValidationError(Exception):
    """Request-level validation failures (mapped to HTTP 422 in the route layer)."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class TtsProcessingError(Exception):
    """Engine failure — HTTP 503 with ``code``.

    Codes: ``tts_unreachable``, ``tts_model_missing``, ``tts_busy``, ``tts_processing_error``.
    """

    def __init__(self, message: str, code: str = "tts_processing_error") -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def _clean(text: str) -> str:
    """Drop C0/C1 control characters except newline, collapse whitespace, strip."""
    kept = "".join(
        ch if (ch == "\n" or not (ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F)) else " "
        for ch in text
    )
    return " ".join(kept.split())


# Kokoro names a voice by language and gender ("af_heart"): the first letter is the language.
_KOKORO_VOICE_RE = re.compile(r"^[abefhijpz][fm]_")
_KOKORO_LANGUAGES = {
    "a": "en",
    "b": "en",
    "e": "es",
    "f": "fr",
    "h": "hi",
    "i": "it",
    "j": "ja",
    "p": "pt",
    "z": "zh",
}


def voice_language() -> str | None:
    """The language of the household voice, or ``None`` when its name doesn't say."""
    try:
        voice = app_config.get_tts_voice()
    except RuntimeError:
        return None
    return _KOKORO_LANGUAGES[voice[0]] if _KOKORO_VOICE_RE.match(voice) else None


def speak_text(
    text: str,
    *,
    user_id: str,
    audio_format: AudioFormat = "mp3",
    gate_wait_sec: float | None = None,
) -> SpokenAudio:
    """Validate ``text`` and synthesise it. Raises the ``Tts*`` errors above.

    ``gate_wait_sec`` shortens the wait for the voice's turn (never beyond ``TTS_TIMEOUT_SEC``).
    """
    try:
        if app_config.get_tts_backend() == "none":
            raise TtsDisabled()
        adapter = app_config.get_text_to_speech()
        max_chars = app_config.get_tts_max_chars()
        timeout = app_config.get_tts_timeout_sec()
    except RuntimeError as exc:
        app_config._tts_config_error_once(app_config.tts_config_error_env(exc))
        raise TtsDisabled(_NOT_SET_UP_MSG) from None
    if adapter is None:
        raise TtsDisabled()

    clean = _clean(text)
    if not clean:
        raise TtsValidationError("tts_text_empty", "There is nothing to say.")
    if len(clean) > max_chars:
        raise TtsValidationError(
            "tts_text_too_long", f"The text is too long to speak (limit {max_chars} characters)."
        )

    started = time.monotonic()
    wait = float(timeout if gate_wait_sec is None else min(gate_wait_sec, timeout))
    if not _tts_gate.acquire(timeout=wait):
        _log.warning("event=tts_queue_wait_slow")
        raise TtsProcessingError("The voice is busy. Try again in a moment.", "tts_busy")
    try:
        try:
            if not adapter.ping():
                _log.warning("event=tts_unreachable reason=ping_failed")
                raise TtsProcessingError("The voice engine is not reachable", "tts_unreachable")
        except TtsProcessingError:
            raise
        except Exception as exc:
            _log.warning("event=tts_speak_failed type=%s", type(exc).__name__)
            raise TtsProcessingError(
                "The voice engine is unavailable", "tts_processing_error"
            ) from None

        try:
            audio = adapter.speak(clean, user_id=user_id, audio_format=audio_format)
        except TtsModelMissing:
            from services import stt_model_readiness

            _log.warning("event=tts_model_missing model=%s", app_config.get_tts_model())
            stt_model_readiness.TTS.note_model_missing()
            raise TtsProcessingError(
                "The voice model is still being installed. Try again in a minute.",
                "tts_model_missing",
            ) from None
        except TtsUnreachable:
            _log.warning("event=tts_unreachable reason=speak_connect")
            raise TtsProcessingError(
                "The voice engine is not reachable", "tts_unreachable"
            ) from None
        except Exception as exc:
            # Type only: the engine's message could echo the text.
            _log.warning("event=tts_speak_failed type=%s", type(exc).__name__)
            raise TtsProcessingError("Speech synthesis failed", "tts_processing_error") from None
    finally:
        _tts_gate.release()

    _log.debug(
        "event=tts_speak chars=%d ms=%d", len(clean), int((time.monotonic() - started) * 1000)
    )
    return audio
