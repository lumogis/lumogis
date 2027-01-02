# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Subtitle and transcript extractor for .srt and .vtt files.

Returns the spoken text only: cue numbers, timestamps, the ``WEBVTT``
header, ``NOTE`` blocks and styling tags are dropped. Lines that belong
to the same cue are joined, and a line that runs across two cues is kept
only once. A ``<v Speaker>`` voice tag keeps the speaker name as
``Speaker: text``.
"""

import re

from config import extractor

_TIMESTAMP_RE = re.compile(r"^\d{1,2}:\d{2}:\d{2}[.,]\d{3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[.,]\d{3}")
_CUE_NUMBER_RE = re.compile(r"^\d+$")
_VOICE_TAG_RE = re.compile(r"<v\s+([^>]+)>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]*>")


def _clean_line(line: str) -> str:
    line = _VOICE_TAG_RE.sub(r"\1: ", line)
    line = _TAG_RE.sub("", line)
    return " ".join(line.split())


def _cue_text_lines(block: str) -> list[str]:
    """Text lines of one cue block, or ``[]`` for headers and notes."""
    lines = [line.strip() for line in block.splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return []
    if lines[0] == "WEBVTT" or lines[0].startswith("WEBVTT "):
        return []
    if lines[0].startswith("NOTE"):
        return []
    timestamp_at = next(
        (i for i, line in enumerate(lines) if _TIMESTAMP_RE.match(line)),
        None,
    )
    if timestamp_at is not None:
        # Anything before the timestamp (cue number, cue identifier) is metadata.
        text_lines = lines[timestamp_at + 1 :]
    else:
        text_lines = lines[1:] if _CUE_NUMBER_RE.match(lines[0]) else lines
    return [_clean_line(line) for line in text_lines if _clean_line(line)]


@extractor(".srt", ".vtt")
def extract_subtitle(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        content = f.read()
    lines: list[str] = []
    seen: set[str] = set()
    for block in re.split(r"\n\s*\n", content.strip()):
        cue_lines = _cue_text_lines(block)
        # A line that runs across two cues is kept only once.
        kept = [line for line in cue_lines if line not in seen]
        for line in kept:
            seen.add(line)
        if kept:
            lines.append(" ".join(kept))
    return "\n".join(lines)
