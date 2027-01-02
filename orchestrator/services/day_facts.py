# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What is there today for one member: appointments, what is due, email that waits, recent
notes (LUM-1201).

No model is involved, so a morning message without AI (LUM-950) can use the same readers.
All text is raw here; whoever puts it into a prompt cleans it (``services.agent_run``).

:func:`occurrences` and :func:`events` read the calendar live. The other readers raise when
the database fails, so a caller can tell "nothing there" from "could not look".
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import replace
from datetime import date
from datetime import datetime
from datetime import timedelta
from itertools import zip_longest
from zoneinfo import ZoneInfo

from auth import UserContext
from models.agent import Found
from models.api_v1 import CaptureDetail
from models.calendar import CalendarOccurrence
from services.document_scope import VisibleDocument
from services.document_search import documents_of
from services.documents import display_name_for
from services.ical_events import day_words
from services.ical_events import when_words
from services.online_activity import member_timezone
from services.point_ids import caldav_signal_id
from services.reminder_text import MONTH
from services.reminder_text import MONTHS
from services.reminder_text import plain
from services.routing import DataClass
from services.routing import classify_paths
from visibility import visible_qdrant_filter

import config
from services import captures
from services import triage_surfacing

_log = logging.getLogger(__name__)


def member_context(user_id: str) -> UserContext:
    """The member as a member: never an admin's view, also for an admin (LUM-577)."""
    return UserContext(user_id=user_id, role="user", is_authenticated=False)


def occurrences(
    user_id: str, *, start: datetime, end: datetime, zone: ZoneInfo
) -> tuple[list[CalendarOccurrence], bool] | None:
    """Every appointment in ``[start, end)`` of all calendars, soonest first.

    ``None`` when the member has no calendar. The second value says that something could not
    be read: the readers never raise, so a list can be short or empty for that reason.
    """
    from services import calendars

    sources = calendars.active_sources(user_id)
    if not sources:
        return None
    unique: dict[tuple[str, str], CalendarOccurrence] = {}
    incomplete = False
    for source in sources:
        try:
            snapshot = calendars.reader_for(source).read(start, end, zone=zone)
        except Exception as exc:  # noqa: BLE001 - the other calendars still count
            _log.warning("calendar source %s: not read, type=%s", source.id, type(exc).__name__)
            incomplete = True
            continue
        incomplete = incomplete or snapshot.error_code is not None
        for occ in snapshot.occurrences:
            unique.setdefault((occ.uid, occ.occurrence), occ)
    ordered = sorted(unique.values(), key=lambda o: (o.starts_at, o.uid, o.occurrence))
    return ordered, incomplete


def events(
    user_id: str, *, start: datetime, end: datetime, zone: ZoneInfo, limit: int = 8
) -> tuple[list[Found], bool] | None:
    """:func:`occurrences` as facts for a prompt, at most ``limit``."""
    read = occurrences(user_id, start=start, end=end, zone=zone)
    if read is None:
        return None
    ordered, incomplete = read
    today = start.astimezone(zone).date()
    found = []
    for occ in ordered[:limit]:
        found.append(
            Found(
                kind="event",
                ref=str(caldav_signal_id(user_id, occ.uid, occ.occurrence)),
                title=occ.title,
                when=when_words(occ, zone),
                text=occ.location,
                # One that began earlier is today's, not that of its first day.
                day=max(occ.starts_at.astimezone(zone).date(), today),
            )
        )
    more = len(ordered) - len(found)
    if more > 0 and found:
        # At the start of the text: a title is cut, and the count must not be.
        text = f"(and {more} more) {found[-1].text}".strip()
        found[-1] = replace(found[-1], text=text)
    return found, incomplete


def waiting_email(user_id: str, *, limit: int = 5, zone: ZoneInfo | None = None) -> list[Found]:
    """The emails that need the member, newest first: subject, sender and date."""
    rows = triage_surfacing.list_needs_you_email(user_id, limit=limit)
    zone = zone or member_timezone(user_id)[0]
    out = []
    for row in rows:
        sender = (row.get("from_display") or "").strip() or (row.get("from_addr") or "").strip()
        sent = row.get("published_at") or row.get("created_at")
        out.append(
            Found(
                kind="email",
                ref=str(row["signal_id"]),
                title=row.get("title") or "(no subject)",
                when=day_words(sent, zone) if sent else "",
                text=f"From {sender}" if sender else "",
            )
        )
    return out


