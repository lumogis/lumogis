# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The searches a chat asked of the member's browser: table ``browser_searches`` (LUM-1211).

A row is ``waiting`` until the browser takes it, ``running`` while it signs life, then
``finished``. Every statement holds ``user_id``. There is no clean-up job: :func:`settle`
ends what is overdue whenever somebody looks. When a browser last asked, and when each
site was last offered, is kept in memory only.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from typing import Any

from models.privacy_mode import OutboundUse

import config
from services import conversations
from services import privacy_mode

WAITING_LIMIT = timedelta(minutes=10)
SILENT_LIMIT = timedelta(minutes=3)
KEEP_FINISHED = timedelta(days=1)
PRESENT_S = 120

_log = logging.getLogger(__name__)

# SCOPE-EXEMPT: a member's searches are theirs alone; no scope column.
MINE_SQL = (
    "SELECT id, state, site, stop_wanted, created_at, alive_at, finished_at "
    "FROM browser_searches WHERE user_id = %s"
)
DELETE_SQL = "DELETE FROM browser_searches WHERE id = %s::uuid AND user_id = %s"
# The conversation comes from the member's own answer row, so nobody else's can be named.
CREATE_SQL = (
    "INSERT INTO browser_searches "
    "(user_id, message_id, conversation_id, site, words, max_price, created_at) "
    "SELECT %s, message_id, conversation_id, %s, %s, %s, %s FROM web_messages "
    "WHERE message_id = %s::uuid AND user_id = %s "
    "ON CONFLICT (user_id) WHERE state <> 'finished' DO NOTHING RETURNING id"
)
# SCOPE-EXEMPT: a member's searches are theirs alone; no scope column.
ACTIVE_SQL = (
    "SELECT s.id, s.message_id, s.conversation_id, s.site, s.words, s.max_price, "
    "s.stop_wanted, c.title, "
    "s.conversation_id = (SELECT conversation_id FROM web_messages "
    "WHERE message_id = %s::uuid AND user_id = %s) AS same_chat "
    "FROM browser_searches s LEFT JOIN web_conversations c "
    "ON c.conversation_id = s.conversation_id AND c.user_id = s.user_id "
    # SCOPE-EXEMPT: the member's own search (see above).
    "WHERE s.user_id = %s AND s.state <> 'finished'"
)
MOVE_SQL = (
    "UPDATE browser_searches s SET message_id = m.message_id, conversation_id = m.conversation_id "
    "FROM web_messages m WHERE m.message_id = %s::uuid AND m.user_id = %s "
    "AND s.id = %s::uuid AND s.user_id = %s AND s.state <> 'finished' RETURNING s.id"
)
# At most one row of a member is not finished, so this takes one search, once.
# SCOPE-EXEMPT: a member's searches are theirs alone; no scope column.
TAKE_SQL = (
    "UPDATE browser_searches SET state = 'running', alive_at = %s "
    "WHERE user_id = %s AND state = 'waiting' AND NOT stop_wanted AND site = ANY(%s) "
    "RETURNING id, site, words, max_price"
)
ALIVE_SQL = (
    "UPDATE browser_searches SET alive_at = %s, done = %s, total = %s "
    "WHERE id = %s::uuid AND user_id = %s AND state = 'running' RETURNING stop_wanted"
)
RUNNING_SQL = (
    "SELECT site, words, max_price FROM browser_searches "
    "WHERE id = %s::uuid AND user_id = %s AND state = 'running'"
)
_END = "UPDATE browser_searches SET state = 'finished', finished_at = %s "
_MINE = "WHERE id = %s::uuid AND user_id = %s AND "
FINISH_SQL = _END + _MINE + "state = 'running' RETURNING message_id"
STOP_WAITING_SQL = _END + _MINE + "state = 'waiting' RETURNING message_id"
END_WAITING_SQL = _END + _MINE + "state = 'waiting' AND created_at <= %s RETURNING message_id"
END_SILENT_SQL = _END + _MINE + "state = 'running' AND alive_at <= %s RETURNING message_id"
# A running search, or a waiting one that can't end yet.
STOP_WANTED_SQL = (
    "UPDATE browser_searches SET stop_wanted = TRUE " + _MINE + "state <> 'finished' RETURNING id"
)
IN_CHAT_SQL = (
    "SELECT id, message_id, state, site, done, total FROM browser_searches "
    "WHERE conversation_id = %s::uuid AND user_id = %s AND state <> 'finished'"
)

