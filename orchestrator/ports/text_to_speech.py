# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Port: text-to-speech (spoken answers, voice mode).

Adapters resolve from :mod:`config` only — services never import adapters. The errors
subclass the speech-to-text ones so the readiness code catches one hierarchy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from typing import Protocol

from ports.speech_to_text import SttModelMissing
from ports.speech_to_text import SttUnreachable


class TtsUnreachable(SttUnreachable):
    """The engine cannot be reached."""


class TtsModelMissing(SttModelMissing):
    """The engine answered that the configured voice model is not installed."""


AudioFormat = Literal["mp3", "wav"]


@dataclass(frozen=True)
class SpokenAudio:
    """One spoken sentence: encoded audio plus its media type."""

    audio: bytes
    media_type: Literal["audio/mpeg", "audio/wav"]


class TextToSpeech(Protocol):
    """Provider-agnostic speech synthesis; implementations live under ``adapters/``."""

    def ping(self) -> bool:
        """Return True when the backend is reachable (not that a model is installed)."""

    def speak(self, text: str, *, user_id: str, audio_format: AudioFormat = "mp3") -> SpokenAudio:
        """Turn ``text`` into audio. A fake may answer in its own format."""
