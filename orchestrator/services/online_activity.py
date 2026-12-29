# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What went online: a weekly reading of the chat route record (LUM-1038).

Read only, never writes, stores nothing. Two records that LUM-878 (ADR 338) already keeps:

* the member's ``chat_route`` audit rows, one per chat request Lumogis **started sending**
  (the row is written before the model call, so an attempt that then fails still counts);
* the member's own saved assistant answers whose ``route_path`` is online, used only to say
  *which chat* an online question belongs to.

:func:`parse_route_row` is the **one** reader of the ``chat_route`` JSON. If ``record_route``
changes a key, change it together with that function and its tests.

What a count does **not** say (the first-step check of the plan): the row is written before
the call and its ``counts`` come from the gathered context only. A tool the online model
calls *during* the answer (``search_files``, ``query_entity``) can read Lumogis text that no
record shows. So nothing here, and no copy built on it, may claim "your documents stayed at
home" for a week with an online question.

NOTE (performance): ``audit_log`` reads are keyed on ``user_id`` and served by
``idx_audit_user_time``. The household read passes every member id as ``ANY(%s)``. If a
household ever makes that scan slow, a partial index on ``(executed_at) WHERE action_name =
'chat_route'`` is the fix. The saved-answers read walks a member's chats through
``idx_web_messages_conversation_created``; there is no ``web_messages (user_id,
created_at)`` index, which is the fix if a member with thousands of chats makes the page slow.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import re
from dataclasses import dataclass
from dataclasses import field
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from datetime import timezone
from typing import Any
from typing import Literal
from typing import Mapping
from typing import Sequence
from zoneinfo import ZoneInfo
from zoneinfo import available_timezones

from models.mcp_token import DEVICE_SCOPES
from services.audit_taxonomy import CHAT_ROUTE

import config
from services import conversations as conv_svc

_log = logging.getLogger(__name__)

CLEANED = "cleaned"  # names and numbers hidden, approved by the member (LUM-1126)
ONLINE_PATHS: frozenset[str] = frozenset({"cloud", CLEANED})
MAX_WEEK = 1  # week 0 = this week so far, week 1 = last week
MAX_CHATS = 50

_ROUTE_MIGRATION = "099-web-messages-route.sql"
_TZ_RE = re.compile(r"[A-Za-z0-9_+\-/]+")
_TZ_DENY = frozenset({"localtime", "posixrules"})  # tzdata aliases that follow the server
_BACKGROUND_TASKS = ("signal_enrichment", "relation_extraction")  # the two not local_only

Source = Literal["saved", "browser", "server", "utc"]

NOTIFICATION_TITLE = "What went online last week"


# ---------------------------------------------------------------------------
# Shapes (frozen dataclasses mirroring the DTOs in models/api_v1.py)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RouteRow:
    user_id: str
    executed_at: datetime
    path: str
    model: str
    counts: Mapping[str, int]


@dataclass(frozen=True)
class ModelCount:
    model: str
    questions: int


@dataclass(frozen=True)
class KindCount:
    kind: str
    questions: int


@dataclass(frozen=True)
class ChatEntry:
    conversation_id: str
    title: str
    answers: int
    models: list[str]
    last_at: datetime
    kept_local_sent: bool


@dataclass(frozen=True)
class BackgroundTask:
    task: str
    model: str


@dataclass(frozen=True)
class MemberWeek:
    week: int
    week_start: datetime
    week_end: datetime
    timezone: str
    timezone_source: str
    online_questions: int
    cleaned_questions: int  # part of online_questions
    local_questions: int
    by_model: list[ModelCount]
    kinds: list[KindCount]
    chats: list[ChatEntry]
    more_chats: int
    other_online: int
    recorded_since: datetime | None
    lookup_models: list[str]
    connected_app_last_used_at: datetime | None
    background_online: list[BackgroundTask]
    checks_failed: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class HouseholdMember:
    user_id: str
    label: str | None
    online_questions: int
    cleaned_questions: int  # part of online_questions


@dataclass(frozen=True)
class HouseholdWeek:
    week: int
    week_start: datetime
    week_end: datetime
    timezone: str
    timezone_source: str
    members: list[HouseholdMember]
    by_model: list[ModelCount]


# ---------------------------------------------------------------------------
# The route record reader
# ---------------------------------------------------------------------------