def note_body(detail: CaptureDetail) -> str:
    """A note's words without its title: text, link and transcripts."""
    return captures.capture_recall_text(detail.model_copy(update={"title": None}))


def note_title(title: str | None, body: str) -> str:
    """The note's title, else its first line."""
    if title and title.strip():
        return title.strip()
    lines = body.strip().splitlines()
    return lines[0][:80] if lines else "Note"


def recent_notes(
    user_id: str,
    *,
    since: datetime,
    limit: int = 4,
    exclude_tag: str | None = None,
    zone: ZoneInfo | None = None,
) -> list[Found]:
    """The member's own notes edited since ``since`` that the AI may use, newest edit first."""
    ms = config.get_metadata_store()
    items, _total = captures.list_captures(
        ms,
        user_id=user_id,
        scope="personal",
        limit=limit,
        offset=0,
        edited_since=since,
        exclude_tag=exclude_tag,
        in_chat_only=True,
    )
    zone = zone or member_timezone(user_id)[0]
    out = []
    for item in items:
        detail = captures.get_capture(ms, user_id=user_id, capture_id=item.id, with_links=False)
        body = note_body(detail)
        out.append(
            Found(
                kind="note",
                ref=detail.id,
                title=note_title(detail.title, body),
                when=day_words(detail.updated_at, zone),
                text=body,
                created=detail.created_at.astimezone(zone).date(),
            )
        )
    return out


# ── mail stays out ───────────────────────────────────────────────────────────


def without_mail(docs: Iterable[VisibleDocument]) -> list[VisibleDocument]:
    """Those of ``docs`` that Lumogis did not make from mail: the agent reads no email.

    A demand in an email cannot be told from a real one, so filed attachments and mail bodies
    stay out too. A failed lookup leaves a document out.
    """
    by_owner: dict[str, list[VisibleDocument]] = {}
    for doc in docs:
        by_owner.setdefault(doc.owner_user_id, []).append(doc)
    out = []
    for owner, theirs in by_owner.items():
        # Per owner: a path is looked up by who filed it, also when it is shared.
        labels = classify_paths([d.file_path for d in theirs], user_id=owner)
        kept = (DataClass.library, DataClass.photo)
        out += [d for d in theirs if labels.get(d.file_path) in kept]
    return out


# ── what is due ──────────────────────────────────────────────────────────────

_PASSAGE_CHARS = 280
_JOINT = " … "
# Passages around dates: up to this many; with more the words around each get too few.
_MENTIONS = 3
_MOST_MENTIONS = 4
_ALL_NOTES = 100_000
# How a month's name begins, in English and German.
_MONTH_STARTS = (
    ("jan", "jän"), ("feb",), ("mar", "mär"), ("apr",), ("may", "mai"), ("jun",),
    ("jul",), ("aug",), ("sep",), ("oct", "okt"), ("nov",), ("dec", "dez"),
)  # fmt: skip
_ORDINAL_END = r"(?:st|nd|rd|th)?"
_NAMED_DATES = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"(?<!\d)(?P<d>\d{{1,2}}){_ORDINAL_END}(?:-|\.?\s*(?:of\s+)?)(?<![^\W\d_])"
        rf"(?P<m>{MONTH})(?:-|[.,]?\s*)(?P<y>\d{{4}})(?!\d)",
        rf"(?<![^\W\d_])(?P<m>{MONTH})\.?\s*(?P<d>\d{{1,2}}){_ORDINAL_END}(?!\d)[.,]?\s*"
        r"(?P<y>\d{4})(?!\d)",
    )
)
# Year first: the month is always the second number.
_ISO_DATE = re.compile(r"(?<!\d)(?P<y>\d{4})(?P<sep>[-/])(?P<m>\d{2})(?P=sep)(?P<d>\d{2})(?!\d)")
_NUMBER_DATES = (
    # One space after the points at most: ``date_needles`` must find what is read.
    re.compile(
        r"(?<!\d)(?P<d>\d{1,2})(?P<sep>\. ?|/)(?P<m>\d{1,2})(?P=sep)(?P<y>\d{4}|\d{2})(?!\d)"
    ),
    re.compile(r"(?<!\d)(?P<d>\d{1,2})-(?P<m>\d{1,2})-(?P<y>\d{4})(?!\d)"),
    _ISO_DATE,
)


