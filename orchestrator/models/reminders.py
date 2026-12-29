# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Wire models for ``/api/v1/me/reminders`` (LUM-1143)."""

from __future__ import annotations

# ``date`` and ``time`` are field names below, so the types are reached through ``dt``.
import datetime as dt
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import field_validator
from pydantic import model_validator
from services.schedule_times import WEEKDAY_KEYS
from services.schedule_times import Repeat
from services.text_safety import storable

_REQ = ConfigDict(extra="forbid")

Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


class ReminderFields(BaseModel):
    model_config = _REQ

    text: str
    # Bounded so that no zone can push a ring past what a timestamp holds.
    date: dt.date = Field(ge=dt.date(1970, 1, 1), le=dt.date(2999, 12, 31))
    time: dt.time
    repeat: Repeat = "none"
    every: int = Field(1, ge=1, le=52)
    weekdays: list[Weekday] = Field(default_factory=list, max_length=7)
    timezone: str | None = Field(None, max_length=64)  # the browser's

    @field_validator("text")
    @classmethod
    def _clean_text(cls, value: str) -> str:
        value = storable(value).strip()
        if not 1 <= len(value) <= 500:
            raise ValueError("text must be 1 to 500 characters")
        return value

    @field_validator("time")
    @classmethod
    def _to_the_minute(cls, value: dt.time) -> dt.time:
        if value.tzinfo is not None:
            raise ValueError("time takes no zone")
        return value.replace(second=0, microsecond=0)

    @model_validator(mode="after")
    def _weekdays_only_for_weeks(self) -> "ReminderFields":
        if self.repeat == "none":
            self.every = 1
        if self.repeat != "week":
            self.weekdays = []
        else:
            chosen = set(self.weekdays) or {WEEKDAY_KEYS[self.date.weekday()]}
            self.weekdays = [d for d in WEEKDAY_KEYS if d in chosen]
        return self


class ReminderCreate(ReminderFields):
    #: Made by the client, so that a second press or a retry makes one reminder.
    id: UUID


class SnoozeRequest(BaseModel):
    model_config = _REQ

    snooze_for: Literal["ten_minutes", "one_hour", "tomorrow"]


class ReminderOut(BaseModel):
    id: UUID
    text: str
    date: dt.date
    time: str  # "HH:MM"
    repeat: Repeat
    every: int
    weekdays: list[Weekday]
    timezone: str
    state: Literal["due", "coming_up", "paused"]
    when: str  # in words, in the reminder's own zone
    rings_at: dt.datetime | None  # the earlier of the snooze's end and the next ring
    due_at: dt.datetime | None
    snoozed_until: dt.datetime | None


class RemindersResponse(BaseModel):
    due: list[ReminderOut]
    coming_up: list[ReminderOut]
    paused: list[ReminderOut]
    can_ring: bool  # a phone or browser of this member would get the push