def parse_route_row(row: Mapping[str, Any]) -> RouteRow | None:
    """One ``audit_log`` row of ``chat_route`` to a :class:`RouteRow`.

    The only reader of the JSON. ``None`` (never logging the JSON) for malformed JSON, a
    non-dict, or a missing ``path``. A missing ``model`` becomes ``""``; non-int counts
    are dropped.
    """
    try:
        data = json.loads(row.get("input_summary") or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    path = data.get("path")
    if not isinstance(path, str) or not path:
        return None
    model = data.get("model")
    raw_counts = data.get("counts")
    counts = (
        {
            str(k): int(v)
            for k, v in raw_counts.items()
            if isinstance(v, int) and not isinstance(v, bool)
        }
        if isinstance(raw_counts, dict)
        else {}
    )
    return RouteRow(
        user_id=str(row.get("user_id") or ""),
        executed_at=row["executed_at"],
        path=path,
        model=model if isinstance(model, str) else "",
        counts=counts,
    )


def _route_rows(*, user_ids: Sequence[str], start: datetime, end: datetime) -> list[RouteRow]:
    """The ``chat_route`` rows of ``user_ids`` in ``[start, end)``. Errors propagate."""
    if not user_ids:
        return []
    ms = config.get_metadata_store()
    # SCOPE-EXEMPT: the caller's own chat_route rows, or admin-only counts across members.
    # user_id = ANY(%s) lets idx_audit_user_time serve both reads (no household scan).
    raw = ms.fetch_all(
        "SELECT user_id, executed_at, input_summary "
        "FROM audit_log "
        "WHERE user_id = ANY(%s) AND action_name = %s AND executed_at >= %s AND executed_at < %s",
        (
            list(user_ids),
            CHAT_ROUTE,
            start.astimezone(timezone.utc),
            end.astimezone(timezone.utc),
        ),
    )
    rows: list[RouteRow] = []
    skipped = 0
    for r in raw:
        parsed = parse_route_row(r)
        if parsed is None:
            skipped += 1
        else:
            rows.append(parsed)
    if skipped:
        _log.warning("online_activity: skipped %d unreadable chat_route rows", skipped)
    return rows


# ---------------------------------------------------------------------------
# Time zone and week
# ---------------------------------------------------------------------------


@functools.cache
def _available_zones() -> frozenset[str]:
    return frozenset(available_timezones())


_UTC_NAMES = frozenset(
    f"{prefix}{name}"
    for prefix in ("", "Etc/")
    for name in ("UTC", "UCT", "Universal", "Zulu", "GMT", "GMT+0", "GMT-0", "GMT0", "Greenwich")
)


def zone_or_none(name: str | None) -> ZoneInfo | None:
    """A usable IANA zone, quietly; never raises.

    ``None`` for empty, over 64 characters, characters outside ``[A-Za-z0-9_+-/]``, the
    server-following aliases ``localtime`` / ``posixrules``, any name not in the installed
    zone list (so ``leapseconds``, ``zone.tab`` or a directory never reach the filesystem
    probe), and anything ``ZoneInfo`` itself refuses.
    """
    if not name or len(name) > 64:
        return None
    if not _TZ_RE.fullmatch(name):  # fullmatch: ``match("^..$")`` accepts a trailing newline
        return None
    if name in _TZ_DENY or name not in _available_zones():
        return None
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - ZoneInfoNotFoundError, ValueError, OSError
        return None


def _saved_zone(user_id: str) -> ZoneInfo | None:
    from services.notifications.preferences import _load_user_settings

    try:
        return zone_or_none(_load_user_settings(user_id).get("timezone"))
    except Exception as exc:  # noqa: BLE001
        _log.warning("online_activity: zone read failed (%s)", type(exc).__name__)
        return None


def server_zone() -> ZoneInfo | None:
    """The zone of the server's ``TZ``. UTC is the default of a new install, not a choice."""
    server = zone_or_none(os.environ.get("TZ"))
    return server if server is not None and server.key not in _UTC_NAMES else None


def member_timezone(user_id: str, browser_tz: str | None = None) -> tuple[ZoneInfo, Source]:
    """Saved notification zone, else the browser's, else the server's ``TZ``, else UTC."""
    saved = _saved_zone(user_id)
    if saved is not None:
        return saved, "saved"
    browser = zone_or_none(browser_tz)
    if browser is not None:
        return browser, "browser"
    server = server_zone()
    return (server, "server") if server is not None else (ZoneInfo("UTC"), "utc")


def week_bounds(
    tz: ZoneInfo, week: int, *, now: datetime | None = None
) -> tuple[datetime, datetime]:
    """Local Monday 00:00 of the week holding ``now``, minus ``week`` weeks, and the next one.

    Aware datetimes in ``tz``. A DST week is 167 or 169 hours (compare after converting to
    UTC: subtracting two datetimes that share one ``tzinfo`` ignores the offset). A local
    midnight that does not exist resolves with ``fold=0``, to the transition instant. Raises
    ``ValueError`` when ``week`` is not in ``0..MAX_WEEK``.
    """
    if not 0 <= week <= MAX_WEEK:
        raise ValueError(f"week must be 0..{MAX_WEEK}, got {week}")
    now = now or datetime.now(timezone.utc)
    today: date = now.astimezone(tz).date()
    monday = today - timedelta(days=today.weekday()) - timedelta(weeks=week)
    start = datetime.combine(monday, time(0), tzinfo=tz)
    end = datetime.combine(monday + timedelta(weeks=1), time(0), tzinfo=tz)
    return start, end


# ---------------------------------------------------------------------------
# Counts
# ---------------------------------------------------------------------------


def _split(rows: Sequence[RouteRow]) -> tuple[list[RouteRow], int]:
    online = [r for r in rows if r.path in ONLINE_PATHS]
    local = sum(1 for r in rows if r.path == "local")
    return online, local


def _cleaned(online: Sequence[RouteRow]) -> int:
    return sum(1 for r in online if r.path == CLEANED)


def _by_model(online: Sequence[RouteRow]) -> list[ModelCount]:
    tally: dict[str, int] = {}
    for r in online:
        tally[r.model] = tally.get(r.model, 0) + 1
    return [ModelCount(m, n) for m, n in sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))]


