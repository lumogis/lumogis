# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A member's day, and the morning message that says it (LUM-950). No model is involved.

The page Today and the message read the same things: appointments, reminders, email that
waits, and what the house needs. Appointment titles, reminder texts and the names of things
in the house are never logged.
"""

from __future__ import annotations

import logging
import time as clock
import unicodedata
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import time
from datetime import timedelta
from typing import TypeVar
from zoneinfo import ZoneInfo

from models.agent import Found
from models.notifications import NotificationType
from models.notifications import TypedNotification
from models.reminders import ReminderOut
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.lists import _ALLOWED_FORMAT
from services.house.morning import HouseNeeds
from services.house.morning import Need
from services.notifications import dispatcher

from services import day_facts
from services import house
from services import reminders
from services import triage_surfacing

_log = logging.getLogger(__name__)

TARGET_PATH = "/today"
TITLE = "Today"
#: The service worker cuts a body at 240 characters.
MAX_BODY = 230
MAX_NAME = 40
MORE = "More in Lumogis."
EMAIL_ITEMS = 5
MAX_BINS = 4
#: Page reads hold the house's read slots for up to 15 seconds each.
HOUSE_BUSY_SEC = 20.0

_T = TypeVar("_T")


@dataclass(frozen=True)
class Appointment:
    time: str  # "10:40"; "" for a whole day and for one that began before today
    title: str = field(repr=False)
    location: str = field(repr=False)
    all_day: bool
    ended: bool = False  # over by now
    earlier: bool = False  # began before today


@dataclass(frozen=True)
class Message:
    title: str
    body: str = field(repr=False)
    target_path: str
    needs_email_consent: bool  # email is the only reason to send: ask for its push consent


def _midnight(now: datetime, zone: ZoneInfo, days: int = 0) -> datetime:
    return datetime.combine(now.astimezone(zone).date() + timedelta(days=days), time(0), zone)


def appointments(
    user_id: str, now: datetime, zone: ZoneInfo
) -> tuple[list[Appointment], bool] | None:
    """Today's appointments, whole days first; ``None`` when the member has no calendar.

    The second value says that a calendar could not be read.
    """
    start = _midnight(now, zone)
    read = day_facts.occurrences(user_id, start=start, end=_midnight(now, zone, 1), zone=zone)
    if read is None:
        return None
    found, incomplete = read
    out = []
    for occ in sorted(found, key=lambda o: (not o.all_day, o.starts_at)):
        timed = not occ.all_day and occ.starts_at >= start
        out.append(
            Appointment(
                time=f"{occ.starts_at.astimezone(zone):%H:%M}" if timed else "",
                title=occ.title,
                location=occ.location,
                all_day=occ.all_day,
                ended=occ.ends_at <= now,
                earlier=occ.starts_at < start,
            )
        )
    return out, incomplete


def reminders_today(user_id: str, now: datetime, zone: ZoneInfo) -> list[ReminderOut]:
    """Everything due, then what rings before tomorrow."""
    listed = reminders.list_for(user_id)
    tomorrow = _midnight(now, zone, 1)
    return [
        *listed.due,
        *(r for r in listed.coming_up if r.rings_at is not None and r.rings_at < tomorrow),
    ]


def email(user_id: str, zone: ZoneInfo) -> tuple[int, list[Found]]:
    """The number of emails that need the member and the newest ones. Raises when unreadable."""
    items = day_facts.waiting_email(user_id, limit=EMAIL_ITEMS, zone=zone)
    # Two reads: an email that arrived between them is in the list only.
    return max(triage_surfacing.count_needs_you_email(user_id), len(items)), items


def house_needs(now: datetime, zone: ZoneInfo) -> HouseNeeds | None:
    """What the house needs, or ``None`` when not connected or not readable."""
    stop = clock.monotonic() + HOUSE_BUSY_SEC
    while True:  # each try waits for a read slot itself
        try:
            return house.morning_needs(now=now, zone=zone)
        except HouseNotConnected:
            return None
        except HouseBusy:  # a chat or the page is reading the house
            if clock.monotonic() >= stop:
                _log.warning("today: the house was busy")
                return None
        except Exception as exc:  # noqa: BLE001 - the message goes without the house
            _log.warning("today: the house was not read, type=%s", type(exc).__name__)
            return None


# --- the message ---------------------------------------------------------------------------


def _name(text: str) -> str:
    """One line without control or direction characters, at most ``MAX_NAME`` long.

    Invitations come from strangers, and this lands on the lock screen.
    """
    line = " ".join(text.split())
    line = "".join(
        c for c in line if c in _ALLOWED_FORMAT or unicodedata.category(c) not in ("Cc", "Cf", "Cs")
    )
    line = " ".join(line.split()) or "(no name)"
    return line if len(line) <= MAX_NAME else line[: MAX_NAME - 1].rstrip() + "…"


def _listed(items: Sequence[str], shown: int = 2) -> str:
    text = ", ".join(items[:shown])
    more = len(items) - shown
    return f"{text} and {more} more" if more > 0 else text


def _parts(
    appointments: Sequence[Appointment],
    reminders: Sequence[ReminderOut],
    email_count: int,
    needs: Sequence[Need],
) -> list[str]:
    """One sentence per kind of thing, the most important first."""

    def of(kind: str, words: str | None = None) -> list[Need]:
        return [n for n in needs if n.kind == kind and words in (None, n.words)]

    out = []
    if alerts := of("alert"):
        out.append(_listed([f"{_name(n.name)}: {n.words}" for n in alerts]) + ".")
    if appointments:
        out.append(_listed([f"{a.time} {_name(a.title)}".lstrip() for a in appointments]) + ".")
    for day in ("today", "tomorrow"):
        if bins := of("bins", day):
            out.append(f"Bins {day}: {_listed([_name(n.name) for n in bins], MAX_BINS)}.")
    if reminders:
        label = "Reminder" if len(reminders) == 1 else "Reminders"
        out.append(f"{label}: {_listed([_name(r.text) for r in reminders])}.")
    if opened := of("open"):
        if len(opened) > 3:
            out.append(f"{len(opened)} doors, windows or locks are open.")
        else:
            shown = [
                _name(n.name) if n.words in ("open", "opening") else f"{_name(n.name)} ({n.words})"
                for n in opened
            ]
            out.append(f"Open: {', '.join(shown)}.")
    if email_count > 0:
        noun = "email needs" if email_count == 1 else "emails need"
        out.append(f"{email_count} {noun} you.")
    for kind, label in (("battery", "Low battery"), ("offline", "Offline")):
        if found := of(kind):
            out.append(f"{label}: {_listed([_name(n.name) for n in found])}.")
    return out


def _fitted(parts: list[str]) -> str:
    """The sentences that fit; one that does not is left out whole, so no name is cut."""
    whole = " ".join(parts)
    if len(whole) <= MAX_BODY:
        return whole
    kept: list[str] = []
    for part in parts:
        if len(" ".join([*kept, part, MORE])) <= MAX_BODY:
            kept.append(part)
    return " ".join([*kept, MORE])


def compose(
    appointments: Sequence[Appointment],
    reminders: Sequence[ReminderOut],
    email_count: int,
    needs: HouseNeeds | None,
) -> Message | None:
    """The morning message, or ``None`` when nothing is due and the house has nothing new."""
    facts = needs.needs if needs is not None else ()
    # Timed ones first, so a week of holiday does not hide the 10:40.
    ahead = sorted((a for a in appointments if not a.ended), key=lambda a: not a.time)
    other_reason = bool(reminders or any(not a.earlier for a in ahead) or any(n.new for n in facts))
    if not (other_reason or email_count > 0):
        return None
    if not (ahead or reminders or facts):
        body = triage_surfacing.brief_copy(email_count)
        return Message(*body, triage_surfacing.EMAIL_TARGET_PATH, needs_email_consent=True)
    body = _fitted(_parts(ahead, reminders, email_count, facts))
    return Message(TITLE, body, TARGET_PATH, needs_email_consent=not other_reason)


def _part(user_id: str, what: str, read: Callable[[], _T], otherwise: _T) -> _T:
    """One part of the message. One that fails is left out; the others still go."""
    try:
        return read()
    except Exception as exc:  # noqa: BLE001
        _log.warning("today: %s left out, user_id=%s type=%s", what, user_id, type(exc).__name__)
        return otherwise


def send(user_id: str, now: datetime, zone: ZoneInfo, house: HouseNeeds | None) -> bool:
    """Gather the member's day and send the message; ``False`` when there is nothing to say."""
    day = _part(user_id, "appointments", lambda: appointments(user_id, now, zone), None)
    due = _part(user_id, "reminders", lambda: reminders_today(user_id, now, zone), [])
    count = _part(user_id, "email", lambda: triage_surfacing.count_needs_you_email(user_id), 0)
    message = compose(day[0] if day else [], due, count, house)
    if message is None:
        return False
    dispatcher.emit(
        TypedNotification(
            user_id=user_id,
            notification_type=NotificationType.SIGNAL_MORNING_BRIEF,
            title=message.title,
            body=message.body,
            metadata={
                "count": count,
                "target_path": message.target_path,
                "needs_email_consent": message.needs_email_consent,
                "notification_tag": f"morning-{now.astimezone(zone).date().isoformat()}",
            },
        )
    )
    return True
