# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/today`` (LUM-950): the signed-in member's own day, in three reads.

Three, so that a calendar or a Home Assistant that does not answer holds up only its own
part of the page. The work is in ``services/today.py``.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import datetime
from datetime import timezone
from zoneinfo import ZoneInfo

from auth import UserContext
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from models.today import TodayAppointment
from models.today import TodayAppointmentsResponse
from models.today import TodayEmail
from models.today import TodayEmailItem
from models.today import TodayHouseResponse
from models.today import TodayNeed
from models.today import TodayResponse
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.online_activity import member_timezone

from services import house
from services import today

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/me/today", tags=["today"])


def _now(user_id: str) -> tuple[datetime, ZoneInfo]:
    return datetime.now(timezone.utc), member_timezone(user_id)[0]


def _email(user_id: str, zone: ZoneInfo) -> TodayEmail | None:
    try:
        count, found = today.email(user_id, zone)
    except Exception as exc:  # noqa: BLE001 - the reminders still show
        _log.warning("today: email not read, user_id=%s type=%s", user_id, type(exc).__name__)
        return None
    items = [
        TodayEmailItem(id=f.ref, title=f.title, sender=f.text.removeprefix("From "), when=f.when)
        for f in found
    ]
    return TodayEmail(count=count, items=items)


@router.get("", response_model=TodayResponse)
def get_today(user: UserContext = Depends(require_user)):
    now, zone = _now(user.user_id)
    return TodayResponse(
        date=now.astimezone(zone).date(),
        reminders=today.reminders_today(user.user_id, now, zone),
        email=_email(user.user_id, zone),
    )


@router.get("/appointments", response_model=TodayAppointmentsResponse)
def get_today_appointments(user: UserContext = Depends(require_user)):
    read = today.appointments(user.user_id, *_now(user.user_id))
    if read is None:
        return TodayAppointmentsResponse(connected=False, incomplete=False, items=[])
    found, incomplete = read
    return TodayAppointmentsResponse(
        connected=True,
        incomplete=incomplete,
        items=[TodayAppointment(**asdict(a)) for a in found],
    )


@router.get("/house", response_model=TodayHouseResponse)
def get_today_house(user: UserContext = Depends(require_user)):
    now, zone = _now(user.user_id)
    try:
        needs = house.morning_needs(now=now, zone=zone)
    except HouseNotConnected:
        return TodayHouseResponse(connected=False, incomplete=False, items=[])
    except (HouseBusy, HouseReadError) as exc:
        raise HTTPException(status_code=503, detail={"code": "house_unavailable"}) from exc
    items = [
        TodayNeed(kind=n.kind, name=n.name, words=n.words, room=n.room, since=n.since)
        for n in needs.needs
    ]
    return TodayHouseResponse(connected=True, incomplete=needs.incomplete, items=items)