def _kinds(online: Sequence[RouteRow]) -> list[KindCount]:
    tally: dict[str, int] = {}
    for r in online:
        for kind, n in r.counts.items():
            if kind != "typed" and n > 0:
                tally[kind] = tally.get(kind, 0) + 1
    return [KindCount(k, n) for k, n in sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))]


def member_counts(
    user_id: str, week: int, *, tz: ZoneInfo, now: datetime | None = None
) -> tuple[int, int, int]:
    """``(online, cleaned, local)`` from the route rows only, in the zone the caller passes.

    ``cleaned`` is part of ``online``.

    Used by the weekly job (its hour gate and its counts share one zone) and the page.
    Errors propagate.
    """
    start, end = week_bounds(tz, week, now=now)
    online, local = _split(_route_rows(user_ids=[user_id], start=start, end=end))
    return len(online), _cleaned(online), local


# ---------------------------------------------------------------------------
# Saved answers, chat titles, record start
# ---------------------------------------------------------------------------


def _saved_online_answers(user_id: str, start: datetime, end: datetime) -> list[dict]:
    """Saved online assistant answers in the window, one row per answer across forks.

    A fork copies each message with its ``created_at``, ``model`` and ``route_*`` columns,
    so one answer that went online once can sit in two chats. ``DISTINCT ON`` keeps the
    copy in the chat created first. No title or summary is read here.
    """
    ms = config.get_metadata_store()
    # SCOPE-EXEMPT: the caller's own chats, owner-keyed on both tables.
    rows = ms.fetch_all(
        "SELECT DISTINCT ON (wm.created_at, wm.model) "
        "wm.conversation_id, wm.model, wm.created_at, wm.route_kept_local_sent "
        "FROM web_messages wm "
        "JOIN web_conversations wc "
        "  ON wc.conversation_id = wm.conversation_id AND wc.user_id = wm.user_id "
        # SCOPE-EXEMPT: the caller's own chats, owner-keyed on both tables.
        "WHERE wm.user_id = %s AND wm.role = 'assistant' "
        "  AND wm.route_path IN ('cloud', 'cleaned') "
        "  AND wm.created_at >= %s AND wm.created_at < %s "
        "ORDER BY wm.created_at, wm.model, wc.created_at ASC, wc.conversation_id ASC",
        (user_id, start.astimezone(timezone.utc), end.astimezone(timezone.utc)),
    )
    return sorted(rows, key=lambda r: r["created_at"], reverse=True)