#: member -> when a browser last asked
_asked: dict[str, float] = {}
#: member -> site -> when a browser last offered it (one browser never hides another's)
_offered: dict[str, dict[str, float]] = {}


class AnswerStillBeingWritten(Exception):
    """The search's answer is still streaming, so the search can't end yet."""


def seen(user_id: str, sites: list[str]) -> None:
    now = time.monotonic()
    _asked[user_id] = now
    _offered.setdefault(user_id, {}).update(dict.fromkeys(sites, now))


def presence(user_id: str) -> tuple[bool, frozenset[str]] | None:
    """(asked within the last two minutes, the sites offered in them), or ``None``: never
    since Core started."""
    asked = _asked.get(user_id)
    if asked is None:
        return None
    now = time.monotonic()
    offered = _offered.get(user_id, {}).items()
    return now - asked <= PRESENT_S, frozenset(s for s, at in offered if now - at <= PRESENT_S)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _end(user_id: str, sql: str, params: tuple, text: str, *, home_model: bool = False) -> bool:
    """End one search and write its answer, both or neither.

    Raises ``AnswerStillBeingWritten`` with nothing changed. An answer that can't be written
    for another reason (gone, changed) doesn't keep the search open.
    """
    ms = config.get_metadata_store()
    with ms.transaction():
        row = ms.fetch_one(sql, params)
        if row is None:
            return False
        answer_id = str(row["message_id"])
        # Asked before the write: an answer never goes back to streaming.
        if conversations.answer_is_streaming(ms, user_id=user_id, message_id=answer_id):
            raise AnswerStillBeingWritten  # rolls the end back
        conversations.replace_core_answer(
            ms, user_id=user_id, message_id=answer_id, content=text, home_model=home_model
        )
    return True


def settle(user_id: str, now: datetime | None = None) -> None:
    """End the member's overdue searches and delete finished ones older than a day."""
    from services import market_chat

    ms = config.get_metadata_store()
    now = now or _now()
    for row in ms.fetch_all(MINE_SQL, (user_id,)):
        try:
            search_id = str(row["id"])
            if row["state"] == "waiting" and row["stop_wanted"]:
                params = (now, search_id, user_id)
                _end(user_id, STOP_WAITING_SQL, params, market_chat.STOPPED_BEFORE)
            elif row["state"] == "waiting" and row["created_at"] <= now - WAITING_LIMIT:
                params = (now, search_id, user_id, now - WAITING_LIMIT)
                _end(user_id, END_WAITING_SQL, params, market_chat.never_started(row["site"]))
            elif row["state"] == "running" and row["alive_at"] <= now - SILENT_LIMIT:
                params = (now, search_id, user_id, now - SILENT_LIMIT)
                _end(user_id, END_SILENT_SQL, params, market_chat.SILENT)
            elif row["state"] == "finished" and row["finished_at"] <= now - KEEP_FINISHED:
                ms.execute(DELETE_SQL, (search_id, user_id))
        except AnswerStillBeingWritten:
            pass  # the next look ends it


def create(user_id: str, answer_id: str, site: str, words: str, max_price: float | None) -> bool:
    """``False`` when the member already has a search, or the answer isn't theirs."""
    params = (user_id, site, words, max_price, _now(), answer_id, user_id)
    return config.get_metadata_store().fetch_one(CREATE_SQL, params) is not None


def active(user_id: str, answer_id: str) -> dict[str, Any] | None:
    """The member's unfinished search; ``same_chat`` says whether ``answer_id`` is in its chat."""
    params = (answer_id, user_id, user_id)
    return config.get_metadata_store().fetch_one(ACTIVE_SQL, params)


