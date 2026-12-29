# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What an agent run takes in and gives back, and the morning brief built on it (LUM-1201).

Fields that hold a member's content are left out of ``repr``, so no log line, f-string or
test diff prints them.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from datetime import date
from enum import StrEnum
from typing import Literal

SourceKind = Literal["event", "email", "note", "document"]


@dataclass(frozen=True)
class Found:
    """One thing a reader or a reading tool returns."""

    kind: SourceKind
    # event: caldav_signal_id(user_id, uid, occurrence); email: signal_id; note: capture id;
    # document: file_index id.
    ref: str
    title: str = field(repr=False)
    when: str  # words written by Core: "Saturday 26 December 2026, 15:30", or ""
    text: str = field(repr=False)
    # The day of an appointment, or the one day a document or note names; None with several.
    day: date | None = None
    # The words around that day. Written to the model in full, whatever is read later.
    passage: str = field(default="", repr=False)
    # The day a note was written, where the reader knows it; ``when`` is its last change.
    created: date | None = None


@dataclass(frozen=True)
class AgentSource:
    """A :class:`Found` with the id the run gave it ("s1", "s2", …)."""

    id: str
    kind: SourceKind
    ref: str
    title: str = field(repr=False)
    when: str
    text: str = field(repr=False)  # what the final call sees
    opened: bool = False
    day: date | None = None
    passage: str = field(default="", repr=False)
    created: date | None = None


class RunError(StrEnum):
    NOT_ON_BOX = "not_on_box"
    CONTEXT_TOO_SMALL = "context_too_small"
    MODEL_UNAVAILABLE = "model_unavailable"
    MODEL_ERROR = "model_error"
    BAD_REPLY = "bad_reply"


@dataclass(frozen=True)
class AgentRunResult:
    sources: tuple[AgentSource, ...]
    notes: str = field(repr=False)  # the model's closing words, "" when reading was stopped
    ended: Literal["done", "rounds", "time", "space"]  # why reading ended
    tool_calls: int
    error: RunError | None = None


@dataclass(frozen=True)
class BriefLine:
    text: str = field(repr=False)
    source: str
    day: date | None = None  # the source's, never the model's


@dataclass(frozen=True)
class BriefSuggestion:
    title: str = field(repr=False)
    note: str = field(repr=False)
    source: str


@dataclass(frozen=True)
class MorningBrief:
    lines: tuple[BriefLine, ...]
    suggestions: tuple[BriefSuggestion, ...]


@dataclass(frozen=True)
class BriefOutcome:
    status: Literal["ready", "empty", "failed"]
    brief: MorningBrief | None
    sources: tuple[AgentSource, ...]  # only those the brief names
    gaps: tuple[str, ...]  # "calendar", "due", "notes"
    dropped: int  # lines and suggestions the check removed
    seconds: float
    error: RunError | None = None
    asked_again: int = 0  # items asked about a second time: their source does not name a day