def _chat_titles(user_id: str, conversation_ids: Sequence[str]) -> dict[str, str]:
    """Titles of the listed chats only (at most ``MAX_CHATS`` ids).

    The stored chat summary is joined only for a chat without a usable title, and only to
    take its first line as the name, the rule the sidebar uses.
    """
    if not conversation_ids:
        return {}
    ms = config.get_metadata_store()
    # SCOPE-EXEMPT: owner-keyed (web_conversations.user_id and sessions.user_id).
    rows = ms.fetch_all(
        "SELECT wc.conversation_id, wc.title AS wc_title, COALESCE(s.summary, '') AS summary "
        "FROM web_conversations wc "
        "LEFT JOIN sessions s "
        "  ON s.session_id = wc.conversation_id AND s.user_id = wc.user_id "
        " AND s.scope = 'personal' "
        " AND (wc.title IS NULL OR btrim(wc.title) = '') "
        # SCOPE-EXEMPT: owner-keyed (web_conversations.user_id and sessions.user_id).
        "WHERE wc.user_id = %s AND wc.conversation_id = ANY(%s::uuid[])",
        (user_id, [str(c) for c in conversation_ids]),
    )
    return {
        str(r["conversation_id"]): conv_svc.chat_list_title(r.get("wc_title"), r.get("summary"))
        for r in rows
    }


def recorded_since() -> datetime | None:
    """When route recording began: ``applied_at`` of migration 099 (D13). Fail-soft."""
    try:
        ms = config.get_metadata_store()
        # schema_migrations has no user data and no scope column.
        row = ms.fetch_one(
            "SELECT applied_at FROM schema_migrations WHERE filename = %s",
            (_ROUTE_MIGRATION,),
        )
        return row["applied_at"] if row else None
    except Exception as exc:  # noqa: BLE001
        _log.warning("online_activity: recorded_since read failed (%s)", type(exc).__name__)
        return None


def _group_chats(answers: Sequence[dict]) -> list[ChatEntry]:
    """Saved answers (newest first) to chats, newest ``last_at`` first. Titles come later."""
    by_chat: dict[str, list[dict]] = {}
    for a in answers:
        by_chat.setdefault(str(a["conversation_id"]), []).append(a)
    chats: list[ChatEntry] = []
    for cid, items in by_chat.items():
        models: list[str] = []
        for a in items:  # newest first, so "most recent first" falls out
            m = a.get("model") or ""
            if m and m not in models:
                models.append(m)
        chats.append(
            ChatEntry(
                conversation_id=cid,
                title="",
                answers=len(items),
                models=models,
                last_at=items[0]["created_at"],
                kept_local_sent=any(bool(a.get("route_kept_local_sent")) for a in items),
            )
        )
    chats.sort(key=lambda c: c.last_at, reverse=True)
    return chats


# ---------------------------------------------------------------------------
# Side reads (fail-soft; a failure is named in ``checks_failed``)
# ---------------------------------------------------------------------------


def _lookup_models(model_ids: Sequence[str]) -> list[str]:
    out: list[str] = []
    for m in model_ids:
        if not m:
            continue
        try:
            if config.get_model_config(m).get("tools", False):
                out.append(m)
        except config.UnknownModelError:
            continue  # a model since removed from the config: no look-ups to report
    return out


def _connected_app_last_use(user_id: str, start: datetime) -> datetime | None:
    ms = config.get_metadata_store()
    # mcp_tokens has no scope column.
    row = ms.fetch_one(
        "SELECT MAX(last_used_at) AS last_used_at FROM mcp_tokens "
        # SCOPE-EXEMPT: mcp_tokens has no scope column; the caller's own tokens.
        "WHERE user_id = %s AND last_used_at >= %s "
        # A device key is not an AI app. NULL scopes is an old, unrestricted app key.
        "  AND (scopes IS NULL OR NOT (scopes && %s::text[]))",
        (user_id, start.astimezone(timezone.utc), list(DEVICE_SCOPES)),
    )
    return row.get("last_used_at") if row else None


def _background_online(user_id: str) -> list[BackgroundTask]:
    from services.routing import path_of
    from services.task_models import resolve_task_model

    cache: dict[str, str] = {}
    out: list[BackgroundTask] = []
    for task in _BACKGROUND_TASKS:
        # Finding links runs only for memories that AI apps add.
        if task == "relation_extraction" and not config.is_mcp_enabled():
            continue
        model = resolve_task_model(task, user_id=user_id)
        if model is not None and path_of(model, cache=cache) == "cloud":
            out.append(BackgroundTask(task, model))
    return out


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


