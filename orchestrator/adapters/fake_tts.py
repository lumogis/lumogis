# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Fake text-to-speech for tests, development and e2e: a fixed silent WAV."""

from __future__ import annotations

import io
import wave

from ports.text_to_speech import AudioFormat
from ports.text_to_speech import SpokenAudio


def _silent_wav(seconds: float = 0.2, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds * rate))
    return buf.getvalue()


class FakeTextToSpeechAdapter:
    """Records the *length* of the last text only (never the text)."""

    def __init__(self) -> None:
        self.last_text_len: int | None = None

    def ping(self) -> bool:
        return True

    def speak(self, text: str, *, user_id: str, audio_format: AudioFormat = "mp3") -> SpokenAudio:
        _ = user_id, audio_format  # always a silent WAV
        self.last_text_len = len(text)
        return SpokenAudio(_silent_wav(), "audio/wav")