def dates_in(text: str) -> list[tuple[date, int, int]]:
    """``(date, start, end)`` of every full date in ``text``, in the order written.

    In numbers the day comes first; the month comes first only when the second number cannot
    be a month. A date without a year is not used: it could belong to any year.
    """
    found = []
    for pattern in (*_NAMED_DATES, *_NUMBER_DATES):
        for match in pattern.finditer(text):
            day, month, year = match["d"], match["m"], match["y"]
            if month.isdigit():
                day, month = int(day), int(month)
                if month > 12 and pattern is not _ISO_DATE:
                    day, month = month, day
            else:
                day, month = int(day), MONTHS.get(plain(month.lower()))
            try:
                when = date(int(year) + (2000 if len(year) == 2 else 0), month, day)
            except (TypeError, ValueError):  # "31.02.2026"
                continue
            found.append((when, match.start(), match.end()))
    return sorted(found, key=lambda f: f[1])


def date_needles(first: date, last: date) -> list[str]:
    """Short strings of which one stands in every date from ``first`` to ``last``.

    The store compares them as written, so the month names come in three cases.
    """
    needles: dict[str, None] = {}
    day = first
    while day <= last:
        for start in _MONTH_STARTS[day.month - 1]:
            needles.update(dict.fromkeys((start, start.title(), start.upper())))
        for m in dict.fromkeys((str(day.month), f"{day.month:02d}")):
            needles.update(dict.fromkeys((f".{m}.", f". {m}.", f"/{m}/", f"-{m}-")))
        if day.day > 12:  # month first, read only then: 12/29/2026
            needles.update(dict.fromkeys(f"{day.month}{s}{day.day}" for s in (".", ". ", "/", "-")))
        day += timedelta(days=1)
    return list(needles)


def _around(text: str, start: int, end: int, width: int) -> tuple[int, int]:
    """Bounds of at most ``width`` characters of ``text`` around ``[start, end)``, cut between
    words; two thirds of the room go before the date, where "due" and the amount stand."""
    before = max(0, width - (end - start)) * 2 // 3
    low = max(0, min(start - before, len(text) - width))
    high = max(end, min(len(text), low + width))
    if low and text[low - 1] != " ":
        space = text.find(" ", low, start)
        low = space + 1 if space >= 0 else start
    if high < len(text) and text[high] != " ":
        space = text.rfind(" ", end, high)
        high = space if space >= 0 else end
    return low, high


def _passage(hits: list[tuple[date, str, int, int]], today: date) -> tuple[date, date | None, str]:
    """``(soonest day, the only day, the words around the dates)`` of one document or note.

    ``hits`` are ``(date, text, start, end)`` in the order of the document. The soonest day
    (after today, else today) is for sorting. The only day is None when several are named:
    Core cannot tell which one is meant, so the passage shows them.
    """
    by_day: dict[date, list[tuple[int, str, int, int]]] = {}
    seen: set[tuple[date, str]] = set()
    for place, (when, text, start, end) in enumerate(hits):
        around = (when, text[max(0, start - 40) : end + 40])
        if around not in seen:  # chunks overlap, and a shared copy repeats its original
            seen.add(around)
            by_day.setdefault(when, []).append((place, text, start, end))
    later = sorted(d for d in by_day if d > today)
    days = later + [d for d in by_day if d == today]
    # Every day once before any day twice. A later mention can be the one that says what
    # is due, so the room left goes to further mentions.
    mentions = [m for turn in zip_longest(*(by_day[d] for d in days)) for m in turn if m]
    chosen = mentions[: min(_MOST_MENTIONS, max(_MENTIONS, len(days)))]
    width = (_PASSAGE_CHARS - len(_JOINT) * (len(chosen) - 1)) // len(chosen)
    spans: list[tuple[str, int, int]] = []
    for _place, text, start, end in sorted(chosen, key=lambda m: m[0]):
        low, high = _around(text, start, end, width)
        if spans and spans[-1][0] is text and low <= spans[-1][2]:  # one stretch of words
            low, high = spans[-1][1], max(high, spans.pop()[2])
        spans.append((text, low, high))
    passage = _JOINT.join(text[low:high] for text, low, high in spans)
    return days[0], days[0] if len(days) == 1 else None, passage