def member_week(
    user_id: str,
    week: int,
    *,
    browser_tz: str | None = None,
    now: datetime | None = None,
) -> MemberWeek:
    """Everything the member's page shows. The route-row and saved-answer reads propagate."""
    tz, source = member_timezone(user_id, browser_tz)
    start, end = week_bounds(tz, week, now=now)

    online, local = _split(_route_rows(user_ids=[user_id], start=start, end=end))
    answers = _saved_online_answers(user_id, start, end)

    all_chats = _group_chats(answers)
    listed = all_chats[:MAX_CHATS]
    titles = _chat_titles(user_id, [c.conversation_id for c in listed])
    chats = [
        ChatEntry(
            conversation_id=c.conversation_id,
            title=titles.get(c.conversation_id) or "Chat",
            answers=c.answers,
            models=c.models,
            last_at=c.last_at,
            kept_local_sent=c.kept_local_sent,
        )
        for c in listed
    ]

    if len(answers) > len(online):
        # Not a warning: the writer already warned on a lost row, and a question asked
        # seconds before the boundary whose answer was saved after it is normal.
        _log.debug("online_activity: saved online answers exceed route rows (week=%d)", week)
    by_model = _by_model(online)
    with_tools = [r for r in online if r.path != CLEANED]

    failed: list[str] = []
    lookups: list[str] = []
    connected: datetime | None = None
    background: list[BackgroundTask] = []
    try:
        # A question asked with names and numbers hidden is sent without any tools.
        lookups = _lookup_models([m.model for m in _by_model(with_tools)])
    except Exception as exc:  # noqa: BLE001
        _log.warning("online_activity: lookups check failed (%s)", type(exc).__name__)
        failed.append("lookups")
    try:
        connected = _connected_app_last_use(user_id, start)
    except Exception as exc:  # noqa: BLE001
        _log.warning("online_activity: connected apps check failed (%s)", type(exc).__name__)
        failed.append("connected_apps")
    try:
        background = _background_online(user_id)
    except Exception as exc:  # noqa: BLE001
        _log.warning("online_activity: background check failed (%s)", type(exc).__name__)
        failed.append("background")

    return MemberWeek(
        week=week,
        week_start=start,
        week_end=end,
        timezone=tz.key,
        timezone_source=source,
        online_questions=len(online),
        cleaned_questions=_cleaned(online),
        local_questions=local,
        by_model=by_model,
        kinds=_kinds(online),
        chats=chats,
        more_chats=len(all_chats) - len(listed),
        other_online=max(0, len(online) - len(answers)),
        recorded_since=recorded_since(),
        lookup_models=lookups,
        connected_app_last_used_at=connected,
        background_online=background,
        checks_failed=failed,
    )


def household_week(
    admin_user_id: str,
    week: int,
    *,
    browser_tz: str | None = None,
    now: datetime | None = None,
) -> HouseholdWeek:
    """Online counts per member and per model, in the admin's weeks. Counts only.

    No local counts (they would show each member's chat volume), times, titles, kinds or
    chat ids.
    """
    from services import users

    tz, source = member_timezone(admin_user_id, browser_tz)
    start, end = week_bounds(tz, week, now=now)

    ids = [u.id for u in users.list_users()] or [admin_user_id]
    online, _local = _split(_route_rows(user_ids=ids, start=start, end=end))

    per_member: dict[str, list[RouteRow]] = {uid: [] for uid in ids}
    for r in online:
        if r.user_id in per_member:
            per_member[r.user_id].append(r)
    try:
        labels = users.display_labels_for(ids)
    except Exception as exc:  # noqa: BLE001
        _log.warning("online_activity: member labels failed (%s)", type(exc).__name__)
        labels = {}
    members = [
        HouseholdMember(uid, labels.get(uid), len(rows), _cleaned(rows))
        for uid, rows in per_member.items()
    ]
    members.sort(key=lambda m: (m.label is None, (m.label or "").lower(), m.user_id))

    return HouseholdWeek(
        week=week,
        week_start=start,
        week_end=end,
        timezone=tz.key,
        timezone_source=source,
        members=members,
        by_model=_by_model(online),
    )


# ---------------------------------------------------------------------------
# Monday notification copy
# ---------------------------------------------------------------------------


def notification_text(online: int, cleaned: int, local: int) -> tuple[str, str] | None:
    """Title and body of the Monday notification; ``None`` when nothing was asked.

    ``cleaned`` is the part of ``online`` that went with names and numbers hidden. Counts
    only (D6): no model, title, time or chat id on a lock screen.
    """
    total = online + local
    if total == 0:
        return None
    if online == 0:
        body = "None of your chat questions went to an online AI model"
    elif online == total == 1:
        body = "Your one chat question went to an online AI model"
    else:
        body = f"{online} of your {total} chat questions went to an online AI model"
    if cleaned == 0:
        body += "."
    elif cleaned < online:
        body += f", {cleaned} of them with names and numbers hidden."
    elif online == 1:
        body += ", with names and numbers hidden."
    else:
        body += ", all with names and numbers hidden."
    return NOTIFICATION_TITLE, body