def on_shown_path(user_id: str, search: dict, answer_id: str) -> bool:
    """Whether the search's answer is still on the chat's path down to ``answer_id``."""
    return conversations.is_on_path(
        config.get_metadata_store(),
        user_id=user_id,
        conversation_id=str(search["conversation_id"]),
        leaf_id=answer_id,
        message_id=str(search["message_id"]),
    )


def move(user_id: str, search_id: str, old_answer_id: str, answer_id: str, old_text: str) -> bool:
    """The search now answers ``answer_id``; the old answer says ``old_text``."""
    ms = config.get_metadata_store()
    with ms.transaction():
        if ms.fetch_one(MOVE_SQL, (answer_id, user_id, search_id, user_id)) is None:
            return False
        conversations.replace_core_answer(
            ms, user_id=user_id, message_id=old_answer_id, content=old_text, home_model=False
        )
    return True


def lookups_allowed(user_id: str) -> bool:
    """May this member's search words go to a website at their privacy level? Fails closed."""
    try:
        return privacy_mode.allows(user_id, OutboundUse.ONLINE_LOOKUP)
    except Exception as exc:  # noqa: BLE001 - a second fail-closed layer
        _log.warning("market_searches: privacy check failed (%s)", type(exc).__name__)
        return False


def take(user_id: str, sites: list[str]) -> dict[str, Any] | None:
    # The level can have changed since the search was asked: then it stays waiting.
    if not sites or not lookups_allowed(user_id):
        return None
    row = config.get_metadata_store().fetch_one(TAKE_SQL, (_now(), user_id, list(sites)))
    if row is None:
        return None
    price = row["max_price"]
    return {
        "id": str(row["id"]),
        "site": row["site"],
        "words": row["words"],
        "max_price": None if price is None else float(price),
    }


def heartbeat(user_id: str, search_id: str, done: int, total: int) -> bool:
    """Whether the browser should go on: ``False`` when stopped, ended or not the member's."""
    params = (_now(), done, total, search_id, user_id)
    row = config.get_metadata_store().fetch_one(ALIVE_SQL, params)
    return row is not None and not row["stop_wanted"]


def running(user_id: str, search_id: str) -> dict[str, Any] | None:
    return config.get_metadata_store().fetch_one(RUNNING_SQL, (search_id, user_id))


def finish(user_id: str, search_id: str, text: str, *, home_model: bool) -> bool:
    """``home_model``: the text holds offers the model at home read."""
    params = (_now(), search_id, user_id)
    return _end(user_id, FINISH_SQL, params, text, home_model=home_model)


def stop(user_id: str, search_id: str) -> bool:
    """A waiting search ends now; a running one at the browser's next sign of life.

    A waiting one whose answer is still streaming is noted: no browser takes it, and the
    next look ends it.
    """
    from services import market_chat

    settle(user_id)
    params = (_now(), search_id, user_id)
    try:
        if _end(user_id, STOP_WAITING_SQL, params, market_chat.STOPPED_BEFORE):
            return True
    except AnswerStillBeingWritten:
        pass  # noted below, also if a browser has taken it just now
    ms = config.get_metadata_store()
    return ms.fetch_one(STOP_WANTED_SQL, (search_id, user_id)) is not None


def stop_replaced(user_id: str, answer_id: str) -> None:
    """After a turn that replaced a question: stop the search of this chat whose answer is
    not on the path down to ``answer_id``. Never raises."""
    try:
        search = active(user_id, answer_id)
        if search and search["same_chat"] and not on_shown_path(user_id, search, answer_id):
            stop(user_id, str(search["id"]))
    except Exception as exc:  # noqa: BLE001 - the turn goes on
        _log.warning("market_searches: replaced search not stopped (%s)", type(exc).__name__)


def active_in_chat(user_id: str, conversation_id: str) -> dict[str, dict[str, Any]]:
    """The unfinished search of a chat, by the id of the answer it belongs to."""
    rows = config.get_metadata_store().fetch_all(IN_CHAT_SQL, (conversation_id, user_id))
    return {
        str(r["message_id"]): {
            "id": str(r["id"]),
            "state": r["state"],
            "site": r["site"],
            "done": r["done"],
            "total": r["total"],
        }
        for r in rows
    }
