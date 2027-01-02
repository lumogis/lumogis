# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Answers of ``/api/v1/me/today`` (LUM-950)."""

from __future__ import annotations

import datetime as dt

from models.reminders import ReminderOut
from pydantic import BaseModel
from services.house.morning import NeedKind


class TodayEmailItem(BaseModel):
    id: str
    title: str
    sender: str
    when: str


class TodayEmail(BaseModel):
    count: int
    items: list[TodayEmailItem]


class TodayResponse(BaseModel):
    date: dt.date
    reminders: list[ReminderOut]
    email: TodayEmail | None  # None: the email could not be read


class TodayAppointment(BaseModel):
    time: str
    title: str
    location: str
    all_day: bool


class TodayAppointmentsResponse(BaseModel):
    connected: bool
    incomplete: bool
    items: list[TodayAppointment]


class TodayNeed(BaseModel):
    kind: NeedKind
    name: str
    words: str
    room: str | None
    since: str | None


class TodayHouseResponse(BaseModel):
    connected: bool
    incomplete: bool
    items: list[TodayNeed]
