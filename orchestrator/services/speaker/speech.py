# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Make a model's answer fit being spoken aloud (LUM-907).

Used for the reply to Home Assistant. The text goes to a
text-to-speech engine, so no Markdown, links, code, emoji or entity ids reach it.
"""

from __future__ import annotations

import re
import unicodedata

from services.chat_search import plain_text
from services.house.off_limits import ALLOWED

MAX_SPEECH_CHARS = 600

_FENCED = re.compile(r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)", re.DOTALL)
_URL = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_DOMAINS = "|".join(
    sorted(
        {*ALLOWED, "lock", "alarm_control_panel", "assist_satellite", "sensor", "binary_sensor"},
        key=len,
        reverse=True,
    )
)
_ENTITY_ID = re.compile(rf"\b(?:{_DOMAINS})\.([a-z0-9_]+)\b")
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")


def _drop_symbols(text: str) -> str:
    return "".join(c for c in text if unicodedata.category(c) not in ("So", "Cf"))


def to_speech(text: str) -> str:
    """Plain, speakable text of at most ``MAX_SPEECH_CHARS`` characters. Never raises."""
    if not isinstance(text, str):
        return ""
    s = _FENCED.sub(" ", text)
    s = plain_text(s)
    s = _URL.sub(" ", s)
    s = _drop_symbols(s)
    s = _ENTITY_ID.sub(lambda m: m.group(1).replace("_", " "), s)
    s = " ".join(s.split())
    if len(s) <= MAX_SPEECH_CHARS:
        return s
    cut = s[:MAX_SPEECH_CHARS]
    ends = [m.end() for m in _SENTENCE_END.finditer(cut)]
    if ends:
        return cut[: ends[-1]].strip()
    return cut.rsplit(" ", 1)[0].strip() or cut.strip()