def _dated(text: str, today: date, until: date) -> list[tuple[date, str, int, int]]:
    """The dates of ``today`` to ``until`` in ``text``, each with the text on one line."""
    # The patterns are slow over 100,000 chunks, and a date of these days has one of their
    # years: they run around those first, and on the whole text only when that finds one.
    years = dict.fromkeys((today.year, until.year))
    # Each choice begins with its digits, so that the search can skip to them: a short year
    # stands after "." or "/", or after a point and a space.
    wanted = [str(y) for y in years]
    for yy in (f"{y % 100:02d}" for y in years):
        wanted.append(rf"{yy}(?:(?<=[./]{yy})|(?<=\.\s{yy}))")
    anchors = re.finditer(rf"(?:{'|'.join(wanted)})(?!\d)", text)
    if not any(
        today <= when <= until
        for anchor in anchors
        for when, _s, _e in dates_in(text[max(0, anchor.start() - 40) : anchor.start() + 12])
    ):
        return []
    line = " ".join(text.split())
    return [(when, line, s, e) for when, s, e in dates_in(line) if today <= when <= until]


def _due_documents(
    user_id: str, needles: list[str], today: date, until: date
) -> list[tuple[date, Found, datetime | None]]:
    user = member_context(user_id)
    points = config.get_vector_store().find_text(
        "documents", needles, filter=visible_qdrant_filter(user)
    )
    by_key: dict[tuple[str, str, str], list] = {}
    # The store's order is by point id; a passage follows the document.
    for payload in sorted(points, key=lambda p: p.get("chunk_index") or 0):
        hits = _dated(str(payload.get("text") or ""), today, until)
        if hits:
            key = (
                str(payload.get("file_path") or ""),
                str(payload.get("scope") or "personal"),
                str(payload.get("user_id") or ""),
            )
            by_key.setdefault(key, []).extend(hits)
    documents, _rows = documents_of(user, by_key)
    docs: dict[int, VisibleDocument] = {}
    hits_of: dict[int, list] = {}
    for key, doc in documents.items():
        docs[doc.id] = doc  # a member's own shared copy and its original are one
        hits_of.setdefault(doc.id, []).extend(by_key[key])
    out = []
    for doc in without_mail(docs.values()):
        soonest, day, passage = _passage(hits_of[doc.id], today)
        title = display_name_for({"display_name": doc.display_name, "file_path": doc.file_path})
        found = Found("document", str(doc.id), title, "", "", day, passage)
        out.append((soonest, found, doc.updated_at))
    return out


def _due_notes(
    user_id: str,
    needles: list[str],
    today: date,
    until: date,
    exclude_tag: str | None,
) -> list[tuple[date, Found, datetime | None]]:
    ms = config.get_metadata_store()
    items, _total = captures.list_captures(
        ms,
        user_id=user_id,
        scope="personal",
        limit=_ALL_NOTES,
        offset=0,
        exclude_tag=exclude_tag,
        in_chat_only=True,
        any_text=needles,
    )
    out = []
    for item in items:
        detail = captures.get_capture(ms, user_id=user_id, capture_id=item.id, with_links=False)
        body = note_body(detail)
        hits = _dated(f"{detail.title or ''}\n{body}", today, until)
        if hits:
            soonest, day, passage = _passage(hits, today)
            title = note_title(detail.title, body)
            zone = member_timezone(user_id)[0]
            when = day_words(detail.updated_at, zone)
            created = detail.created_at.astimezone(zone).date()
            found = Found("note", detail.id, title, when, "", day, passage, created)
            out.append((soonest, found, detail.updated_at))
    return out


def due_soon(
    user_id: str,
    *,
    today: date,
    days: int = 7,
    limit: int = 6,
    exclude_tag: str | None = None,
) -> list[Found]:
    """The member's documents and own notes that name ``today`` or one of the next ``days``.

    One item each, with the words around the dates; ``day`` only when it names one day.
    A named day need not mean that something is due then. At most two that only name today come
    first, then later days soonest first, then the other ones of today: letters carry their own
    date.
    """
    until = today + timedelta(days=days)
    needles = date_needles(today, until)
    items = _due_documents(user_id, needles, today, until)
    items += _due_notes(user_id, needles, today, until, exclude_tag)
    items.sort(key=lambda i: i[2].timestamp() if i[2] else 0, reverse=True)  # newest first
    items.sort(key=lambda i: i[0])  # stable: by the soonest day
    now = [found for soonest, found, _updated in items if soonest == today]
    later = [found for soonest, found, _updated in items if soonest > today]
    return (now[:2] + later + now[2:])[:limit]
