# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/reminders`` (LUM-1143). Everything is the signed-in user's own; the work is
in ``services/reminders.py``. Another member's id answers 404.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from auth import UserContext
from authz import require_user
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Response
from models.reminders import ReminderCreate
from models.reminders import ReminderFields
from models.reminders import ReminderOut
from models.reminders import RemindersResponse
from models.reminders import SnoozeRequest

from services import reminders

router = APIRouter(prefix="/api/v1/me/reminders", tags=["reminders"])
_WRITE = [Depends(require_same_origin)]


@contextmanager
def _refusals() -> Iterator[None]:
    try:
        yield
    except reminders.ReminderError as exc:
        raise HTTPException(status_code=exc.status, detail={"code": exc.code}) from exc


@router.get("", response_model=RemindersResponse)
def list_reminders(user: UserContext = Depends(require_user)):
    return reminders.list_for(user.user_id)


@router.post("", response_model=ReminderOut, status_code=201, dependencies=_WRITE)
def create_reminder(
    body: ReminderCreate, response: Response, user: UserContext = Depends(require_user)
):
    with _refusals():
        reminder, made = reminders.create(user.user_id, body)
    if not made:
        response.status_code = 200
    return reminder


@router.put("/{reminder_id}", response_model=ReminderOut, dependencies=_WRITE)
def change_reminder(
    reminder_id: UUID, body: ReminderFields, user: UserContext = Depends(require_user)
):
    with _refusals():
        return reminders.change(user.user_id, reminder_id, body)


@router.post("/{reminder_id}/pause", response_model=ReminderOut, dependencies=_WRITE)
def pause_reminder(reminder_id: UUID, user: UserContext = Depends(require_user)):
    with _refusals():
        return reminders.pause(user.user_id, reminder_id)


@router.post("/{reminder_id}/resume", response_model=ReminderOut, dependencies=_WRITE)
def resume_reminder(reminder_id: UUID, user: UserContext = Depends(require_user)):
    with _refusals():
        return reminders.resume(user.user_id, reminder_id)


@router.post("/{reminder_id}/done", status_code=204, dependencies=_WRITE)
def finish_reminder(reminder_id: UUID, user: UserContext = Depends(require_user)):
    with _refusals():
        reminders.done(user.user_id, reminder_id)
    return Response(status_code=204)


@router.post("/{reminder_id}/snooze", response_model=ReminderOut, dependencies=_WRITE)
def snooze_reminder(
    reminder_id: UUID, body: SnoozeRequest, user: UserContext = Depends(require_user)
):
    with _refusals():
        return reminders.snooze(user.user_id, reminder_id, body.snooze_for)


@router.delete("/{reminder_id}", status_code=204, dependencies=_WRITE)
def delete_reminder(reminder_id: UUID, user: UserContext = Depends(require_user)):
    with _refusals():
        reminders.delete(user.user_id, reminder_id)
    return Response(status_code=204)
