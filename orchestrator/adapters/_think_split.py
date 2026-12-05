# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Split a leading ``<think>…</think>`` block from answer text (LUM-1013).

Some OpenAI-compatible servers put a reasoning model's thinking inline in the answer
instead of a separate field. ``ThinkSplitter`` separates it so thinking never reaches
the answer text, which feeds summaries, memory and entity extraction.

Rules:

- Active only when the first non-whitespace characters of the stream are ``<think>``.
  A ``<think>`` later in the answer (a model explaining the tag) stays text.
- The text is held back only while the opening could still become ``<think>`` (at most
  ``len("<think>")`` characters plus leading whitespace), and inside a block for the
  last ``len("</think>") - 1`` characters, which could be half a closing tag.
- A block never closed is thinking, never answer text: ``flush()`` emits it as thinking.

Known limit, accepted: an answer whose very first characters are a literal ``<think>``
tag the member meant as text is read as thinking.
"""

from typing import Literal

_OPEN = "<think>"
_CLOSE = "</think>"

Part = tuple[Literal["thinking", "text"], str]


def _partial_suffix_len(buf: str, tag: str) -> int:
    """Length of the longest suffix of ``buf`` that is a proper prefix of ``tag``."""
    for n in range(min(len(buf), len(tag) - 1), 0, -1):
        if tag.startswith(buf[-n:]):
            return n
    return 0


class ThinkSplitter:
    def __init__(self) -> None:
        self._state = "start"  # start | think | after | pass
        self._buf = ""

    @property
    def in_block(self) -> bool:
        """True while inside a ``<think>`` block that has not been closed."""
        return self._state == "think"

    def feed(self, text: str) -> list[Part]:
        if not text:
            return []
        self._buf += text
        out: list[Part] = []
        while True:
            if self._state == "pass":
                if self._buf:
                    out.append(("text", self._buf))
                    self._buf = ""
                return out
            if self._state == "start":
                stripped = self._buf.lstrip()
                if stripped.startswith(_OPEN):
                    self._buf = stripped[len(_OPEN) :]
                    self._state = "think"
                    continue
                if not stripped or _OPEN.startswith(stripped):
                    return out  # cannot decide yet
                self._state = "pass"
                continue
            if self._state == "think":
                idx = self._buf.find(_CLOSE)
                if idx >= 0:
                    if idx:
                        out.append(("thinking", self._buf[:idx]))
                    self._buf = self._buf[idx + len(_CLOSE) :]
                    self._state = "after"
                    continue
                hold = _partial_suffix_len(self._buf, _CLOSE)
                emit = self._buf[: len(self._buf) - hold]
                if emit:
                    out.append(("thinking", emit))
                self._buf = self._buf[len(self._buf) - hold :]
                return out
            # after: drop the whitespace between the block and the answer, once
            stripped = self._buf.lstrip()
            if not stripped:
                self._buf = ""
                return out
            self._buf = stripped
            self._state = "pass"

    def flush(self) -> list[Part]:
        """Emit whatever is held. An unclosed block is thinking, never answer text."""
        buf, self._buf = self._buf, ""
        state, self._state = self._state, "pass"
        if not buf:
            return []
        if state == "think":
            return [("thinking", buf)]
        if state == "after":
            return [("text", buf.lstrip())] if buf.strip() else []
        return [("text", buf)]


def strip_leading_think(text: str) -> str:
    """Non-stream form: the answer text with a leading think block removed.

    A block never closed gives ``""`` (the whole text was thinking).
    """
    splitter = ThinkSplitter()
    parts = splitter.feed(text) + splitter.flush()
    return "".join(p for kind, p in parts if kind == "text")
