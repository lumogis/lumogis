# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""HTTP text-to-speech client for a Speaches engine (``POST /v1/audio/speech``).

The same container that serves speech-to-text (``lumogis-stt``). Implements
:class:`~ports.text_to_speech.TextToSpeech` and
:class:`~ports.speech_to_text.SpeechModelInstaller` (the model calls are the shared
:class:`~adapters.speaches_models.SpeachesModelClient`). Never logs the text, the audio,
the engine's error body (it could echo the text) or the API key.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

import httpx
from adapters.speaches_models import MODEL_NOT_INSTALLED_MARKER
from adapters.speaches_models import SpeachesModelClient
from ports.text_to_speech import AudioFormat
from ports.text_to_speech import SpokenAudio
from ports.text_to_speech import TtsModelMissing
from ports.text_to_speech import TtsUnreachable

_log = logging.getLogger(__name__)

# Members get mp3 (measured against wav: no gain from wav); a speaker asks for wav.
_RESPONSE_FORMAT: AudioFormat = "mp3"
_MEDIA_TYPES = {"mp3": "audio/mpeg", "wav": "audio/wav"}
_WAV_SAMPLE_RATE = 24000
_MAX_AUDIO_BYTES = 5 * 1024 * 1024

_rejected_logged: set[tuple[int, str, str]] = set()
_rejected_lock = threading.Lock()


def _log_rejected_once(status: int, model: str, voice: str) -> None:
    """A 4xx names the ids once (a voice that does not belong to the model), never a body."""
    key = (status, model, voice)
    with _rejected_lock:
        if key in _rejected_logged:
            return
        _rejected_logged.add(key)
    _log.warning("event=tts_speak_rejected status=%d model=%s voice=%s", status, model, voice)


class SpeachesTextToSpeechAdapter:
    """``httpx``-backed REST client for speech synthesis."""

    def __init__(
        self,
        *,
        base_url: str,
        health_path: str,
        model: str,
        voice: str,
        timeout_sec: int,
        ping_timeout_sec: int,
        api_key: str | None,
        install_timeout_sec: int = 900,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._health_path = health_path
        self._model = model
        self._voice = voice
        self._timeout = float(timeout_sec)
        self._ping_timeout = float(ping_timeout_sec)
        self._api_key = api_key
        self._models = SpeachesModelClient(
            base_url=base_url,
            headers_fn=self._headers,
            ping_timeout=self._ping_timeout,
            install_timeout=float(install_timeout_sec),
        )

    def _headers(self) -> dict[str, str]:
        hdrs: dict[str, str] = {}
        if self._api_key:
            hdrs["Authorization"] = f"Bearer {self._api_key}"
        return hdrs

    @staticmethod
    def _client_opts() -> dict[str, Any]:
        return {"follow_redirects": False}

    def model_installed(self, model: str) -> bool:
        return self._models.model_installed(model)

    def install_model(self, model: str) -> None:
        self._models.install_model(model)

    def ping(self) -> bool:
        url = f"{self._base}{self._health_path}"
        try:
            with httpx.Client(**self._client_opts()) as client:
                r = client.get(url, timeout=httpx.Timeout(self._ping_timeout))
        except (httpx.HTTPError, OSError):
            return False
        return r.status_code == 200

    def speak(
        self, text: str, *, user_id: str, audio_format: AudioFormat = _RESPONSE_FORMAT
    ) -> SpokenAudio:
        _ = user_id
        body = {
            "model": self._model,
            "input": text,
            "voice": self._voice,
            "response_format": audio_format,
            "speed": 1.0,
        }
        if audio_format == "wav":
            # Else the engine labels the wav of a non-Kokoro model with the wrong rate.
            body["sample_rate"] = _WAV_SAMPLE_RATE
        url = f"{self._base}/v1/audio/speech"
        try:
            with httpx.Client(**self._client_opts()) as client:
                with client.stream(
                    "POST",
                    url,
                    json=body,
                    headers=self._headers(),
                    timeout=httpx.Timeout(self._timeout),
                ) as resp:
                    return self._read(resp, audio_format)
        except (httpx.ConnectError, httpx.ConnectTimeout, OSError) as exc:
            raise TtsUnreachable("speech engine is not reachable") from exc

    def _read(self, resp: httpx.Response, audio_format: AudioFormat) -> SpokenAudio:
        status = resp.status_code
        # Anything but 2xx fails: with redirects off a 3xx would otherwise read as empty audio.
        if not 200 <= status < 300:
            head = b""
            if status == 404:
                for chunk in resp.iter_bytes():
                    head += chunk
                    if len(head) >= 400:
                        break
            if status == 404 and MODEL_NOT_INSTALLED_MARKER in head[:400].decode(
                "utf-8", errors="replace"
            ):
                raise TtsModelMissing(f"voice model {self._model!r} is not installed in the engine")
            _log_rejected_once(status, self._model, self._voice)
            # No body text: it could echo the input.
            raise ValueError(f"speech synthesis failed: HTTP {status}")
        total = 0
        parts: list[bytes] = []
        for chunk in resp.iter_bytes():
            total += len(chunk)
            if total > _MAX_AUDIO_BYTES:
                raise ValueError("speech synthesis failed: audio too large")
            parts.append(chunk)
        return SpokenAudio(b"".join(parts), _MEDIA_TYPES[audio_format])  # type: ignore[arg-type]
