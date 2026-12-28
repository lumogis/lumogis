# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Port: finds personal data in a text (LUM-1124).

The caller must treat a missing cleaner and a :class:`TextCleanerError` alike: don't send. An empty
answer means that every part of the cleaner looked at the whole text and found nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from typing import Protocol

CleanerCode = Literal["off", "unreachable", "timeout", "busy", "too_long", "bad_response"]
CleanerHealth = Literal["ok", "loading", "down"]


@dataclass(frozen=True)
class CleanItem:
    """One place to hide: ``text[start:end]``. ``unsure`` is a word hidden only to be safe."""

    start: int
    end: int
    type: str
    unsure: bool


class TextCleanerError(Exception):
    """The cleaner did not look at the whole text. ``code`` is a closed set, never the text."""

    def __init__(self, code: CleanerCode) -> None:
        super().__init__(code)
        self.code = code


class TextCleaner(Protocol):
    """Finds personal data on this machine; implementations live under ``adapters/``."""

    def find(
        self,
        text: str,
        *,
        names: Sequence[str] = (),
        terms: Sequence[str] = (),
        language: Literal["en", "de", "auto"] = "auto",
    ) -> tuple[CleanItem, ...]:
        """Sorted, non-overlapping places in ``text``. Blocks for up to 75 seconds.

        ``names`` are people, ``terms`` places and organisations the household knows.
        Raises :class:`TextCleanerError` when anything at all went wrong.
        """

    def health(self) -> CleanerHealth:
        """``loading`` while its models load (up to three minutes). Never raises."""
