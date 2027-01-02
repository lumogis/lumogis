# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Conversation history CRUD — list, detail, continue seed, delete (LUM-162).

LUM-994: Core saves every chat turn itself (``begin_turn`` / ``finish_turn``) into
``web_conversations`` / ``web_messages`` in the per-chat order the database assigns
(``seq``). The list reads those tables, so a chat is listed from its first message.
Summaries into memory run later from the saved transcript (``queue_chat_summary``,
``sweep_quiet_chats``).
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from typing import Any
from typing import Literal
from typing import Mapping
from typing import Sequence

from auth import UserContext
from models.api_v1 import STEPS_MAX
from models.api_v1 import THINKING_MAX_CHARS
from models.api_v1 import ChatMessageDTO
from models.api_v1 import ChatRouteDTO
from models.api_v1 import ConversationDetail
from models.api_v1 import ConversationMessage
from models.api_v1 import ConversationSummary
from models.api_v1 import EntryRefDTO
from models.api_v1 import FactRefDTO
from models.api_v1 import MessageStep
from models.browser import ActiveSearch
from models.chat_actions import PROPOSAL
from models.research import ActiveResearch
from services.context_budget import truncate_text
from services.house import now as house_now
from services.memory_purge import conversation_purge_target_exists
from services.memory_purge import is_conversation_purged
from services.memory_purge import purge_session_memory
from services.routing import RouteDecision
from services.text_safety import storable
from visibility import visible_filter

import config
from services import entity_links
from services import facts

_log = logging.getLogger(__name__)

_SUMMARY_TITLE_MAX = 80
_CONTINUE_SUMMARY_MAX_CHARS = 4000

# LUM-994 — summary timing. One constant each until someone asks for a setting.
CHAT_SUMMARY_QUIET_MINUTES = 30
CHAT_SUMMARY_SWEEP_SECONDS = 300
CHAT_SUMMARY_RETRY_AFTER_HOURS = 6
# An answer still ``streaming`` after this long reads as ``stopped`` when no process
# is writing it (a crash or a lost finaliser). Counted from the turn's start. An
# answer this process is writing stays ``streaming`` however long it runs
# (LUM-1050): ``_LIVE_ANSWERS`` decides.
_STREAMING_STALE_AFTER = timedelta(minutes=15)

_TITLE_MAX = _SUMMARY_TITLE_MAX  # one list-title length for summary and question titles
_AUTO_TITLE_PLACEHOLDERS = ("", "New chat")
_FINISH_RETRY_DELAY_S = 0.5

_SummariseStatus = Literal["queued", "up_to_date", "pending", "empty", "unavailable"]


class ConversationNotFoundError(Exception):
    """Raised when the caller has no personal conversation row for the id."""


class SummaryNotReadyError(Exception):
    """``/continue`` with ``summary_only`` on a chat that has no summary yet (LUM-1013)."""


class StaleHistoryError(Exception):
    """The turn's ``after_message_id`` is not the chat's latest saved message."""


class DuplicateMessageError(Exception):
    """``user_message_id`` is already a saved message (``web_messages_pkey``)."""


class ReplaceTargetNotFoundError(LookupError):
    """``replaces_message_id`` is not a user message of this chat (LUM-1015)."""


class AnswerInProgressError(RuntimeError):
    """The chat's latest answer is still being written by this process (LUM-1015)."""


class ForkNeedsAnswerError(ValueError):
    """Fork was asked from a question or context row; only an answer can be forked (LUM-1014)."""


class NotAnAnswerError(ValueError):
    """A rating was asked for a question or context row; only an answer can be rated (LUM-1047)."""


class NoProposalError(LookupError):
    """The answer has no card (LUM-1212)."""


class ProposalDoneError(RuntimeError):
    """The card was carried out; it cannot be declined any more."""


class TooManyPinnedError(RuntimeError):
    """The member already pins ``PINNED_MAX`` chats (LUM-1014)."""


# What an answer is saved with when the model ended with no text (``routes/api_v1/chat.py``
# ``_final_status``). A retry of such an answer replaces it, like a blank one (LUM-1014).
EMPTY_ANSWER_TEXT = "The model returned no content."

# LUM-1014 — pins. The cap is enforced at write (409); the list limit is only a safety
# bound so a pin that got past the cap another way still shows in the Pinned section.
PINNED_MAX = 50
PINNED_LIST_LIMIT = 200


# Answers this Core process is writing right now (LUM-1015). ``begin_turn`` adds the
# reserved answer id after its commit and ``finish_turn`` removes it. Core runs as one
# process (LUM-832), so after a restart the set is empty and an answer orphaned in
# ``streaming`` is never "in progress": it must not block a replace for 15 minutes.
#
# LUM-1050: the set is the authority for "live" (``_effective_status``,
# ``_is_live_answer`` and, through them, the summary readers), whatever the row's age.
# So every id ``begin_turn`` adds must reach ``finish_turn``: a leaked id would refuse
# edits on that chat until Core restarts, not for 15 minutes. In
# ``routes/api_v1/chat.py`` the guarantees are ``_ClosingStreamingResponse.__call__``'s
# shielded ``finally`` (inherited by ``_SavingStreamingResponse``), the ``except`` around
# ``_stream_response``, and in the non-stream branch the ``except``s around ``ask()`` plus
# the save straight after it;
# the only code between ``_begin_turn_or_http`` and those guards builds the ``finish``
# partial. A multi-process Core must move liveness to the database first (a lease
# column; see LUM-832's worker refusal).
_LIVE_ANSWERS: set[str] = set()
_LIVE_ANSWERS_LOCK = threading.Lock()


def _answer_is_being_written(message_id: Any) -> bool:
    """True when this process is writing the answer ``message_id`` right now."""
    if message_id is None:
        return False
    with _LIVE_ANSWERS_LOCK:
        return str(message_id) in _LIVE_ANSWERS


@dataclass(frozen=True)
class TurnIds:
    user_message_id: str
    assistant_message_id: str


@dataclass(frozen=True)
class ChatTranscript:
    """What a summary run reads: the settled part of a chat (LUM-994).

    ``messages`` are the settled user/assistant rows of the **shown path** with status
    complete/stopped and text; ``new_messages`` the same filter over the path rows above
    ``summarised_through_seq``; ``settled_count`` the length of the leading run of rows by
    ``seq`` (every branch) up to (not including) the first row that still reads
    ``streaming``.
    """

    messages: list[dict[str, str]]
    new_messages: list[dict[str, str]]
    settled_count: int
    # LUM-1014: the highest ``seq`` among the settled rows (every branch). ``new_messages``
    # are the shown-path rows above ``summarised_through_seq``; this is what a finished run
    # records so the next run starts after it.
    settled_through_seq: int = 0
    # LUM-1222: ``summarised_through_seq`` as this run read it: where noticing starts.
    through_seq: int = 0


class ActionProposalNotFoundError(Exception):
    """Raised when action_proposal_id does not exist."""

    def __init__(self, proposal_id: int) -> None:
        self.proposal_id = proposal_id
        super().__init__(f"action proposal {proposal_id} not found")


def _title_from_summary(summary: str) -> str:
    for line in (summary or "").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:_SUMMARY_TITLE_MAX]
    return "Chat"


def chat_list_title(wc_title: str | None, summary: str | None) -> str:
    """The title a chat shows in the sidebar: its own title, else the first line
    of its summary, else ``"Chat"``. One rule for every list and read path."""
    return (wc_title or "").strip() or _title_from_summary(summary or "") or "Chat"


def derive_chat_title(text: str) -> str:
    """Title of a new chat from its first question.

    Trim and collapse whitespace; empty → "New chat"; more than 80 characters →
    the first 79 plus an ellipsis. Counts code points (a Python ``str``), so an
    emoji is never split. Port of the Web's old ``deriveTitle``.
    """
    collapsed = " ".join((text or "").split())
    if not collapsed:
        return "New chat"
    return collapsed if len(collapsed) <= _TITLE_MAX else f"{collapsed[: _TITLE_MAX - 1]}…"


def _auto_title(
    current_title: str,
    title_set_by_user: bool,
    legacy_summary: str | None,
    question: str,
) -> str | None:
    """The title ``begin_turn`` should set, or ``None`` to leave it.

    Only a chat still titled ``''`` / ``'New chat'`` that the member has not renamed
    gets one. A legacy chat continued in place keeps the title it has in the list
    (from its summary); anything else is titled from the question — never from the
    seed, whose first message is the ``[Prior conversation context]`` text.
    """
    if title_set_by_user or (current_title or "").strip() not in _AUTO_TITLE_PLACEHOLDERS:
        return None
    if (legacy_summary or "").strip():
        return _title_from_summary(legacy_summary or "")
    return derive_chat_title(question)


def _seed_to_save(message_count: int, seed: list[ChatMessageDTO]) -> list[ChatMessageDTO]:
    """The messages ``begin_turn`` saves before the question: the seed, only for a chat
    that has no messages yet (a new chat, or a legacy row with ``message_count = 0``)."""
    return list(seed) if message_count == 0 else []


def _parse_source_refs(raw: Any) -> list[dict[str, Any]] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else None
    if isinstance(raw, list):
        return raw
    return None


def _parse_steps(raw: Any) -> list[MessageStep] | None:
    """Saved ``steps`` -> valid ``MessageStep``s; an invalid entry is dropped (LUM-1013)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, list):
        return None
    out: list[MessageStep] = []
    for item in raw[:STEPS_MAX]:
        try:
            out.append(MessageStep.model_validate(item))
        except Exception:  # noqa: BLE001 — a bad saved step is skipped, never fatal
            _log.debug("conversations: dropped an invalid saved step")
    return out or None


def _effective_status(row: dict[str, Any]) -> str:
    status = row.get("status") or "complete"
    if status == "streaming":
        if _answer_is_being_written(row.get("message_id")):
            return status
        created = row.get("created_at")
        if created is not None and created < datetime.now(timezone.utc) - _STREAMING_STALE_AFTER:
            return "stopped"
    return status


# ---------------------------------------------------------------------------
# LUM-1014 — chat messages form a tree (migration 094)
# ---------------------------------------------------------------------------
#
# ``web_messages`` holds every version of a chat. ``seq`` is insert order; reading order
# is the path from the chat's shown leaf (``web_conversations.current_leaf_id``) up to a
# root. Every reader of a chat reads ``shown_path`` (``tests/test_web_messages_access_
# allowlist.py`` keeps the list of readers honest).


def shown_path(rows: Sequence[Any], current_leaf_id: str | None) -> list[Any]:
    """The rows from the root down to the shown leaf, in reading order.

    ``rows`` carry ``message_id``, ``parent_message_id`` and ``seq``. The leaf is
    ``current_leaf_id`` when it names a row of ``rows``, else the row with the highest
    ``seq``. A ``NULL`` parent is a root. The walk stops at a parent that is not in
    ``rows`` and never loops.
    """
    # NOTE (LUM-1014): Python walk over the chat's rows; move to a recursive CTE if chats
    # reach thousands of rows.
    if not rows:
        return []
    by_id = {str(r["message_id"]): r for r in rows}
    leaf_id = str(current_leaf_id) if current_leaf_id is not None else None
    if leaf_id is None or leaf_id not in by_id:
        leaf_id = str(max(rows, key=lambda r: int(r["seq"]))["message_id"])
    path: list[Any] = []
    cursor: str | None = leaf_id
    for _ in range(len(rows)):
        row = by_id.get(cursor) if cursor is not None else None
        if row is None:
            break
        path.append(row)
        parent = row.get("parent_message_id")
        cursor = str(parent) if parent is not None else None
    path.reverse()
    return path


def sibling_info(rows: Sequence[Any], texts: Any) -> dict[str, tuple[list[str], bool]]:
    """Map each row that has versions to ``(ids of all its versions by seq, texts differ)``.

    Versions are the rows sharing one ``parent_message_id`` (``NULL`` too: root questions
    are versions of each other). Only rows with at least two versions are returned.
    ``texts`` maps a message id to a digest of its stripped content and is read only for
    members of such groups. A mixed group (an edit and a regenerate under one parent)
    reads as differing for every member, so the Web draws the arrows on the question.
    """
    groups: dict[str | None, list[Any]] = {}
    for r in rows:
        parent = r.get("parent_message_id")
        groups.setdefault(str(parent) if parent is not None else None, []).append(r)
    out: dict[str, tuple[list[str], bool]] = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        ordered = sorted(members, key=lambda r: int(r["seq"]))
        ids = [str(r["message_id"]) for r in ordered]
        digests = {texts.get(i) for i in ids}
        differ = len(digests) > 1
        for i in ids:
            out[i] = (list(ids), differ)
    return out


def newest_leaf_under(rows: Sequence[Any], message_id: str) -> str:
    """The highest-``seq`` descendant of ``message_id`` (itself when it has none).

    Children always have a higher ``seq`` than their parent, so that row is a leaf.
    Switching to a version therefore lands on the newest message under it.
    """
    children: dict[str, list[str]] = {}
    seq_of: dict[str, int] = {}
    for r in rows:
        mid = str(r["message_id"])
        seq_of[mid] = int(r["seq"])
        parent = r.get("parent_message_id")
        if parent is not None:
            children.setdefault(str(parent), []).append(mid)
    best = str(message_id)
    stack = [best]
    seen: set[str] = set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        if seq_of.get(cur, -1) > seq_of.get(best, -1):
            best = cur
        stack.extend(children.get(cur, ()))
    return best


def _chat_rows(ms: Any, conversation_id: str, user_id: str) -> list[dict[str, Any]]:
    """Every row of the chat, narrow: ids, parent, seq, role, status, time. No content."""
    return ms.fetch_all(
        # SCOPE-EXEMPT: owner-keyed read of the caller's own chat tree (no content).
        "SELECT message_id, parent_message_id, seq, role, status, created_at "
        "FROM web_messages WHERE conversation_id = %s::uuid AND user_id = %s "
        "ORDER BY seq ASC",
        (conversation_id, user_id),
    )


def chat_rows_for(ms: Any, user_id: str, conversation_ids: Sequence[str]) -> list[dict[str, Any]]:
    """The narrow tree rows of several chats in one query (LUM-1049 chat search).

    Same columns as ``_chat_rows`` plus ``conversation_id``; no content. Empty list in,
    empty list out, without a query.
    """
    if not conversation_ids:
        return []
    return ms.fetch_all(
        # SCOPE-EXEMPT: owner-keyed read of the caller's own chat trees (no content).
        "SELECT conversation_id, message_id, parent_message_id, seq FROM web_messages "
        "WHERE user_id = %s AND conversation_id = ANY(%s::uuid[]) "
        "ORDER BY conversation_id, seq",
        (user_id, [str(c) for c in conversation_ids]),
    )


def _version_group_ids(rows: Sequence[Any]) -> list[str]:
    """Ids of the rows that have versions (share a parent with another row)."""
    counts: dict[str | None, int] = {}
    for r in rows:
        parent = r.get("parent_message_id")
        key = str(parent) if parent is not None else None
        counts[key] = counts.get(key, 0) + 1
    return [
        str(r["message_id"])
        for r in rows
        if counts[str(r["parent_message_id"]) if r.get("parent_message_id") is not None else None]
        > 1
    ]


def _sibling_texts(
    ms: Any, conversation_id: str, user_id: str, ids: Sequence[str]
) -> dict[str, str]:
    """``md5(btrim(content))`` of the named rows: read only for members of version groups."""
    if not ids:
        return {}
    got = ms.fetch_all(
        # SCOPE-EXEMPT: owner-keyed digest of the caller's own messages.
        "SELECT message_id, md5(btrim(content)) AS digest FROM web_messages "
        "WHERE conversation_id = %s::uuid AND user_id = %s AND message_id = ANY(%s::uuid[])",
        (conversation_id, user_id, list(ids)),
    )
    return {str(r["message_id"]): r["digest"] for r in got}


def _lock_own_chat(ms: Any, user_id: str, conversation_id: str) -> dict[str, Any]:
    """Lock and return the caller's own chat header, or raise ``ConversationNotFoundError``.

    A household projection id has no ``web_conversations`` row of the caller, so it is
    refused like a missing chat. Call inside ``ms.transaction()``.
    """
    row = ms.fetch_one(
        # SCOPE-EXEMPT: owner-keyed lock on the caller's own chat row.
        "SELECT user_id, title, title_set_by_user, model, message_count, current_leaf_id, "
        "pinned_at FROM web_conversations "
        "WHERE conversation_id = %s::uuid AND user_id = %s FOR UPDATE",
        (conversation_id, user_id),
    )
    if not row or is_conversation_purged(user_id=user_id, session_id=conversation_id):
        raise ConversationNotFoundError(conversation_id)
    return row


@dataclass(frozen=True)
class CleaningContext:
    """What Core itself knows of a chat, for a question that may go online cleaned (LUM-1126)."""

    exists: bool
    model: str | None
    in_project: bool
    leaf_id: str | None
    question: str | None  # of ``question_message_id``
    earlier: list[dict[str, Any]]  # the turns before the question, oldest first
    cleaned: list[dict[str, Any]]  # every saved label list of the chat, all versions, oldest first


def cleaning_context(
    user_id: str, conversation_id: str, question_message_id: str | None
) -> CleaningContext:
    """Read the member's own chat: the shown path before the question and its label lists.

    Raises ``ConversationNotFoundError`` for a purged chat or someone else's, and
    ``ReplaceTargetNotFoundError`` when the question is not a question on the shown path. A
    chat that is not saved yet is empty. Database errors propagate.
    """
    ms = config.get_metadata_store()
    if is_conversation_purged(user_id=user_id, session_id=conversation_id):
        raise ConversationNotFoundError(conversation_id)
    head = ms.fetch_one(
        # SCOPE-EXEMPT: ownership check of one chat id; the owner is compared below.
        "SELECT user_id, model, project_id, current_leaf_id FROM web_conversations "
        "WHERE conversation_id = %s::uuid",
        (conversation_id,),
    )
    if head and head["user_id"] != user_id:
        raise ConversationNotFoundError(conversation_id)
    if not head:
        if question_message_id is not None:
            raise ReplaceTargetNotFoundError(question_message_id)
        return CleaningContext(False, None, False, None, None, [], [])
    path = shown_path(_chat_rows(ms, conversation_id, user_id), head.get("current_leaf_id"))
    ids = [str(r["message_id"]) for r in path]
    if question_message_id is not None and (
        question_message_id not in ids or path[ids.index(question_message_id)]["role"] != "user"
    ):
        raise ReplaceTargetNotFoundError(question_message_id)
    full = {
        str(r["message_id"]): r
        for r in ms.fetch_all(
            # SCOPE-EXEMPT: owner-keyed read of the caller's own path rows.
            "SELECT message_id, role, status, created_at, content, source_refs, steps, "
            "route_path, route_kept_local_seen, cleaned IS NOT NULL AS was_cleaned "
            "FROM web_messages WHERE conversation_id = %s::uuid AND user_id = %s "
            "AND message_id = ANY(%s::uuid[])",
            (conversation_id, user_id, ids),
        )
    }
    before = ids if question_message_id is None else ids[: ids.index(question_message_id)]
    lists = ms.fetch_all(
        # SCOPE-EXEMPT: owner-keyed read of the caller's own label lists.
        "SELECT cleaned FROM web_messages WHERE conversation_id = %s::uuid AND user_id = %s "
        "AND cleaned IS NOT NULL ORDER BY seq ASC",
        (conversation_id, user_id),
    )
    asked = full.get(question_message_id) if question_message_id is not None else None
    return CleaningContext(
        exists=True,
        model=head.get("model") or None,
        in_project=head.get("project_id") is not None,
        leaf_id=ids[-1] if ids else None,
        question=asked["content"] if asked else None,
        earlier=[
            {**full[i], "steps": _parse_steps(full[i].get("steps")) or []}
            for i in before
            if i in full
        ],
        cleaned=[r["cleaned"] for r in lists],
    )


def sent_text(user_id: str, conversation_id: str, message_id: str) -> dict[str, Any] | None:
    """What one of the member's own answers sent online as cleaned text (LUM-1126)."""
    row = config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: owner-keyed read of the caller's own answer.
        "SELECT cleaned, model, created_at FROM web_messages "
        "WHERE message_id = %s::uuid AND conversation_id = %s::uuid AND user_id = %s "
        "AND cleaned IS NOT NULL",
        (message_id, conversation_id, user_id),
    )
    return dict(row) if row else None


def recent_cleaned_answers(user_id: str, *, limit: int = 50) -> list[str]:
    """The beginnings of the member's newest answers made from cleaned text (LUM-1126)."""
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: owner-keyed read of the caller's own answers.
        "SELECT left(content, 4000) AS content FROM web_messages "
        "WHERE user_id = %s AND cleaned IS NOT NULL ORDER BY created_at DESC LIMIT %s",
        (user_id, limit),
    )
    return [str(r["content"] or "") for r in rows or []]


def path_ids_for_turn(
    user_id: str, conversation_id: str, replaces_message_id: str | None
) -> list[str]:
    """Message ids a turn may read earlier attachments from (LUM-1014).

    A normal turn: the shown path. A replace: the target's ancestors, not the target
    itself; ``[]`` when the target is not on the shown path. No lock is taken.
    """
    ms = config.get_metadata_store()
    head = ms.fetch_one(
        # SCOPE-EXEMPT: owner-keyed read of the caller's own chat row.
        "SELECT current_leaf_id FROM web_conversations "
        "WHERE conversation_id = %s::uuid AND user_id = %s",
        (conversation_id, user_id),
    )
    if not head:
        return []
    path = shown_path(_chat_rows(ms, conversation_id, user_id), head.get("current_leaf_id"))
    ids = [str(r["message_id"]) for r in path]
    if replaces_message_id is None:
        return ids
    if replaces_message_id not in ids:
        return []
    return ids[: ids.index(replaces_message_id)]


def _route_from_row(row: dict[str, Any]) -> ChatRouteDTO | None:
    """An answer's saved route (LUM-878); None for a question or an answer saved before.

    The reasons are not saved, so a reopened answer has none.
    """
    path = row.get("route_path")
    if row.get("role") != "assistant" or path not in ("local", "cloud", "cleaned"):
        return None
    return ChatRouteDTO(
        path=path,
        auto=bool(row.get("route_auto")),
        model=row.get("model") or "",
        reasons=[],
        kept_local_sent=bool(row.get("route_kept_local_sent")),
        hidden_items=row["hidden_items"] if isinstance(row.get("hidden_items"), int) else 0,
    )


def _entry_refs_from_row(row: dict[str, Any]) -> list[EntryRefDTO] | None:
    """An answer's saved name hints (LUM-1037); rechecked per reader by ``_recheck_entry_refs``."""
    if row.get("role") != "assistant":
        return None
    refs = entity_links.clean_saved_refs(row.get("entity_refs"))
    return [EntryRefDTO(**r) for r in refs] if refs else None


def _without_whose(refs: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """Source refs with any stored ``whose`` or ``left_family`` dropped (LUM-1037, LUM-891).

    ``whose`` is the reader's label and is never stored by Core; a client can still write
    one through the legacy append route, so no read path may echo it.
    """
    if refs is None:
        return None
    return [
        {k: v for k, v in ref.items() if k not in ("whose", "left_family")}
        if isinstance(ref, dict)
        else ref
        for ref in refs
    ]


def _proposal_from_row(row: dict[str, Any]) -> Any:
    """The saved card, or ``None``. One this Core can't read is dropped, never fatal."""
    raw = row.get("proposal")
    if raw is None:
        return None
    try:
        return PROPOSAL.validate_python(json.loads(raw) if isinstance(raw, str) else raw)
    except ValueError:
        kind = raw.get("kind") if isinstance(raw, dict) else None
        _log.warning("conversations: dropped a saved card kind=%s", str(kind)[:20])
        return None


def _message_from_row(row: dict[str, Any]) -> ConversationMessage:
    return ConversationMessage(
        message_id=str(row["message_id"]),
        seq=int(row.get("seq") or 0),
        status=_effective_status(row),  # type: ignore[arg-type]
        cut_off=bool(row.get("cut_off") or False),
        role=row["role"],
        content=row["content"],
        created_at=row["created_at"],
        model=row.get("model"),
        source_refs=_without_whose(_parse_source_refs(row.get("source_refs"))),
        action_proposal_id=row.get("action_proposal_id"),
        thinking=row.get("thinking") or None,
        steps=_parse_steps(row.get("steps")),
        route=_route_from_row(row),
        entity_refs=_entry_refs_from_row(row),
        proposal=_proposal_from_row(row),
    )


def _recheck_source_documents(user: UserContext, messages: list[ConversationMessage]) -> None:
    """Keep a saved source's ``document_id`` only while this reader can still see it (LUM-1015).

    The id was resolved when the answer streamed; a stored id is a hint, never a grant.
    One ``file_index`` query per chat read, none when no ref carries an id (every chat
    saved before this change). A ref whose id is unseen loses its ``document_id`` and its
    ``snippet``. On any failure every ref loses both, and the chat still loads.

    LUM-1037: a ref that stays also gets ``whose`` for this reader (``"yours"`` /
    ``"household"``), recomputed on every read from the row's scope and owner; a stored
    ``whose`` was already dropped by ``_message_from_row``.
    """
    refs = [
        ref
        for m in messages
        if m.role == "assistant"
        for ref in (m.source_refs or [])
        if isinstance(ref, dict) and ("document_id" in ref or "snippet" in ref)
    ]
    if not refs:
        return
    try:
        from services.document_scope import visible_documents

        visible = visible_documents(
            user, [r["document_id"] for r in refs if isinstance(r.get("document_id"), int)]
        )
    except Exception as exc:  # noqa: BLE001 — a lookup failure must not fail the chat read
        _log.warning("get_conversation: source document check failed (%s)", type(exc).__name__)
        visible = {}
    unseen = []
    for ref in refs:
        doc_id = ref.get("document_id")
        doc = visible.get(doc_id) if isinstance(doc_id, int) else None
        whose = _whose_for(doc, user.user_id) if doc is not None else None
        if whose is not None:
            ref["whose"] = whose
            continue
        ref["document_id"] = None
        ref.pop("snippet", None)
        ref.pop("whose", None)
        unseen.append(ref)
    _mark_left_family(user, [r for r in unseen if r.get("household") is True])


def _mark_left_family(user: UserContext, refs: list[dict[str, Any]]) -> None:
    """Say so when a source was a household document and is not any more (LUM-891).

    Sharing again makes a new copy with a new id, so a document the reader can see at the
    same path is linked instead. The snippet does not come back: the text may differ.
    """
    if not refs:
        return
    try:
        from services.document_scope import visible_documents_by_path

        by_path = visible_documents_by_path(user, [str(r.get("file_path") or "") for r in refs])
    except Exception as exc:  # noqa: BLE001 — a lookup failure must not fail the chat read
        _log.warning("get_conversation: household source check failed (%s)", type(exc).__name__)
        return
    for ref in refs:
        doc = by_path.get(str(ref.get("file_path") or ""))
        whose = _whose_for(doc, user.user_id) if doc is not None else None
        if doc is None or whose is None:
            ref["left_family"] = True
        else:
            ref["document_id"], ref["whose"] = doc.id, whose


def _whose_for(doc: Any, reader_id: str) -> str | None:
    """``"yours"`` / ``"household"`` for a document the reader can open; else ``None``."""
    from services.document_scope import whose_label

    return whose_label(doc.scope, doc.owner_user_id, reader_id)


def _recheck_entry_refs(user: UserContext, messages: list[ConversationMessage]) -> None:
    """Keep a saved name hint only while this reader can open the entry (LUM-1037).

    A stored id is a hint, never a grant. One query over the unique ids of the chat; none
    when no answer has hints. A message left with no hint reads ``None``. On any failure
    every message reads ``None`` and the chat still loads.

    NOTE: the asker's own *published* entry is saved as the asker's personal row id; another
    reader cannot see that row and loses the link although the shared projection is visible
    to them. No reader gets another member's messages today (LUM-582 Rung 1). When whole-chat
    transcripts ship (LUM-594), map an unseen personal id to the projection that reader can
    see (``published_from = id``) before dropping it.
    """
    answers = [m for m in messages if m.role == "assistant" and m.entity_refs]
    if not answers:
        return
    try:
        visible = entity_links.visible_entity_ids(
            user, list(dict.fromkeys(r.entity_id for m in answers for r in m.entity_refs or []))
        )
    except Exception as exc:  # noqa: BLE001 — a lookup failure must not fail the chat read
        _log.warning("get_conversation: entry link check failed (%s)", type(exc).__name__)
        for m in answers:
            m.entity_refs = None
        return
    for m in answers:
        kept = [r for r in m.entity_refs or [] if r.entity_id in visible]
        m.entity_refs = kept or None


def _attach_fact_refs(
    user: UserContext, messages: list[ConversationMessage], saved: dict[str, Any]
) -> None:
    """The saved fact ids of each answer as the facts this reader may see now (LUM-1222).

    A deleted or no longer shared fact drops out. On any failure every message reads
    ``None`` and the chat still loads.
    """
    by_message = {mid: facts.valid_ids(value) for mid, value in saved.items() if value}
    if not by_message:
        return
    try:
        refs = facts.visible_refs(user, sorted({i for ids in by_message.values() for i in ids}))
    except Exception as exc:  # noqa: BLE001 — a lookup failure must not fail the chat read
        _log.warning("get_conversation: fact check failed (%s)", type(exc).__name__)
        return
    for m in messages:
        found = [FactRefDTO(**refs[i]) for i in by_message.get(m.message_id, []) if i in refs]
        m.fact_refs = found or None


def _attach_message_attachments(
    user: UserContext, conversation_id: str, messages: list[ConversationMessage]
) -> None:
    """Add each user message's attachments (LUM-1017). Owner only; never fails the chat read.

    The messages are the caller's own (``get_conversation`` reads ``web_messages`` keyed to
    the caller), and the lookup is keyed to the caller too, so a member opening another
    member's household-shared projection has no messages here and never reaches the table.
    """
    user_ids = [m.message_id for m in messages if m.role == "user"]
    if not user_ids:
        return
    try:
        from services import chat_attachments

        found = chat_attachments.message_attachments(user, conversation_id, user_ids)
    except Exception as exc:  # noqa: BLE001 — a lookup failure must not fail the chat read
        _log.warning("get_conversation: attachment lookup failed (%s)", type(exc).__name__)
        return
    for m in messages:
        if m.message_id in found:
            m.attachments = found[m.message_id]


def _active_searches(user_id: str, conversation_id: str) -> dict[str, dict[str, Any]]:
    """The chat's unfinished search by answer id (LUM-1211); never fails the chat read."""
    try:
        from services import market_searches

        market_searches.settle(user_id)  # an overdue one ends before the chat is read
        return market_searches.active_in_chat(user_id, conversation_id)
    except Exception as exc:  # noqa: BLE001 — a lookup failure must not fail the chat read
        _log.warning("get_conversation: search lookup failed (%s)", type(exc).__name__)
        return {}


def _active_research(user_id: str, conversation_id: str) -> dict[str, dict[str, Any]]:
    """The chat's unfinished research run by answer id (LUM-48); never fails the chat read."""
    try:
        from services import research_runs

        return research_runs.active_in_chat(user_id, conversation_id)
    except Exception as exc:  # noqa: BLE001 — a lookup failure must not fail the chat read
        _log.warning("get_conversation: research lookup failed (%s)", type(exc).__name__)
        return {}


def _derive_share_fields(
    row: dict[str, Any],
    *,
    caller_user_id: str,
    shared_source_ids: set[str],
) -> tuple[str, bool]:
    """Return ``(share_status, is_owner)`` for a conversation row (LUM-582).

    A shared projection carries the publisher's ``user_id`` and a
    ``published_from`` source id; the owner's own projection is collapsed out of
    their list, so any shared-scope row that survives belongs to another member
    (``is_owner=False``). A personal source row whose id has a shared projection
    reports ``share_status='shared'`` so the owner sees their row as shared.
    """
    scope = row.get("scope") or "personal"
    # Any shared/system row the caller can see is another member's projection
    # (the caller's own is collapsed out) — mirror documents' derivation and do
    # not require ``published_from`` so a shared row is never mislabelled personal.
    if scope in ("shared", "system"):
        return "shared", row.get("user_id") == caller_user_id
    # Personal source row: shared iff the caller has a shared projection of it.
    if str(row.get("session_id")) in shared_source_ids:
        return "shared", True
    return "personal", True


def _fetch_shared_session_ids(user_id: str) -> set[str]:
    """Source session ids the caller currently has a shared projection for."""
    ms = config.get_metadata_store()
    try:
        rows = ms.fetch_all(
            # SCOPE-EXEMPT: caller-owned shared session projection sources.
            "SELECT DISTINCT published_from FROM sessions "
            "WHERE user_id = %s AND scope = 'shared' AND published_from IS NOT NULL",
            (user_id,),
        )
    except Exception as exc:  # noqa: BLE001 — best-effort enrichment
        _log.warning("list_conversations: shared-source query failed — %s", exc)
        return set()
    return {str(r["published_from"]) for r in rows if r.get("published_from") is not None}


def _row_to_summary(
    row: dict[str, Any],
    *,
    message_count: int | None = None,
    caller_user_id: str | None = None,
    shared_source_ids: set[str] | None = None,
) -> ConversationSummary:
    title = chat_list_title(row.get("wc_title"), row.get("summary"))
    share_status, is_owner = "personal", True
    if caller_user_id is not None:
        share_status, is_owner = _derive_share_fields(
            row, caller_user_id=caller_user_id, shared_source_ids=shared_source_ids or set()
        )
    return ConversationSummary(
        conversation_id=str(row["session_id"]),
        title=title,
        summary=row.get("summary") or "",
        # Last activity: the last saved message when the chat has any, else the
        # summary's own time (summary-only and household-shared rows).
        ended_at=row.get("activity") or row.get("last_message_at") or row["updated_at"],
        scope=row.get("scope") or "personal",
        message_count=message_count if message_count is not None else row.get("message_count"),
        share_status=share_status,
        is_owner=is_owner,
        # Shareable when the owner's chat has a summary (a sessions row). A saved
        # chat that has not been summarised yet waits for one (LUM-994).
        can_share=bool(row.get("has_session", True)) and is_owner,
        shared_summary=None,  # attribution text is a detail-view affordance
        pinned=bool(row.get("pinned_at")) and is_owner,
        archived=bool(row.get("archived_at")) and is_owner,
    )


def _project_ref_sql(user_id: str, project_id: str | None) -> tuple[str, tuple]:
    """``(SQL value, params)`` for a ``project_id`` column written on behalf of ``user_id``.

    A sub-select, so a project that vanished, or is another member's personal one, writes
    ``NULL`` (never an FK error, never a pointer into someone else's personal project). It
    deliberately does not look at ``allows_shared``: every caller has already checked the
    project with the real request user (an admin's rule differs from a bare id's), and every
    read of a chat's project re-checks visibility. LUM-1040.
    """
    from services import projects

    pid = projects.canonical_id(project_id)
    if pid is None:
        return "NULL", ()
    return (
        "(SELECT p.project_id FROM projects p WHERE p.project_id = %s::uuid "
        "AND (p.user_id = %s OR p.scope = 'shared'))",
        (pid, user_id),
    )


def _project_pointable(user_id: str, project_id: str) -> bool:
    """True when ``user_id`` may file a chat in the project (theirs, or shared)."""
    sql, params = _project_ref_sql(user_id, project_id)
    row = config.get_metadata_store().fetch_one(f"SELECT {sql} AS pid", params)
    return bool(row and row.get("pid"))


def _attach_project_ids(summaries: Sequence[ConversationSummary], user_id: str) -> None:
    """Set ``project_id`` on the caller's **own** chats only; other rows keep ``None`` (LUM-1040).

    A household-section row or a read-only shared chat never reveals which project another
    member filed it in. One query; a failure leaves the page without project ids.
    """
    own = [s.conversation_id for s in summaries if s.is_owner]
    if not own:
        return
    try:
        found = config.get_metadata_store().fetch_all(
            # SCOPE-EXEMPT: the caller's own chats' project pointers (owner-keyed)
            "SELECT conversation_id::text AS cid, project_id::text AS pid "
            "FROM web_conversations WHERE user_id = %s AND project_id IS NOT NULL "
            "AND conversation_id = ANY(%s::uuid[])",
            (user_id, own),
        )
    except Exception as exc:  # noqa: BLE001 - the page still lists
        _log.warning("conversation_project_ids_failed exc=%s", type(exc).__name__)
        return
    by_id = {r["cid"]: r["pid"] for r in found or []}
    for item in summaries:
        if item.is_owner:
            item.project_id = by_id.get(item.conversation_id)


def _fill_shared_by(summaries: list[ConversationSummary], rows: list[dict[str, Any]]) -> None:
    """Set ``shared_by`` on another member's shared rows (LUM-1048). Never fails the page.

    Only ``scope == "shared"`` rows the caller does not own: a ``system`` row keeps
    ``None`` even when its ``user_id`` is a real user.
    """
    targets = [
        (s, str(r.get("user_id")))
        for s, r in zip(summaries, rows)
        if s.is_owner is False and s.scope == "shared" and r.get("user_id")
    ]
    if not targets:
        return
    try:
        from services import users

        labels = users.display_labels_for(uid for _, uid in targets)
    except Exception as exc:  # noqa: BLE001 — a label lookup must not fail the list
        _log.warning("list_conversations: shared_by lookup failed — %s", exc.__class__.__name__)
        return
    for summary, uid in targets:
        summary.shared_by = labels.get(uid)


def _encode_cursor(activity: datetime, conversation_id: str) -> str:
    return f"{activity.isoformat()}|{conversation_id}"


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        ts_raw, _, cid = cursor.partition("|")
        ts = datetime.fromisoformat(ts_raw)
        if ts.tzinfo is None:
            raise ValueError("cursor time has no zone")
        return ts, str(uuid.UUID(cid))
    except (ValueError, TypeError) as exc:
        raise ValueError("invalid cursor") from exc


# The "no cursor" bound: keyset comparisons read ``(activity, id) < (bound, bound_id)``.
_CURSOR_TOP = (datetime(9999, 12, 31, tzinfo=timezone.utc), "ffffffff-ffff-ffff-ffff-ffffffffffff")


def list_conversations(
    user: UserContext,
    *,
    limit: int = 50,
    cursor: str | None = None,
    scope_filter: str | None = None,
    project_id: str | None = None,
    archived: bool = False,
) -> tuple[list[ConversationSummary], str | None]:
    """List the caller's chats, newest first, with keyset paging (LUM-994).

    ``project_id`` (LUM-1040) lists only the caller's own saved chats in that project
    (arm A without the pinned exclusion; no arms B or C). The route checks the project is
    visible first.

    Archived chats are in no list. ``archived=True`` lists only those (arm A, pinned or
    not; no arms B or C).

    A union of three arms, each read ``limit + 1`` deep below the cursor and merged in
    Python by ``(activity DESC, id DESC)`` (Postgres orders UUIDs like their lowercase
    hex strings):

    * **A** the caller's saved chats (``web_conversations`` with messages), activity =
      ``last_message_at``; ``can_share`` only when a summary (``sessions`` row) exists;
      pinned chats are left out (``list_pinned_conversations`` returns them, LUM-1014);
    * **B** the caller's personal ``sessions`` rows that have no saved chat with
      messages (summaries from before LUM-395, other clients, a summarised chat whose
      message appends failed), activity = the summary's ``updated_at``; still joined to
      the caller's ``web_conversations`` row for the title, so a renamed legacy chat
      shows its new name;
    * **C** household rows (``scope IN ('shared','system')`` under ``visible_filter``),
      activity = the projection row's own ``updated_at``, with the caller's own
      projection collapsed out (they keep their personal source).

    ``scope_filter``: ``None`` = all three arms; ``"personal"`` = A + B; ``"shared"`` /
    ``"system"`` = C narrowed to that scope; ``"household"`` = C with shared **and** system
    rows (LUM-1048, the chat list's "Shared with the household" section).

    Another member's shared row carries ``shared_by`` (the LUM-585 label, never an email);
    a failed label lookup leaves it ``None`` and still returns the page.

    Returns ``(rows, next_cursor)``; ``next_cursor`` is ``None`` on the last page. An
    invalid cursor raises ``ValueError``.
    """
    limit = max(1, min(int(limit), 100))
    bound_ts, bound_id = _decode_cursor(cursor) if cursor else _CURSOR_TOP
    ms = config.get_metadata_store()
    caller = user.user_id
    # Household rows are never the caller's own, so the caller's shared-source ids
    # (which only mark their own personal rows) are not needed there (LUM-1048).
    shared_source_ids = set() if scope_filter == "household" else _fetch_shared_session_ids(caller)
    fetch = limit + 1
    rows: list[dict[str, Any]] = []
    in_project = project_id is not None
    pinned_sql = "" if in_project or archived else "AND wc.pinned_at IS NULL"
    archived_sql = "AND wc.archived_at IS NOT NULL" if archived else "AND wc.archived_at IS NULL"
    saved_only = in_project or archived
    project_sql = "AND wc.project_id = %s::uuid" if in_project else ""
    project_params: tuple = (project_id,) if in_project else ()
    try:
        if scope_filter in (None, "personal"):
            rows.extend(
                ms.fetch_all(
                    # SCOPE-EXEMPT: arm A reads the caller's own saved chats by owner;
                    # web_conversations has a scope column but chats are personal.
                    f"""
                    SELECT wc.conversation_id AS session_id, wc.title AS wc_title,
                           wc.message_count, wc.updated_at, wc.pinned_at, wc.archived_at,
                           COALESCE(wc.last_message_at, wc.updated_at) AS activity,
                           'personal' AS scope, wc.user_id,
                           COALESCE(s.summary, '') AS summary,
                           (s.session_id IS NOT NULL) AS has_session
                    FROM web_conversations wc
                    LEFT JOIN sessions s
                      ON s.session_id = wc.conversation_id AND s.user_id = wc.user_id
                     AND s.scope = 'personal'
                    WHERE wc.user_id = %s AND wc.message_count > 0 {archived_sql}
                      {pinned_sql} {project_sql}
                      AND (COALESCE(wc.last_message_at, wc.updated_at), wc.conversation_id)
                          < (%s, %s::uuid)
                    ORDER BY COALESCE(wc.last_message_at, wc.updated_at) DESC,
                             wc.conversation_id DESC
                    LIMIT %s
                    """,
                    (caller, *project_params, bound_ts, bound_id, fetch),
                )
            )
            rows.extend(
                []
                if saved_only
                else ms.fetch_all(
                    """
                    SELECT s.session_id, s.summary, s.scope, s.updated_at,
                           s.updated_at AS activity, s.user_id, s.published_from,
                           wc.title AS wc_title, wc.message_count, TRUE AS has_session
                    FROM sessions s
                    LEFT JOIN web_conversations wc
                      ON wc.conversation_id = s.session_id AND wc.user_id = s.user_id
                    """
                    # SCOPE-EXEMPT: arm B reads the caller's own personal summaries.
                    """
                    WHERE s.user_id = %s AND s.scope = 'personal' AND s.published_from IS NULL
                      AND NOT EXISTS (
                        SELECT 1 FROM web_conversations w2
                        WHERE w2.conversation_id = s.session_id AND w2.user_id = s.user_id
                          AND w2.message_count > 0)
                      AND (s.updated_at, s.session_id) < (%s, %s::uuid)
                    ORDER BY s.updated_at DESC, s.session_id DESC
                    LIMIT %s
                    """,
                    (caller, bound_ts, bound_id, fetch),
                )
            )
        if scope_filter in (None, "shared", "system", "household") and not saved_only:
            vis_clause, vis_params = visible_filter(
                user, scope_filter if scope_filter in ("shared", "system") else None
            )
            rows.extend(
                ms.fetch_all(
                    # ``visible_filter`` emits bare ``scope``/``user_id`` — the sessions
                    # scan is a derived table so those columns stay unambiguous. The
                    # collapse predicate hides the caller's OWN shared projection (they
                    # keep the personal source, arm B). Narrowed to shared/system: the
                    # caller's personal rows are arms A and B.
                    f"""
                    SELECT s.session_id, s.summary, s.scope, s.updated_at,
                           s.updated_at AS activity, s.user_id, s.published_from,
                           wc.title AS wc_title, wc.message_count, TRUE AS has_session
                    FROM (
                        SELECT session_id, summary, scope, updated_at, user_id, published_from
                        FROM sessions
                        WHERE {vis_clause}
                          AND scope IN ('shared', 'system')
                          AND NOT (published_from IS NOT NULL AND user_id = %s)
                    ) s
                    LEFT JOIN web_conversations wc
                      ON wc.conversation_id = s.session_id AND wc.user_id = s.user_id
                    WHERE (s.updated_at, s.session_id) < (%s, %s::uuid)
                    ORDER BY s.updated_at DESC, s.session_id DESC
                    LIMIT %s
                    """,
                    (*vis_params, caller, bound_ts, bound_id, fetch),
                )
            )
    except Exception as exc:
        _log.warning("list_conversations: DB query failed — %s", exc)
        return [], None

    rows.sort(key=lambda r: (r["activity"], str(r["session_id"])), reverse=True)
    page, more = rows[:limit], len(rows) > limit
    summaries = [
        _row_to_summary(r, caller_user_id=caller, shared_source_ids=shared_source_ids) for r in page
    ]
    _fill_shared_by(summaries, page)
    _attach_project_ids(summaries, caller)
    next_cursor = None
    if more and page:
        last = page[-1]
        next_cursor = _encode_cursor(last["activity"], str(last["session_id"]))
    return summaries, next_cursor


def list_pinned_conversations(user: UserContext) -> list[ConversationSummary]:
    """The caller's pinned saved chats, newest pin first (LUM-1014).

    One owner-keyed query shaped like ``list_conversations`` arm A. ``PINNED_LIST_LIMIT`` is
    a safety bound, not the cap (the cap is enforced at write): a pin that got past it
    another way still shows here instead of vanishing from both lists.
    """
    ms = config.get_metadata_store()
    caller = user.user_id
    try:
        rows = ms.fetch_all(
            # SCOPE-EXEMPT: reads the caller's own saved chats by owner; chats are personal.
            """
            SELECT wc.conversation_id AS session_id, wc.title AS wc_title,
                   wc.message_count, wc.updated_at, wc.pinned_at,
                   COALESCE(wc.last_message_at, wc.updated_at) AS activity,
                   'personal' AS scope, wc.user_id,
                   COALESCE(s.summary, '') AS summary,
                   (s.session_id IS NOT NULL) AS has_session
            FROM web_conversations wc
            LEFT JOIN sessions s
              ON s.session_id = wc.conversation_id AND s.user_id = wc.user_id
             AND s.scope = 'personal'
            WHERE wc.user_id = %s AND wc.message_count > 0 AND wc.pinned_at IS NOT NULL
              AND wc.archived_at IS NULL
            ORDER BY wc.pinned_at DESC, wc.conversation_id DESC
            LIMIT %s
            """,
            (caller, PINNED_LIST_LIMIT),
        )
    except Exception as exc:
        _log.warning("list_pinned_conversations: DB query failed — %s", exc)
        return []
    shared_source_ids = _fetch_shared_session_ids(caller)
    pinned = [
        _row_to_summary(r, caller_user_id=caller, shared_source_ids=shared_source_ids) for r in rows
    ]
    _attach_project_ids(pinned, caller)
    return pinned


def has_archived_conversations(user: UserContext) -> bool:
    """True when the caller has an archived saved chat; a failure answers False."""
    try:
        row = config.get_metadata_store().fetch_one(
            # SCOPE-EXEMPT: the caller's own saved chats by owner; chats are personal.
            "SELECT EXISTS (SELECT 1 FROM web_conversations WHERE user_id = %s "
            "AND message_count > 0 AND archived_at IS NOT NULL) AS found",
            (user.user_id,),
        )
    except Exception as exc:  # noqa: BLE001 - the list still loads
        _log.warning("has_archived_conversations_failed exc=%s", type(exc).__name__)
        return False
    return bool(row and row.get("found"))


def get_conversation(user: UserContext, conversation_id: str) -> ConversationDetail:
    """Return conversation detail; includes verbatim messages when web_messages exist.

    Uses the ``visible_filter()`` household union so a member can open a
    conversation shared with the household (LUM-582 Rung 1). ``can_share`` is
    ``False`` for a web-only conversation with no backing (summarized) sessions
    row. ``shared_summary`` is the household-facing (editable) summary.
    """
    ms = config.get_metadata_store()
    caller = user.user_id
    vis_clause, vis_params = visible_filter(user)
    row = ms.fetch_one(
        # The projected (shared) row's own summary IS the household-facing text;
        # for the owner's personal source row it lives on the projection, joined
        # here by ``published_from``. Sessions scan wrapped in a derived table so
        # the bare ``scope``/``user_id`` in ``vis_clause`` stay unambiguous.
        f"""
        SELECT s.session_id, s.summary, s.topics, s.entities, s.scope, s.updated_at,
               s.user_id, s.published_from, wc.title AS wc_title, wc.message_count,
               wc.last_message_at, wc.model AS wc_model, wc.current_leaf_id, wc.pinned_at,
               wc.archived_at,
               (SELECT p.summary FROM sessions p
                 WHERE p.published_from = s.session_id AND p.scope = 'shared'
                 LIMIT 1) AS proj_summary
        FROM (
            SELECT session_id, summary, topics, entities, scope, updated_at,
                   user_id, published_from
            FROM sessions
            WHERE session_id = %s::uuid AND ({vis_clause})
        ) s
        LEFT JOIN web_conversations wc
          ON wc.conversation_id = s.session_id AND wc.user_id = s.user_id
        """,
        (conversation_id, *vis_params),
    )
    can_share = True
    if not row:
        # Web-only conversation (no backing sessions row) — own-scope only, and
        # not shareable until it has been summarized into a sessions row.
        wc = ms.fetch_one(
            """
            SELECT conversation_id, title, model, message_count, updated_at, scope,
                   last_message_at, current_leaf_id, pinned_at, archived_at
            FROM web_conversations
            WHERE conversation_id = %s::uuid AND user_id = %s
            """,
            (conversation_id, caller),
        )
        if not wc or is_conversation_purged(user_id=caller, session_id=conversation_id):
            raise ConversationNotFoundError(conversation_id)
        can_share = False
        row = {
            "session_id": wc["conversation_id"],
            "summary": "",
            "topics": [],
            "entities": [],
            "scope": wc.get("scope") or "personal",
            "updated_at": wc["updated_at"],
            "user_id": caller,
            "published_from": None,
            "wc_title": wc.get("title"),
            "message_count": wc.get("message_count"),
            "last_message_at": wc.get("last_message_at"),
            "wc_model": wc.get("model"),
            "current_leaf_id": wc.get("current_leaf_id"),
            "pinned_at": wc.get("pinned_at"),
            "archived_at": wc.get("archived_at"),
            "proj_summary": None,
        }

    # Before the messages are read, so a search or a research run that ends meanwhile is
    # asked about again.
    mine = str(row["user_id"]) == caller
    searches = _active_searches(caller, conversation_id) if mine else {}
    research = _active_research(caller, conversation_id) if mine else {}
    messages: list[ConversationMessage] = []
    saved_fact_refs: dict[str, Any] = {}
    try:
        from psycopg2 import errors as pg_errors

        # Rung 1 shares the summary only (snapshot), not the transcript: a
        # non-owner opening a shared projection has no web_messages keyed to the
        # projection id, so this correctly returns []. The owner viewing their own
        # source row gets their own messages: the shown path only (LUM-1014), read in
        # three steps so an abandoned version's text, thinking and steps are never loaded.
        tree = _chat_rows(ms, conversation_id, caller)
        path = shown_path(tree, row.get("current_leaf_id"))
        if path:
            versions = sibling_info(
                tree,
                _sibling_texts(ms, conversation_id, caller, _version_group_ids(tree)),
            )
            msg_rows = ms.fetch_all(
                """
                SELECT message_id, seq, status, cut_off, role, content, model, created_at,
                       source_refs, action_proposal_id, thinking, steps,
                       route_path, route_auto, route_kept_local_sent, entity_refs, proposal,
                       fact_refs, cleaned->'hidden' AS hidden_items
                FROM web_messages
                WHERE conversation_id = %s::uuid AND user_id = %s
                  AND message_id = ANY(%s::uuid[])
                ORDER BY seq ASC
                """,
                (conversation_id, caller, [str(r["message_id"]) for r in path]),
            )
            for m in msg_rows:
                msg = _message_from_row(m)
                if msg.role == "assistant":
                    saved_fact_refs[msg.message_id] = m.get("fact_refs")
                found = versions.get(msg.message_id)
                if found is not None:
                    msg.siblings, msg.siblings_differ = found
                if msg.message_id in searches:
                    msg.search = ActiveSearch(**searches[msg.message_id])
                if msg.message_id in research:
                    msg.research = ActiveResearch(**research[msg.message_id])
                messages.append(msg)
    except pg_errors.UndefinedTable:
        pass
    if messages:
        # LUM-1047: the caller's own ratings. Its own try, never inside the messages one, so a
        # database without migration 095 reads no ratings and can never drop the messages.
        try:
            rated = _ratings_for(ms, caller, [m.message_id for m in messages])
            for msg in messages:
                msg.rating = rated.get(msg.message_id)  # type: ignore[assignment]
        except pg_errors.UndefinedTable:
            pass
    _recheck_source_documents(user, messages)
    _recheck_entry_refs(user, messages)
    _attach_fact_refs(user, messages, saved_fact_refs)
    _attach_message_attachments(user, conversation_id, messages)

    # The detail query already resolved whether a shared projection exists
    # (``proj_summary``) for the owner's source row, so derive share_status from
    # it directly rather than a second ``_fetch_shared_session_ids`` round-trip.
    has_projection = row.get("proj_summary") is not None
    shared_source_ids = {str(row["session_id"])} if has_projection else set()
    summary = _row_to_summary(row, caller_user_id=caller, shared_source_ids=shared_source_ids)
    # A non-owner can never share; ``can_share`` is meaningful only for the owner.
    can_share = can_share and summary.is_owner
    # Resolve the household-facing summary: the projected row's own text for a
    # non-owner view; the projection joined via ``published_from`` for the owner.
    shared_summary = None
    if summary.share_status == "shared":
        shared_summary = (
            row.get("summary") if row.get("published_from") else row.get("proj_summary")
        )
    own_ids = [summary]
    _attach_project_ids(own_ids, caller)
    # A chat saved with the name a pulled Gemma had before gets the current one.
    route_models = [m.route.model for m in messages if m.route]
    renamed = config.canonical_model_names(
        {row.get("wc_model"), *(m.model for m in messages), *route_models}
    )
    if renamed:
        for m in messages:
            m.model = renamed.get(m.model, m.model)
            if m.route:
                m.route.model = renamed.get(m.route.model, m.route.model)
    model = row.get("wc_model") or None
    return ConversationDetail(
        project_id=summary.project_id,
        conversation_id=summary.conversation_id,
        title=summary.title,
        summary=summary.summary,
        topics=list(row.get("topics") or []),
        entities=list(row.get("entities") or []),
        ended_at=summary.ended_at,
        scope=summary.scope,
        messages=messages,
        share_status=summary.share_status,
        is_owner=summary.is_owner,
        can_share=can_share,
        shared_summary=shared_summary,
        model=renamed.get(model, model),
        read_only=not summary.is_owner,
        pinned=bool(row.get("pinned_at")) and summary.is_owner,
        archived=bool(row.get("archived_at")) and summary.is_owner,
    )


def delete_conversation(user_id: str, conversation_id: str):
    """Hard-delete conversation; raises ConversationNotFoundError when not deletable."""
    from services import cleaned_question

    cleaned_question.forget_chat(user_id, conversation_id)
    if not conversation_purge_target_exists(user_id=user_id, session_id=conversation_id):
        raise ConversationNotFoundError(conversation_id)
    return purge_session_memory(user_id=user_id, session_id=conversation_id)


def build_continue_seed(
    detail: ConversationDetail, *, summary_only: bool = False, user_id: str | None = None
) -> list[ChatMessageDTO]:
    """Slice 1: summary context message; slice 2: verbatim transcript when present.

    ``summary_only`` (LUM-1013) skips slice 2 even for a saved Web chat, so "start a new
    chat with a summary" carries a summary; an empty summary then raises
    ``SummaryNotReadyError``. Reads ``m.content`` only: thinking never enters a seed.
    """
    if summary_only:
        if not (detail.summary or "").strip():
            raise SummaryNotReadyError(detail.conversation_id)
        return _summary_seed(detail, user_id)
    verbatim = [
        ChatMessageDTO(role=m.role, content=m.content)
        for m in detail.messages
        if m.role in ("user", "assistant", "system")
    ]
    # Incomplete slice-2 sync (e.g. assistant-only rows) must not shadow the
    # slice-1 summary — that would drop the user's side of the conversation.
    if verbatim and any(m.role == "user" for m in verbatim):
        return verbatim

    return _summary_seed(detail, user_id)


# LUM-976: the seed is a model-written summary that arrives with the member's role; the
# chat tool-call check (``services.turn_taint``) recognises it by this prefix.
CONTINUE_SUMMARY_PREFIX = "[Prior conversation context]"


def _own_summary(detail: ConversationDetail, user_id: str | None) -> str:
    """The summary without what the member deleted or corrected (LUM-1222), when it is of
    their own chat; nothing of it when their marks can't be read."""
    summary = detail.summary or ""
    if user_id is None or not detail.is_owner:
        return summary
    try:
        return facts.without_forgotten(user_id, summary)
    except Exception as exc:  # noqa: BLE001 - fail closed
        _log.warning("continue: summary left out (%s)", type(exc).__name__)
        return ""


def _summary_seed(detail: ConversationDetail, user_id: str | None = None) -> list[ChatMessageDTO]:
    from services.memory import without_home_states

    topics_joined = ", ".join(detail.topics) if detail.topics else "(none)"
    # How the house was then must not answer a question about now (LUM-908).
    own = _own_summary(detail, user_id)
    raw_summary = without_home_states(own)[:_CONTINUE_SUMMARY_MAX_CHARS]
    summary_text = truncate_text(raw_summary, max_tokens=1024)
    body = f"{CONTINUE_SUMMARY_PREFIX}\nSummary: {summary_text}\nTopics: {topics_joined}"
    return [ChatMessageDTO(role="user", content=body)]


def _web_conversation_summary(user_id: str, conversation_id: str) -> ConversationSummary:
    """Build API summary from ``web_conversations`` (sessions row optional)."""
    ms = config.get_metadata_store()
    wc = ms.fetch_one(
        """
        SELECT conversation_id, title, model, message_count, updated_at, scope,
               last_message_at, pinned_at, archived_at, project_id::text AS project_id
        FROM web_conversations
        WHERE conversation_id = %s::uuid AND user_id = %s
        """,
        (conversation_id, user_id),
    )
    if not wc:
        raise ConversationNotFoundError(conversation_id)
    sess = ms.fetch_one(
        "SELECT summary FROM sessions WHERE session_id = %s AND user_id = %s",
        (conversation_id, user_id),
    )
    summary_text = (sess.get("summary") if sess else "") or ""
    title = chat_list_title(wc.get("title"), summary_text)
    return ConversationSummary(
        conversation_id=str(wc["conversation_id"]),
        title=title,
        summary=summary_text,
        # Last activity, never ``updated_at`` (a rename bumps that). LUM-994.
        ended_at=wc.get("last_message_at") or wc["updated_at"],
        scope=wc.get("scope") or "personal",
        message_count=wc.get("message_count"),
        can_share=sess is not None,
        pinned=wc.get("pinned_at") is not None,
        archived=wc.get("archived_at") is not None,
        project_id=wc.get("project_id"),
    )


def upsert_web_conversation(
    *,
    user_id: str,
    conversation_id: str,
    title: str = "",
    model: str = "",
    project_id: str | None = None,
) -> None:
    """Create or touch the web transcript header row (slice 2 sync).

    ``project_id`` (LUM-1040) is written on insert only, through the projects visibility
    rule: a project the caller cannot see writes ``NULL``.
    """
    assert_writable_conversation_id(user_id, conversation_id)
    ms = config.get_metadata_store()
    project_sql, project_params = _project_ref_sql(user_id, project_id)
    ms.execute(
        f"""
        INSERT INTO web_conversations (conversation_id, user_id, title, model, scope, project_id)
        VALUES (%s::uuid, %s, %s, %s, 'personal', {project_sql})
        ON CONFLICT (conversation_id) DO UPDATE
          SET updated_at = NOW(),
              title = CASE WHEN EXCLUDED.title <> ''
                  THEN EXCLUDED.title ELSE web_conversations.title END,
              model = CASE WHEN EXCLUDED.model <> ''
                  THEN EXCLUDED.model ELSE web_conversations.model END
          WHERE web_conversations.user_id = EXCLUDED.user_id
        """,
        (conversation_id, user_id, title, model, *project_params),
    )


def append_web_message(
    *,
    user_id: str,
    conversation_id: str,
    message_id: str,
    role: str,
    content: str,
    model: str | None = None,
    source_refs: list[dict[str, Any]] | None = None,
    action_proposal_id: int | None = None,
) -> ConversationMessage:
    """Append one message idempotently (client-supplied message_id)."""
    if is_conversation_purged(user_id=user_id, session_id=conversation_id):
        raise ConversationNotFoundError(conversation_id)
    ms = config.get_metadata_store()
    owned = ms.fetch_one(
        "SELECT conversation_id FROM web_conversations "
        "WHERE conversation_id = %s::uuid AND user_id = %s",
        (conversation_id, user_id),
    )
    if not owned:
        raise ConversationNotFoundError(conversation_id)

    if action_proposal_id is not None:
        proposal = ms.fetch_one(
            "SELECT user_id FROM action_proposals WHERE id = %s",
            (action_proposal_id,),
        )
        if not proposal:
            raise ActionProposalNotFoundError(action_proposal_id)
        if proposal["user_id"] != user_id:
            raise ConversationNotFoundError(conversation_id)

    content = storable(content)
    source_refs_param = json.dumps(storable(source_refs)) if source_refs is not None else None

    # LUM-994: messages written through this legacy route (an old cached tab, another
    # client, the open-tab upload) count as already summarised: those writers summarise
    # through the browser ``POST /session/end`` or, for uploads, not at all. The sweep
    # therefore only summarises what the chat route saved. Same transaction, after a
    # real insert (an ``ON CONFLICT`` no-op returns no row).
    with ms.transaction():
        inserted = ms.fetch_one(
            """
            INSERT INTO web_messages (
                message_id, conversation_id, user_id, role, content, model,
                source_refs, action_proposal_id
            )
            VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s, %s::jsonb, %s)
            ON CONFLICT (message_id) DO NOTHING
            RETURNING message_id
            """,
            (
                message_id,
                conversation_id,
                user_id,
                role,
                content,
                model,
                source_refs_param,
                action_proposal_id,
            ),
        )
        if inserted is not None:
            ms.execute(
                # SCOPE-EXEMPT: owner-keyed bookkeeping on the caller's own chat row.
                "UPDATE web_conversations SET summarised_message_count = message_count, "
                "archived_at = NULL, "
                "summarised_through_seq = (SELECT COALESCE(MAX(seq), 0) FROM web_messages "
                "WHERE conversation_id = %s::uuid) "
                "WHERE conversation_id = %s::uuid AND user_id = %s",
                (conversation_id, conversation_id, user_id),
            )
    row = ms.fetch_one(
        """
        SELECT message_id, seq, status, cut_off, role, content, model, created_at,
               source_refs, action_proposal_id, thinking, steps,
               route_path, route_auto, route_kept_local_sent
        FROM web_messages
        WHERE message_id = %s::uuid AND conversation_id = %s::uuid AND user_id = %s
        """,
        (message_id, conversation_id, user_id),
    )
    if not row:
        raise ConversationNotFoundError(conversation_id)
    return _message_from_row(row)


_UNSET: Any = object()


def update_web_conversation(
    *,
    user_id: str,
    conversation_id: str,
    title: str | None = None,
    model: str | None = None,
    pinned: bool | None = None,
    project_id: str | None = _UNSET,
    archived: bool | None = None,
) -> ConversationSummary:
    """Upsert slice-2 header metadata (client-minted ``conversation_id``) and pin state.

    A ``title`` that differs from the stored one is a member's rename: it also sets
    ``title_set_by_user`` so the next turn never overwrites it with an auto title.
    The route trims it and refuses an empty or > 200-character title (422).

    ``pinned`` (LUM-1014) runs **first**, so a refused pin (404 on a chat with no messages
    or no row, ``TooManyPinnedError`` at the cap) never leaves a header row created or
    renamed by the same request. ``archived`` runs next, also before the upsert, for the
    same reason; after ``pinned``, so archived wins when both are true. A request that
    carries only ``pinned`` and/or ``archived`` upserts nothing.

    ``project_id`` (LUM-1040) is tri-state: a UUID moves the chat into a project the caller
    can see (``ProjectNotFound`` otherwise, checked before anything is written), ``None``
    takes it out, and leaving it out keeps it.
    """
    if project_id is not _UNSET and project_id is not None:
        from services import projects

        if not _project_pointable(user_id, project_id):
            raise projects.ProjectNotFound()
        project_id = projects.canonical_id(project_id)
    if pinned is not None:
        set_pinned(user_id, conversation_id, pinned)
    if archived is not None:
        set_archived(user_id, conversation_id, archived)
    flags_only = pinned is not None or archived is not None
    if not flags_only or title is not None or model is not None or project_id is not _UNSET:
        upsert_web_conversation(
            user_id=user_id,
            conversation_id=conversation_id,
            title=title if title is not None else "",
            model=model if model is not None else "",
        )
    if project_id is not _UNSET:
        ref_sql, ref_params = _project_ref_sql(user_id, project_id)
        moved = config.get_metadata_store().fetch_all(
            # SCOPE-EXEMPT: owner-keyed header update on the caller's own chat row.
            f"UPDATE web_conversations SET project_id = {ref_sql} "
            "WHERE conversation_id = %s::uuid AND user_id = %s RETURNING conversation_id",
            (*ref_params, conversation_id, user_id),
        )
        if not moved:
            raise ConversationNotFoundError(conversation_id)
    if title:
        config.get_metadata_store().execute(
            # SCOPE-EXEMPT: owner-keyed header update on the caller's own chat row.
            "UPDATE web_conversations SET title_set_by_user = TRUE "
            "WHERE conversation_id = %s::uuid AND user_id = %s AND title = %s",
            (conversation_id, user_id, title),
        )
    return _web_conversation_summary(user_id, conversation_id)


def create_web_conversation(
    *, user_id: str, title: str = "", model: str = "", project_id: str | None = None
) -> ConversationSummary:
    """Mint a new empty server-backed conversation thread."""
    conversation_id = str(uuid.uuid4())
    upsert_web_conversation(
        user_id=user_id,
        conversation_id=conversation_id,
        title=title,
        model=model,
        project_id=project_id,
    )
    return ConversationSummary(
        conversation_id=conversation_id,
        title=title or "Chat",
        summary="",
        ended_at=datetime.now(timezone.utc),
        scope="personal",
        message_count=0,
    )


# ---------------------------------------------------------------------------
# LUM-994 — saving a chat turn on the server
# ---------------------------------------------------------------------------


def assert_writable_conversation_id(user_id: str, conversation_id: str) -> None:
    """Raise ``ConversationNotFoundError`` unless the caller may write chat rows under this id.

    Refused: a tombstoned id; a ``web_conversations`` row of another member; a
    ``sessions`` row with this id that is **not the caller's personal row** — another
    member's chat and every ``shared`` / ``system`` projection, the caller's own
    included (a projection id is never a write target). Used by ``begin_turn`` and by
    ``PUT /{id}`` so neither path can create a stray ``web_conversations`` row under
    someone else's session id. A foreign id answers exactly like a missing one.
    """
    if is_conversation_purged(user_id=user_id, session_id=conversation_id):
        raise ConversationNotFoundError(conversation_id)
    ms = config.get_metadata_store()
    owner = ms.fetch_one(
        # SCOPE-EXEMPT: ownership probe on the chat header, returns only the owner id.
        "SELECT user_id FROM web_conversations WHERE conversation_id = %s::uuid",
        (conversation_id,),
    )
    if owner and owner["user_id"] != user_id:
        raise ConversationNotFoundError(conversation_id)
    sess = ms.fetch_one(
        # SCOPE-EXEMPT: ownership probe on the sessions row, returns only its owner/scope.
        "SELECT user_id, scope, published_from FROM sessions WHERE session_id = %s::uuid",
        (conversation_id,),
    )
    if sess and not (
        sess["user_id"] == user_id
        and sess["scope"] == "personal"
        and sess.get("published_from") is None
    ):
        raise ConversationNotFoundError(conversation_id)


def _unique_violation_constraint(exc: Exception) -> str | None:
    """The violated constraint's name when ``exc`` is a Postgres unique violation."""
    try:
        from psycopg2 import errors as pg_errors
    except ImportError:  # pragma: no cover — psycopg2 is a hard runtime dependency
        return None
    if not isinstance(exc, pg_errors.UniqueViolation):
        return None
    diag = getattr(exc, "diag", None)
    return getattr(diag, "constraint_name", None) or ""


def _is_empty_failed_answer(
    ms: Any,
    conversation_id: str,
    user_id: str,
    target: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
) -> bool:
    """True when ``target``'s only answer is a blank ``error``/``stopped`` row with no action run.

    Such a version has nothing worth keeping, so a replace deletes it as before LUM-1014. An
    empty answer whose steps show a write that ran keeps its record as a version.
    Never an answer this process is still writing (LUM-1050).
    """
    answers = ms.fetch_all(
        # SCOPE-EXEMPT: owner-keyed read of the target's children on the caller's own chat.
        "SELECT message_id, role, status, created_at, "
        "(btrim(content) = '' OR content = %s) AS blank, steps, cleaned IS NOT NULL AS was_sent "
        "FROM web_messages WHERE conversation_id = %s::uuid AND user_id = %s "
        "AND parent_message_id = %s::uuid",
        (EMPTY_ANSWER_TEXT, conversation_id, user_id, str(target["message_id"])),
    )
    if len(answers) != 1:
        return False
    answer = answers[0]
    if answer["role"] != "assistant" or not answer["blank"]:
        return False
    if answer.get("was_sent"):
        return False  # LUM-1126: the record of what went online outlives a failed answer
    # A live ``streaming`` row already fails the status check below; this also keeps the
    # answer while ``finish_turn`` has committed its end but not yet dropped the id.
    if _answer_is_being_written(answer["message_id"]):
        return False
    if _effective_status(answer) not in ("error", "stopped"):
        return False
    if any(st.write and st.ran for st in (_parse_steps(answer.get("steps")) or [])):
        return False
    answer_id = str(answer["message_id"])
    return not any(
        r.get("parent_message_id") is not None and str(r["parent_message_id"]) == answer_id
        for r in rows
    )


def begin_turn(
    *,
    user_id: str,
    conversation_id: str,
    user_message_id: str,
    after_message_id: str | None,
    question: str,
    seed: list[ChatMessageDTO],
    model: str,
    replaces_message_id: str | None = None,
    attachment_ids: Sequence[str] = (),
    route: RouteDecision | None = None,
    conversation_model: str | None = None,
    project_id: str | None = None,
    cleaned: dict[str, Any] | None = None,
) -> TurnIds:
    """Save the question and reserve the answer row, in one transaction, before the model runs.

    ``project_id`` (LUM-1040) files a **new** chat in a project the caller can see (the
    INSERT resolves it through the projects visibility rule, ``NULL`` if it vanished); an
    existing chat keeps its stored project.

    Order matters; 1 → 4 → 4a must stay in this order (guard, lock, tombstone re-check
    under the lock, stale check under the lock):

    1. ``assert_writable_conversation_id`` — refuse purged / foreign / projection ids.
    2. ``INSERT … ON CONFLICT DO NOTHING`` the conversation.
    3. ``SELECT … FOR UPDATE`` the conversation row — serialises concurrent turns.
    4. Re-check the tombstone, now under the lock: a purge that committed between 1 and
       2 makes step 2 wait on the primary key, so this check sees it.
    4a. When ``after_message_id`` is given the chat's **shown leaf** (the end of the shown
       path, LUM-1014) must be that message, else ``StaleHistoryError`` and nothing is saved.
    4b. (LUM-1015) When ``replaces_message_id`` is given it must be a *user* message on the
       shown path, else ``ReplaceTargetNotFoundError``; a shown answer this process is
       still writing is ``AnswerInProgressError``.
    4c. (LUM-1014) The shown leaf moves to the target's parent, so the new question becomes
       the target's sibling and the target and its answers stay as an earlier version. A
       target whose only answer is empty (``error`` or ``stopped``, no text, no action run)
       is deleted instead. Step 5 is skipped: the chat already has its messages.
    5. A chat with no messages yet first saves the ``seed`` (a continued summary, a
       household-shared chat continued in a new chat), in order.
    6. Insert the question; a duplicate ``message_id`` is ``DuplicateMessageError``.
    6a. (LUM-1017) Bind ``attachment_ids`` to the question and enqueue the Library filing job
       for each not yet filed. Any refusal raises, which rolls the question back too.
    7. Insert the empty assistant row (``status 'streaming'``).
    8. Set the model and, for an untitled chat, the auto title. Writing in an archived
       chat brings it back to the list.

    ``route`` (LUM-878) is the chat router's decision, saved on the assistant row (its
    path, Auto, raw kept-local content sent, kept-local content seen). A question asked
    again keeps "kept-local content seen" from any answer of the one it replaces, unless
    Auto goes online for want of a local model. The chat's own
    model is ``conversation_model`` when given (``"auto"`` for an Auto turn, so a reopened
    chat stays on Auto); ``model``, the model that answers, is saved on the rows.

    ``cleaned`` (LUM-1126) is what is about to go online as cleaned text, with its label list. It
    is saved here, before anything is sent, so the record holds even when Core dies.

    ``seq`` comes from the database trigger. Returns the ids of the two new rows.
    """
    chat_model = conversation_model or model
    ms = config.get_metadata_store()
    assistant_message_id = str(uuid.uuid4())
    replaced_root = False
    asked_again_seeded = None
    kept_home_before = None
    # Before the transaction, so the title is derived from the question as it is saved.
    question, cleaned = storable(question), storable(cleaned)
    with ms.transaction():
        assert_writable_conversation_id(user_id, conversation_id)  # 1
        project_sql, project_params = _project_ref_sql(user_id, project_id)
        ms.execute(  # 2
            "INSERT INTO web_conversations "
            "(conversation_id, user_id, title, model, scope, project_id) "
            f"VALUES (%s::uuid, %s, '', %s, 'personal', {project_sql}) "
            "ON CONFLICT (conversation_id) DO NOTHING",
            (conversation_id, user_id, chat_model or "", *project_params),
        )
        wc = ms.fetch_one(  # 3
            "SELECT user_id, message_count, title, title_set_by_user, current_leaf_id "
            "FROM web_conversations WHERE conversation_id = %s::uuid FOR UPDATE",
            (conversation_id,),
        )
        if not wc or wc["user_id"] != user_id:
            raise ConversationNotFoundError(conversation_id)
        if is_conversation_purged(user_id=user_id, session_id=conversation_id):  # 4
            raise ConversationNotFoundError(conversation_id)
        # NOTE (LUM-1050): only a replace refuses a live answer. A plain follow-up sent
        # after one moves the shown leaf past it; branch switch is then allowed, and a
        # fork of a later answer copies the unfinished one as ``stopped``.
        if after_message_id is not None:  # 4a
            rows = _chat_rows(ms, conversation_id, user_id)
            path = shown_path(rows, wc["current_leaf_id"])
            leaf = path[-1] if path else None
            if leaf is None or str(leaf["message_id"]) != after_message_id:
                raise StaleHistoryError(conversation_id)
            if replaces_message_id is not None:  # 4b (the route guarantees after_message_id)
                target = next(
                    (
                        r
                        for r in path
                        if str(r["message_id"]) == replaces_message_id and r["role"] == "user"
                    ),
                    None,
                )
                if target is None:
                    raise ReplaceTargetNotFoundError(replaces_message_id)
                if _is_live_answer(leaf):
                    raise AnswerInProgressError(conversation_id)
                # 4c. The target stays as an earlier version (LUM-1014); the new question
                # becomes its sibling under the same parent. The one exception is a question
                # whose only answer is empty and ran no action: nothing is worth keeping.
                # NOTE (LUM-1015): entities extracted only from a replaced answer stay
                # linked to the chat (the evidence id is the chat, not the message), the
                # same property ADR 281 accepts for re-summaries.
                target_parent = (
                    str(target["parent_message_id"])
                    if target["parent_message_id"] is not None
                    else None
                )
                replaced_root = target_parent is None
                # LUM-1222: asking a copied question again does not make it the member's.
                asked_again_seeded = ms.fetch_one(
                    # SCOPE-EXEMPT: owner-keyed read of the caller's own message.
                    "SELECT 1 AS x FROM web_messages WHERE message_id = %s::uuid "
                    "AND conversation_id = %s::uuid AND user_id = %s AND seeded "
                    "AND content = %s",
                    (replaces_message_id, conversation_id, user_id, question),
                )
                # LUM-1229: asking again does not let the chat leave home. Read before
                # the old version may be deleted.
                kept_home_before = ms.fetch_one(
                    # SCOPE-EXEMPT: owner-keyed read of the caller's own answers.
                    "SELECT 1 AS x FROM web_messages WHERE parent_message_id = %s::uuid "
                    "AND conversation_id = %s::uuid AND user_id = %s AND role = 'assistant' "
                    "AND route_kept_local_seen LIMIT 1",
                    (replaces_message_id, conversation_id, user_id),
                )
                if _is_empty_failed_answer(ms, conversation_id, user_id, target, rows):
                    ms.execute(
                        "DELETE FROM web_messages WHERE message_id = %s::uuid "
                        "AND conversation_id = %s::uuid AND user_id = %s",
                        (replaces_message_id, conversation_id, user_id),
                    )
                ms.execute(
                    # SCOPE-EXEMPT: owner-keyed leaf move on the caller's own locked chat row.
                    "UPDATE web_conversations SET current_leaf_id = %s "
                    "WHERE conversation_id = %s::uuid AND user_id = %s",
                    (target_parent, conversation_id, user_id),
                )

        def _insert(message_id: str, role: str, content: str, status: str) -> None:
            ms.execute(
                "INSERT INTO web_messages "
                "(message_id, conversation_id, user_id, role, content, model, status) "
                "VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s, %s)",
                (message_id, conversation_id, user_id, role, content, model or None, status),
            )

        if replaces_message_id is None:  # 5 (a replace keeps the chat's own messages)
            for seed_message in _seed_to_save(int(wc["message_count"] or 0), seed):
                content = storable(seed_message.content)
                _insert(str(uuid.uuid4()), seed_message.role, content, "complete")
            if _seed_to_save(int(wc["message_count"] or 0), seed):
                # LUM-1222: everything saved so far is a copy; noticing skips it.
                ms.execute(
                    # SCOPE-EXEMPT: the caller's own chat, locked above.
                    "UPDATE web_messages SET seeded = TRUE "
                    "WHERE conversation_id = %s::uuid AND user_id = %s",
                    (conversation_id, user_id),
                )
        try:  # 6
            _insert(user_message_id, "user", question, "complete")
        except Exception as exc:
            if _unique_violation_constraint(exc) == "web_messages_pkey":
                raise DuplicateMessageError(user_message_id) from exc
            raise
        if attachment_ids:  # 6a
            from services import chat_attachments

            chat_attachments.bind_for_turn(
                ms=ms,
                user_id=user_id,
                ids=attachment_ids,
                conversation_id=conversation_id,
                user_message_id=user_message_id,
                replaces_message_id=replaces_message_id,
            )
        if asked_again_seeded is not None:
            ms.execute(
                # SCOPE-EXEMPT: owner-keyed write of the question this call just inserted.
                "UPDATE web_messages SET seeded = TRUE WHERE message_id = %s::uuid "
                "AND conversation_id = %s::uuid AND user_id = %s",
                (user_message_id, conversation_id, user_id),
            )
        _insert(assistant_message_id, "assistant", "", "streaming")  # 7
        if route is not None:
            ms.execute(
                # SCOPE-EXEMPT: owner-keyed write of the answer row this call just inserted.
                "UPDATE web_messages SET route_path = %s, route_auto = %s, "
                "route_kept_local_sent = %s, route_kept_local_seen = %s "
                "WHERE message_id = %s::uuid AND conversation_id = %s::uuid AND user_id = %s",
                (
                    route.path,
                    route.auto,
                    route.kept_local_sent,
                    route.kept_local_seen or (kept_home_before is not None and not route.no_local),
                    assistant_message_id,
                    conversation_id,
                    user_id,
                ),
            )
        if cleaned is not None:
            ms.execute(
                # SCOPE-EXEMPT: owner-keyed write of the answer row this call just inserted.
                "UPDATE web_messages SET cleaned = %s::jsonb "
                "WHERE message_id = %s::uuid AND conversation_id = %s::uuid AND user_id = %s",
                (json.dumps(cleaned), assistant_message_id, conversation_id, user_id),
            )

        legacy = ms.fetch_one(  # 8
            # SCOPE-EXEMPT: the caller's own personal summary row, read for its title.
            "SELECT summary FROM sessions WHERE session_id = %s::uuid AND user_id = %s "
            "AND scope = 'personal'",
            (conversation_id, user_id),
        )
        title = _auto_title(
            wc["title"],
            bool(wc["title_set_by_user"]),
            (legacy or {}).get("summary"),
            question,
        )
        if replaced_root and not wc["title_set_by_user"]:
            # The chat's first question was replaced (a new first version): the title that
            # came from the old one is stale, so derive it again from the new one.
            title = derive_chat_title(question)
        ms.execute(
            "UPDATE web_conversations "
            "SET model = CASE WHEN %s <> '' THEN %s ELSE model END, "
            "    title = COALESCE(%s, title), archived_at = NULL "
            "WHERE conversation_id = %s::uuid",
            (chat_model or "", chat_model or "", title, conversation_id),
        )
    with _LIVE_ANSWERS_LOCK:
        _LIVE_ANSWERS.add(assistant_message_id)
    return TurnIds(user_message_id=user_message_id, assistant_message_id=assistant_message_id)


# Saved in ``steps`` on an answer under Core's name whose words a model at home wrote or read
# (a card, a report, offers). Not a ``MessageStep``, so every reader drops it; only
# ``routing.answered_here`` looks for it. It says nothing about private content.
HOME_MODEL_STEP = {"kind": "home_model"}


def finish_turn(
    *,
    user_id: str,
    conversation_id: str,
    assistant_message_id: str,
    content: str,
    status: str,
    source_refs: list[dict[str, Any]] | None = None,
    cut_off: bool = False,
    thinking: str | None = None,
    steps: list[dict[str, Any]] | None = None,
    model: str | None = None,
    kept_local_seen: bool = False,
    kept_local_sent: bool = False,
    entity_refs: list[dict[str, Any]] | None = None,
    proposal: dict[str, Any] | None = None,
    home_model: bool = False,
    fact_refs: list[str] | None = None,
) -> None:
    """Write the end of an answer: its text, status and sources. Never raises.

    ``entity_refs`` (LUM-1037) are the names of entries found in a complete answer, saved as
    hints beside it (a hint, never a grant: every read rechecks them per reader). Like the
    display columns, they can never cost the answer: the second attempt runs without them.

    ``proposal`` (LUM-1212) is the card of a prepared action. The second attempt runs without
    it, so the text is saved even where the card can't be.

    ``fact_refs`` (LUM-1222) are the ids of the facts the answer used, rechecked per reader
    on every read and dropped with the other hints in the second attempt.

    ``kept_local_seen`` (LUM-878) marks the answer as having held a piece Auto keeps on
    this computer (a tool returned a filed email during the answer); ``kept_local_sent``
    that such a piece went online raw (a tool result on an online answer the member chose).
    Neither clears a flag ``begin_turn`` set. ``home_model`` saves ``HOME_MODEL_STEP``.

    ``thinking`` and ``steps`` (LUM-1013) are display data in their own columns, never in
    ``content``. They are cleaned first, and when the first attempt fails the second
    saves the answer without them: the display columns can never cost the answer.
    ``model`` replaces the saved model only when given (privacy mode ran another one).

    The ``WHERE status = 'streaming'`` guard makes a second call a no-op. When a row
    was updated, ``last_message_at`` moves to now, so the quiet period and the list
    order count from the end of the answer, not from the question. A purged chat's row
    is gone and nothing is updated. On a database error it retries once after 0.5 s (it
    runs in the finaliser's worker thread, where latency does not matter), then logs
    ids only and gives up: the row stays ``streaming`` and reads ``stopped`` after 15
    minutes.
    """
    try:
        _finish_turn(
            user_id=user_id,
            conversation_id=conversation_id,
            assistant_message_id=assistant_message_id,
            content=content,
            status=status,
            source_refs=source_refs,
            cut_off=cut_off,
            thinking=thinking,
            steps=steps,
            model=model,
            kept_local_seen=kept_local_seen,
            kept_local_sent=kept_local_sent,
            entity_refs=entity_refs,
            proposal=proposal,
            home_model=home_model,
            fact_refs=fact_refs,
        )
    finally:
        with _LIVE_ANSWERS_LOCK:
            _LIVE_ANSWERS.discard(assistant_message_id)


def replace_core_answer(
    cur_or_ms: Any, *, user_id: str, message_id: str, content: str, home_model: bool
) -> bool:
    """Write new text into a finished answer of Core's own (LUM-1211: a search's result).

    ``home_model``: a model at home wrote or read what is in the text (a report, offers);
    a fixed sentence is nobody's.
    ``False`` when there is no such answer of this member: nothing is written.
    """
    row = cur_or_ms.fetch_one(
        # SCOPE-EXEMPT: owner-keyed write of the caller's own answer row.
        "UPDATE web_messages SET content = %s, "
        "steps = CASE WHEN %s THEN COALESCE(steps, '[]'::jsonb) || %s::jsonb ELSE steps END "
        "WHERE message_id = %s::uuid AND user_id = %s "
        "AND role = 'assistant' AND model = 'Lumogis' AND status = 'complete' "
        "RETURNING conversation_id",
        (storable(content), home_model, json.dumps([HOME_MODEL_STEP]), message_id, user_id),
    )
    if row is None:
        _log.info("replace_core_answer: no answer to write message_id=%s", message_id)
        return False
    cur_or_ms.execute(
        # SCOPE-EXEMPT: owner-keyed bookkeeping on the caller's own chat row.
        "UPDATE web_conversations SET updated_at = NOW() "
        "WHERE conversation_id = %s::uuid AND user_id = %s",
        (str(row["conversation_id"]), user_id),
    )
    return True


def answer_is_streaming(cur_or_ms: Any, *, user_id: str, message_id: str) -> bool:
    """Whether one of the member's answers is still being written (LUM-1211).

    A row left ``streaming`` by a crash reads as ``stopped`` after a while and is not.
    """
    row = cur_or_ms.fetch_one(
        # SCOPE-EXEMPT: owner-keyed read of the caller's own answer row.
        "SELECT message_id, status, created_at FROM web_messages "
        "WHERE message_id = %s::uuid AND user_id = %s AND role = 'assistant'",
        (message_id, user_id),
    )
    return row is not None and _effective_status(row) == "streaming"


def core_answer_chat(cur_or_ms: Any, *, user_id: str, message_id: str) -> str | None:
    """The chat of one of the member's answers, or ``None`` when the answer is gone."""
    row = cur_or_ms.fetch_one(
        # SCOPE-EXEMPT: owner-keyed read of the caller's own answer row.
        "SELECT conversation_id FROM web_messages "
        "WHERE message_id = %s::uuid AND user_id = %s AND role = 'assistant'",
        (message_id, user_id),
    )
    return None if row is None else str(row["conversation_id"])


def end_left_over(started: str, text: str) -> None:
    """At start-up: an answer of Core's that still says a run has started gets ``text``.

    Core is one process, so nothing can be running then. Never raises.
    """
    try:
        config.get_metadata_store().execute(
            # SCOPE-EXEMPT: start-up repair over every member's answers, exact text only.
            "UPDATE web_messages SET content = %s "
            "WHERE role = 'assistant' AND model = 'Lumogis' AND content = %s",
            (text, started),
        )
    except Exception as exc:  # noqa: BLE001 - Core starts anyway
        _log.warning("end_left_over: failed (%s)", type(exc).__name__)


def is_on_path(
    ms: Any, *, user_id: str, conversation_id: str, leaf_id: str, message_id: str
) -> bool:
    """Whether ``message_id`` is on the chat's path from the root down to ``leaf_id``."""
    path = shown_path(_chat_rows(ms, conversation_id, user_id), leaf_id)
    return any(str(r["message_id"]) == message_id for r in path)


def _clean_display(
    thinking: str | None, steps: list[dict[str, Any]] | None
) -> tuple[str | None, str | None]:
    """Make thinking and steps safe for Postgres: (text or None, JSON text or None).

    Both go through ``storable``. A step that fails ``MessageStep`` or JSON encoding is
    dropped. Never raises (LUM-1013).
    """
    text = storable(thinking or "")[: THINKING_MAX_CHARS + 1]
    out: list[dict[str, Any]] = []
    for raw in (steps or [])[:STEPS_MAX]:
        try:
            step = MessageStep.model_validate(storable(raw)).model_dump()
            json.dumps(step)
            out.append(step)
        except Exception:  # noqa: BLE001 — one bad step must not cost the others
            _log.debug("conversations: dropped a step that could not be saved")
    try:
        steps_json = json.dumps(out) if out else None
    except (TypeError, ValueError):
        steps_json = None
    return (text if text.strip() else None), steps_json


def _entity_refs_json(entity_refs: list[dict[str, Any]] | None) -> str | None:
    """JSON text of the saved name hints, or ``None`` when there are none. Never raises."""
    cleaned = entity_links.clean_saved_refs(storable(entity_refs)) if entity_refs else None
    return json.dumps(cleaned) if cleaned else None


def _finish_turn(
    *,
    user_id: str,
    conversation_id: str,
    assistant_message_id: str,
    content: str,
    status: str,
    source_refs: list[dict[str, Any]] | None,
    cut_off: bool,
    thinking: str | None = None,
    steps: list[dict[str, Any]] | None = None,
    model: str | None = None,
    kept_local_seen: bool = False,
    kept_local_sent: bool = False,
    entity_refs: list[dict[str, Any]] | None = None,
    proposal: dict[str, Any] | None = None,
    home_model: bool = False,
    fact_refs: list[str] | None = None,
) -> None:
    # Cleaned before the first attempt: one refused character would fail both (LUM-1188).
    content, model = storable(content), storable(model)
    refs = json.dumps(storable(source_refs)) if source_refs else None
    thinking_clean, steps_json = _clean_display(thinking, steps)
    if home_model:
        kept = json.loads(steps_json or "[]")[: STEPS_MAX - 1]
        steps_json = json.dumps([*kept, HOME_MODEL_STEP])
    entity_refs_json = _entity_refs_json(entity_refs)
    proposal_json = json.dumps(storable(proposal)) if proposal else None
    fact_refs_json = json.dumps(fact_refs) if fact_refs else None
    for attempt in (1, 2):
        if attempt == 2:
            # Without its steps an answer made with a tool looks plain: keep it at home.
            kept_local_seen = kept_local_seen or steps_json is not None
            thinking_clean, steps_json, entity_refs_json = None, None, None
            proposal_json = None
            fact_refs_json = None
        try:
            ms = config.get_metadata_store()
            with ms.transaction():
                updated = ms.fetch_one(
                    # SCOPE-EXEMPT: owner-keyed write of the caller's own answer row.
                    "UPDATE web_messages SET content = %s, status = %s, cut_off = %s, "
                    "thinking = %s, steps = %s::jsonb, model = COALESCE(%s, model), "
                    "source_refs = COALESCE(%s::jsonb, source_refs), "
                    # LUM-1037: named only when there are hints, so attempt 2 (and any turn
                    # without links) saves the answer even where the column is missing. The
                    # chat read and fork still name it: the boot-time migration runner is
                    # their guard, as for the 099 route columns.
                    + ("entity_refs = %s::jsonb, " if entity_refs_json is not None else "")
                    + ("proposal = %s::jsonb, " if proposal_json is not None else "")
                    + ("fact_refs = %s::jsonb, " if fact_refs_json is not None else "")
                    + "route_kept_local_seen = route_kept_local_seen OR %s, "
                    "route_kept_local_sent = route_kept_local_sent OR %s "
                    "WHERE message_id = %s::uuid AND conversation_id = %s::uuid "
                    "AND user_id = %s AND status = 'streaming' RETURNING message_id",
                    (
                        content,
                        status,
                        cut_off,
                        thinking_clean,
                        steps_json,
                        model,
                        refs,
                        *((entity_refs_json,) if entity_refs_json is not None else ()),
                        *((proposal_json,) if proposal_json is not None else ()),
                        *((fact_refs_json,) if fact_refs_json is not None else ()),
                        bool(kept_local_seen),
                        bool(kept_local_sent),
                        assistant_message_id,
                        conversation_id,
                        user_id,
                    ),
                )
                if updated is None:
                    # The question was deleted or the chat purged mid-answer, or a
                    # second call: not an error, but leave a trace (LUM-1050).
                    _log.info(
                        "finish_turn: no streaming row to update conversation_id=%s message_id=%s",
                        conversation_id,
                        assistant_message_id,
                    )
                else:
                    ms.execute(
                        # SCOPE-EXEMPT: owner-keyed bookkeeping on the caller's own chat row.
                        "UPDATE web_conversations "
                        "SET last_message_at = GREATEST(last_message_at, NOW()) "
                        "WHERE conversation_id = %s::uuid AND user_id = %s",
                        (conversation_id, user_id),
                    )
            return
        except Exception as exc:  # noqa: BLE001 — never raise into stream teardown
            if attempt == 1:
                time.sleep(_FINISH_RETRY_DELAY_S)
                continue
            _log.warning(
                "finish_turn: could not save the answer conversation_id=%s message_id=%s: %s",
                conversation_id,
                assistant_message_id,
                type(exc).__name__,
            )


# ---------------------------------------------------------------------------
# LUM-994 — summaries from the saved transcript
# ---------------------------------------------------------------------------


def queue_chat_summary(
    user_id: str, conversation_id: str, *, respect_retry_backoff: bool
) -> _SummariseStatus:
    """Queue a ``chat_summary`` job for a chat when one is due; say why when not.

    One transaction under the owner row lock, so two concurrent callers enqueue once.
    Raises ``ConversationNotFoundError`` for a missing / foreign / purged chat.
    """
    import services.batch_handlers  # noqa: F401 — registers the ``chat_summary`` kind
    from models.sessions import ChatSummaryPayload

    from services import batch_queue
    from services import market_searches
    from services import memory

    ms = config.get_metadata_store()
    market_searches.settle(user_id)  # an overdue search must not hold the summary back
    with ms.transaction():
        row = ms.fetch_one(
            # SCOPE-EXEMPT: owner-keyed read of the caller's own chat row, locked.
            "SELECT message_count, summarised_message_count FROM web_conversations "
            "WHERE conversation_id = %s::uuid AND user_id = %s FOR UPDATE",
            (conversation_id, user_id),
        )
        if row is None or is_conversation_purged(user_id=user_id, session_id=conversation_id):
            raise ConversationNotFoundError(conversation_id)
        if int(row["message_count"] or 0) == 0:
            return "empty"
        if int(row["summarised_message_count"] or 0) >= int(row["message_count"]):
            return "up_to_date"
        if memory.session_summary_model(user_id) is None:
            return "unavailable"
        streaming = ms.fetch_all(
            # SCOPE-EXEMPT: the chat whose owner row is locked above; ids and times only.
            "SELECT message_id, status, created_at FROM web_messages "
            "WHERE conversation_id = %s::uuid AND status = 'streaming'",
            (conversation_id,),
        )
        if any(_effective_status(r) == "streaming" for r in streaming):
            return "pending"
        # The answer still says that a search or a research run is on: summarise its result.
        if _answers_still_worked_on(user_id, conversation_id):
            return "pending"
        if ms.fetch_one(
            # SCOPE-EXEMPT: user_batch_jobs is queue state, matched by the chat's id.
            "SELECT 1 FROM user_batch_jobs "
            "WHERE kind IN ('session_end', 'chat_summary') "
            "AND payload->>'session_id' = %s AND status IN ('pending', 'running') LIMIT 1",
            (conversation_id,),
        ):
            return "pending"
        if respect_retry_backoff and ms.fetch_one(
            # SCOPE-EXEMPT: user_batch_jobs is queue state, matched by the chat's id.
            "SELECT 1 FROM user_batch_jobs "
            "WHERE kind = 'chat_summary' AND payload->>'session_id' = %s AND status = 'dead' "
            "AND finished_at > NOW() - (%s * INTERVAL '1 hour') LIMIT 1",
            (conversation_id, CHAT_SUMMARY_RETRY_AFTER_HOURS),
        ):
            return "pending"
        batch_queue.enqueue(
            user_id=user_id,
            kind="chat_summary",
            payload=ChatSummaryPayload(session_id=conversation_id),
        )
        return "queued"


def sweep_quiet_chats(*, now: datetime | None = None, batch: int = 50) -> int:
    """Queue a summary for chats that have been quiet for 30 minutes. Returns the count queued.

    Two steps so blocked chats never hide newer eligible ones behind the ``LIMIT``:
    (1) members with a quiet unsummarised chat and a summary model; (2) the chats,
    with the exclusions (answer still streaming, summary job pending/running, a
    ``chat_summary`` job that went ``dead`` in the last 6 h) in the SQL itself.
    ``queue_chat_summary`` re-checks everything under the row lock and stays the
    authority; a row that raises is logged and skipped. The ``streaming`` exclusion here
    is by age only (SQL cannot see ``_LIVE_ANSWERS``); ``queue_chat_summary`` re-checks
    liveness and returns ``pending`` for an answer Core is still writing (LUM-1050).
    Such a chat, once past 15 minutes, holds one ``LIMIT`` slot until the answer ends.
    """
    from services import memory

    now = now or datetime.now(timezone.utc)
    quiet_before = now - timedelta(minutes=CHAT_SUMMARY_QUIET_MINUTES)
    ms = config.get_metadata_store()
    candidates = ms.fetch_all(
        # SCOPE-EXEMPT: operational sweep over every member's quiet chats; reads ids only.
        "SELECT DISTINCT user_id FROM web_conversations "
        "WHERE message_count > summarised_message_count AND last_message_at < %s",
        (quiet_before,),
    )
    users = [r["user_id"] for r in candidates if memory.session_summary_model(r["user_id"])]
    if not users:
        return 0
    rows = ms.fetch_all(
        # SCOPE-EXEMPT: operational sweep; user_batch_jobs is queue state.
        """
        SELECT wc.conversation_id::text AS conversation_id, wc.user_id
        FROM web_conversations wc
        WHERE wc.message_count > wc.summarised_message_count
          AND wc.last_message_at < %s
          AND wc.user_id = ANY(%s)
          AND NOT EXISTS (
            SELECT 1 FROM web_messages m
            WHERE m.conversation_id = wc.conversation_id AND m.status = 'streaming'
              AND m.created_at > %s)
          AND NOT EXISTS (
            SELECT 1 FROM user_batch_jobs j
            WHERE j.kind IN ('session_end', 'chat_summary')
              AND j.payload->>'session_id' = wc.conversation_id::text
              AND j.status IN ('pending', 'running'))
          AND NOT EXISTS (
            SELECT 1 FROM user_batch_jobs j
            WHERE j.kind = 'chat_summary'
              AND j.payload->>'session_id' = wc.conversation_id::text
              AND j.status = 'dead' AND j.finished_at > %s)
        ORDER BY wc.last_message_at ASC
        LIMIT %s
        """,
        (
            quiet_before,
            users,
            now - _STREAMING_STALE_AFTER,
            now - timedelta(hours=CHAT_SUMMARY_RETRY_AFTER_HOURS),
            batch,
        ),
    )
    queued = 0
    for r in rows:
        try:
            status = queue_chat_summary(
                r["user_id"], r["conversation_id"], respect_retry_backoff=True
            )
        except Exception:  # noqa: BLE001 — one bad row must not stop the sweep
            _log.exception(
                "chat_summary_sweep: row failed conversation_id=%s", r["conversation_id"]
            )
            continue
        if status == "queued":
            queued += 1
    return queued


#: Stands for an answer about the house in what a chat's summary is made of.
HOUSE_ANSWER_NOTE = "(Lumogis looked at the house and said how it was at that moment.)"
_HOUSE_ANSWER_MAX = 600


def _read_the_house(steps: Any) -> bool:
    return any(st.ran and st.tool in house_now.READS for st in (_parse_steps(steps) or []))


def _answers_still_worked_on(user_id: str, conversation_id: str) -> set[str]:
    """The answers of a chat that a price search or a research run is still working on: they
    still say that it is on. A lookup that fails counts as none."""
    from services import market_searches
    from services import research_runs

    ids: set[str] = set()
    for source in (market_searches, research_runs):
        try:
            ids.update(source.active_in_chat(user_id, conversation_id))
        except Exception as exc:  # noqa: BLE001 - never fails the summary
            _log.warning("conversations: unfinished answers not read (%s)", type(exc).__name__)
    return ids


def load_transcript_for_summary(user_id: str, conversation_id: str) -> ChatTranscript:
    """Read a chat's settled transcript for a summary run (see ``ChatTranscript``).

    Reads the **shown path** (LUM-1014); "new" is by ``seq > summarised_through_seq``, not
    by position, because a path is no longer a prefix of the chat.

    An answer that read the house is only named, not quoted: "the front door is locked" was true
    then, and a summary that keeps it would answer the same question months later (LUM-908).
    """
    ms = config.get_metadata_store()
    head = ms.fetch_one(
        # SCOPE-EXEMPT: owner-keyed read of the caller's own chat row.
        "SELECT current_leaf_id, summarised_through_seq FROM web_conversations "
        "WHERE conversation_id = %s::uuid AND user_id = %s",
        (conversation_id, user_id),
    )
    through = int((head or {}).get("summarised_through_seq") or 0)
    # Before the rows: a result that lands in between is then read by the next run.
    unfinished = _answers_still_worked_on(user_id, conversation_id)
    rows = _chat_rows(ms, conversation_id, user_id)
    settled: list[dict[str, Any]] = []
    for r in rows:
        if _effective_status(r) == "streaming" or str(r["message_id"]) in unfinished:
            break
        settled.append(r)
    settled_ids = {str(r["message_id"]) for r in settled}
    path = [
        r
        for r in shown_path(rows, (head or {}).get("current_leaf_id"))
        if str(r["message_id"]) in settled_ids
    ]
    content_by_id: dict[str, str] = {}
    if path:
        for c in ms.fetch_all(
            # SCOPE-EXEMPT: owner-keyed read of the caller's own transcript.
            "SELECT message_id, content, steps FROM web_messages "
            "WHERE conversation_id = %s::uuid AND user_id = %s "
            "AND message_id = ANY(%s::uuid[])",
            (conversation_id, user_id, [str(r["message_id"]) for r in path]),
        ):
            content = c["content"]
            if (content or "").strip() and _read_the_house(c.get("steps")):
                # A long answer is about something else as well.
                other = (
                    house_now.without_states(content) if len(content) > _HOUSE_ANSWER_MAX else ""
                )
                content = f"{HOUSE_ANSWER_NOTE}\n{other}".strip()
            content_by_id[str(c["message_id"])] = content

    def _keep(items: list[dict[str, Any]]) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for r in items:
            content = content_by_id.get(str(r["message_id"])) or ""
            if (
                r["role"] in ("user", "assistant")
                and (r.get("status") or "complete") in ("complete", "stopped", "streaming")
                and content.strip()
            ):
                out.append({"role": r["role"], "content": content})
        return out

    return ChatTranscript(
        messages=_keep(path),
        new_messages=_keep([r for r in path if int(r["seq"]) > through]),
        settled_count=len(settled),
        settled_through_seq=max((int(r["seq"]) for r in settled), default=0),
        through_seq=through,
    )


def member_messages_since(user_id: str, conversation_id: str, after_seq: int) -> list[str]:
    """What the member typed on the shown path above ``after_seq`` (LUM-1222).

    Never answers, attachments, or ``seeded`` rows: a continued chat starts with copied
    rows that can be another member's questions or a model's summary.
    """
    ms = config.get_metadata_store()
    head = ms.fetch_one(
        # SCOPE-EXEMPT: owner-keyed read of the caller's own chat row.
        "SELECT current_leaf_id FROM web_conversations "
        "WHERE conversation_id = %s::uuid AND user_id = %s",
        (conversation_id, user_id),
    )
    rows = _chat_rows(ms, conversation_id, user_id)
    ids = [
        str(r["message_id"])
        for r in shown_path(rows, (head or {}).get("current_leaf_id"))
        if r["role"] == "user" and int(r["seq"]) > after_seq
    ]
    if not ids:
        return []
    found = ms.fetch_all(
        # SCOPE-EXEMPT: owner-keyed read of the caller's own messages.
        "SELECT content FROM web_messages WHERE conversation_id = %s::uuid AND user_id = %s "
        "AND message_id = ANY(%s::uuid[]) AND NOT seeded ORDER BY seq",
        (conversation_id, user_id, ids),
    )
    return [r["content"] for r in found if (r["content"] or "").strip()]


def mark_summarised(
    user_id: str,
    conversation_id: str,
    settled_count: int,
    through_seq: int | None = None,
) -> None:
    """Record how far memory has caught up with this chat (never moves backwards).

    ``through_seq`` (LUM-1014) also moves ``summarised_through_seq``; ``None`` leaves it.
    """
    ms = config.get_metadata_store()
    if through_seq is None:
        ms.execute(
            # SCOPE-EXEMPT: owner-keyed bookkeeping on the caller's own chat row.
            "UPDATE web_conversations "
            "SET summarised_message_count = GREATEST(summarised_message_count, %s) "
            "WHERE conversation_id = %s::uuid AND user_id = %s",
            (settled_count, conversation_id, user_id),
        )
        return
    ms.execute(
        # SCOPE-EXEMPT: owner-keyed bookkeeping on the caller's own chat row.
        "UPDATE web_conversations "
        "SET summarised_message_count = GREATEST(summarised_message_count, %s), "
        "    summarised_through_seq = GREATEST(summarised_through_seq, %s) "
        "WHERE conversation_id = %s::uuid AND user_id = %s",
        (settled_count, through_seq, conversation_id, user_id),
    )


# ---------------------------------------------------------------------------
# LUM-1014 — versions, fork, pin
# ---------------------------------------------------------------------------


def _is_live_answer(row: Mapping[str, Any] | None) -> bool:
    """True when ``row`` is an answer this process is still writing, whatever its age (LUM-1050)."""
    return (
        row is not None
        and row["role"] == "assistant"
        and (row.get("status") or "complete") == "streaming"
        and _answer_is_being_written(row["message_id"])
    )


def _shown_leaf_is_live(rows: Sequence[Mapping[str, Any]], current_leaf_id: Any) -> bool:
    """True when the shown path ends in an answer this process is still writing."""
    path = shown_path(rows, current_leaf_id)
    return _is_live_answer(path[-1] if path else None)


def switch_branch(user: UserContext, conversation_id: str, message_id: str) -> ConversationDetail:
    """Show the version that holds ``message_id`` (any role of this chat), then return the chat.

    The shown leaf becomes the **newest message under** ``message_id`` (its highest-``seq``
    descendant), not the one last viewed. Refused while the shown answer is being written.
    ``summarised_through_seq`` drops to the chosen message's parent so the next summary run
    reads the chosen branch again.
    """
    ms = config.get_metadata_store()
    user_id = user.user_id
    with ms.transaction():
        head = _lock_own_chat(ms, user_id, conversation_id)
        rows = _chat_rows(ms, conversation_id, user_id)
        chosen = next((r for r in rows if str(r["message_id"]) == message_id), None)
        if chosen is None:
            raise ReplaceTargetNotFoundError(message_id)
        if _shown_leaf_is_live(rows, head["current_leaf_id"]):
            raise AnswerInProgressError(conversation_id)
        parent_seq = 0
        if chosen["parent_message_id"] is not None:
            parent = next(
                (r for r in rows if str(r["message_id"]) == str(chosen["parent_message_id"])),
                None,
            )
            parent_seq = int(parent["seq"]) if parent is not None else 0
        # NOTE (LUM-1014): lowering summarised_through_seq re-extracts the chosen branch;
        # repeats inflate mention_count, never duplicate entities.
        ms.execute(
            # SCOPE-EXEMPT: owner-keyed header update on the caller's own locked chat row.
            "UPDATE web_conversations SET current_leaf_id = %s::uuid, "
            "summarised_through_seq = LEAST(summarised_through_seq, %s) "
            "WHERE conversation_id = %s::uuid AND user_id = %s",
            (newest_leaf_under(rows, message_id), parent_seq, conversation_id, user_id),
        )
    return get_conversation(user, conversation_id)


def _fork_title(source_title: str | None) -> str:
    """``"<title> (fork)"``, the title cut so the whole stays within 200 characters."""
    t = (source_title or "").strip() or "Chat"
    if len(t) > 193:
        t = t[:192] + "\u2026"
    return f"{t} (fork)"


def fork_conversation(
    user: UserContext, conversation_id: str, message_id: str
) -> ConversationSummary:
    """Copy the path up to an answer into a new chat owned by the same member (LUM-1014).

    Refuses a user/system target (``ForkNeedsAnswerError``) and an answer this process is
    still writing. The copy holds role, text, model, status, cut-off flag, sources,
    thinking, steps and time; **not** ``action_proposal_id`` (one proposal must not show
    its approval card in two chats). Attachment rows are copied too. The source chat's row
    lock is held for the whole copy, so other writes to it wait (hundreds of rows).
    """
    ms = config.get_metadata_store()
    user_id = user.user_id
    new_id = str(uuid.uuid4())
    with ms.transaction():
        head = _lock_own_chat(ms, user_id, conversation_id)
        rows = _chat_rows(ms, conversation_id, user_id)
        by_id = {str(r["message_id"]): r for r in rows}
        target = by_id.get(message_id)
        if target is None:
            raise ReplaceTargetNotFoundError(message_id)
        if target["role"] != "assistant":
            raise ForkNeedsAnswerError(message_id)
        if _is_live_answer(target):
            raise AnswerInProgressError(conversation_id)
        # The named answer's own ancestors, root first: ``shown_path`` with the target as the
        # leaf (not the chat's shown path: a fork can come from an answer on another version).
        chain = shown_path(rows, message_id)
        contents = {
            str(r["message_id"]): r
            for r in ms.fetch_all(
                # SCOPE-EXEMPT: owner-keyed read of the caller's own path rows.
                "SELECT message_id, content, model, cut_off, source_refs, thinking, steps, "
                "route_path, route_auto, route_kept_local_sent, route_kept_local_seen, "
                "entity_refs, cleaned, fact_refs, seeded "
                "FROM web_messages WHERE conversation_id = %s::uuid AND user_id = %s "
                "AND message_id = ANY(%s::uuid[])",
                (conversation_id, user_id, [str(r["message_id"]) for r in chain]),
            )
        }
        fork_project = ms.fetch_one(
            # SCOPE-EXEMPT: owner-keyed read of the source chat's project pointer.
            "SELECT project_id::text AS project_id FROM web_conversations "
            "WHERE conversation_id = %s::uuid AND user_id = %s",
            (conversation_id, user_id),
        )
        project_sql, project_params = _project_ref_sql(
            user_id, (fork_project or {}).get("project_id")
        )
        ms.execute(
            "INSERT INTO web_conversations "
            "(conversation_id, user_id, title, model, scope, title_set_by_user, project_id) "
            f"VALUES (%s::uuid, %s, %s, %s, 'personal', TRUE, {project_sql})",
            (
                new_id,
                user_id,
                _fork_title(head.get("title")),
                head.get("model") or "",
                *project_params,
            ),
        )
        message_map: dict[str, str] = {}
        previous_copy: str | None = None
        for r in chain:
            old_id = str(r["message_id"])
            full = contents[old_id]
            copy_id = str(uuid.uuid4())
            status = _effective_status(r)
            ms.execute(
                # One row per statement: the parent trigger defaults only when none is named.
                "INSERT INTO web_messages (message_id, conversation_id, user_id, "
                "parent_message_id, role, content, model, status, cut_off, source_refs, "
                "thinking, steps, created_at, route_path, route_auto, route_kept_local_sent, "
                "route_kept_local_seen, entity_refs, cleaned, fact_refs, seeded) "
                "VALUES (%s::uuid, %s::uuid, %s, %s::uuid, %s, %s, %s, %s, %s, %s::jsonb, "
                "%s, %s::jsonb, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s)",
                (
                    copy_id,
                    new_id,
                    user_id,
                    previous_copy,
                    r["role"],
                    full["content"],
                    full["model"],
                    "stopped" if status == "streaming" else status,
                    bool(full["cut_off"]),
                    json.dumps(full["source_refs"]) if full["source_refs"] is not None else None,
                    full["thinking"],
                    json.dumps(full["steps"]) if full["steps"] is not None else None,
                    r["created_at"],
                    # LUM-878: the copy keeps where each answer was made, so the fork's
                    # history keeps its labels.
                    full.get("route_path"),
                    bool(full.get("route_auto")),
                    bool(full.get("route_kept_local_sent")),
                    bool(full.get("route_kept_local_seen")),
                    # LUM-1037: hints are copied; every read rechecks them for its reader.
                    json.dumps(full["entity_refs"])
                    if full.get("entity_refs") is not None
                    else None,
                    # LUM-1126: the fork goes on with the same labels.
                    json.dumps(full["cleaned"]) if full.get("cleaned") is not None else None,
                    # LUM-1222: rechecked per reader on read; a copied copy stays a copy.
                    json.dumps(full["fact_refs"]) if full.get("fact_refs") is not None else None,
                    bool(full.get("seeded")),
                ),
            )
            message_map[old_id] = copy_id
            previous_copy = copy_id
        from services import chat_attachments

        chat_attachments.copy_bound_rows(
            ms, user_id=user_id, conversation_id=new_id, message_map=message_map
        )
        ms.execute(
            # SCOPE-EXEMPT: owner-keyed bookkeeping on the new chat row this call created.
            "UPDATE web_conversations SET last_message_at = NOW(), "
            "summarised_message_count = message_count, "
            "summarised_through_seq = (SELECT COALESCE(MAX(seq), 0) FROM web_messages "
            "WHERE conversation_id = %s::uuid), current_leaf_id = %s::uuid "
            "WHERE conversation_id = %s::uuid AND user_id = %s",
            (new_id, message_map[message_id], new_id, user_id),
        )
    return _web_conversation_summary(user_id, new_id)


def set_pinned(user_id: str, conversation_id: str, pinned: bool) -> None:
    """Pin or unpin one of the caller's saved chats (LUM-1014).

    Only a saved chat (``message_count > 0``) can be pinned; anything else is
    ``ConversationNotFoundError``. Pinning an already pinned chat keeps its ``pinned_at``.
    Pinning an archived chat brings it back.
    A new pin takes a member-level advisory lock before it counts, so two devices pinning
    two different chats cannot both pass the cap (``TooManyPinnedError``).
    """
    ms = config.get_metadata_store()
    with ms.transaction():
        head = _lock_own_chat(ms, user_id, conversation_id)
        if int(head.get("message_count") or 0) == 0:
            raise ConversationNotFoundError(conversation_id)
        if not pinned:
            ms.execute(
                # SCOPE-EXEMPT: owner-keyed header update on the caller's own locked chat row.
                "UPDATE web_conversations SET pinned_at = NULL "
                "WHERE conversation_id = %s::uuid AND user_id = %s",
                (conversation_id, user_id),
            )
            return
        if head.get("pinned_at") is not None:
            return
        ms.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended('lumogis.chat_pin:' || %s, 0))",
            (user_id,),
        )
        count = ms.fetch_one(
            # SCOPE-EXEMPT: owner-keyed count of the caller's own pins.
            # Counts what the Pinned list shows (saved chats only): a pinned chat emptied by
            # an older Core's delete is not listed and cannot be unpinned, so it must not
            # hold a place under the cap either.
            "SELECT COUNT(*) AS n FROM web_conversations "
            "WHERE user_id = %s AND pinned_at IS NOT NULL AND message_count > 0",
            (user_id,),
        )
        if int((count or {}).get("n") or 0) >= PINNED_MAX:
            raise TooManyPinnedError(conversation_id)
        ms.execute(
            # SCOPE-EXEMPT: owner-keyed header update on the caller's own locked chat row.
            "UPDATE web_conversations SET pinned_at = NOW(), archived_at = NULL "
            "WHERE conversation_id = %s::uuid AND user_id = %s",
            (conversation_id, user_id),
        )


def set_archived(user_id: str, conversation_id: str, archived: bool) -> None:
    """Archive one of the caller's saved chats, or bring it back.

    Only the chat list changes: messages, summary and search entries stay. A chat is never
    pinned and archived, so archiving clears the pin. Archiving an archived chat keeps its
    date. Anything but the caller's own saved chat is ``ConversationNotFoundError``.
    """
    ms = config.get_metadata_store()
    with ms.transaction():
        head = _lock_own_chat(ms, user_id, conversation_id)
        if int(head.get("message_count") or 0) == 0:
            raise ConversationNotFoundError(conversation_id)
        ms.execute(
            # SCOPE-EXEMPT: owner-keyed header update on the caller's own locked chat row.
            "UPDATE web_conversations SET archived_at = COALESCE(archived_at, NOW()), "
            "pinned_at = NULL WHERE conversation_id = %s::uuid AND user_id = %s"
            if archived
            else "UPDATE web_conversations SET archived_at = NULL "
            "WHERE conversation_id = %s::uuid AND user_id = %s",
            (conversation_id, user_id),
        )


# ---------------------------------------------------------------------------
# LUM-1047 — answer ratings (thumbs up / down, per member)
# ---------------------------------------------------------------------------


def _ratable_answer(ms: Any, user_id: str, conversation_id: str, message_id: str) -> None:
    """Lock the caller's chat and check ``message_id`` is a finished answer in it.

    Same order as ``fork_conversation``: not found, then not an answer, then still being
    written. Must run inside ``ms.transaction()``.
    """
    _lock_own_chat(ms, user_id, conversation_id)
    row = ms.fetch_one(
        # SCOPE-EXEMPT: owner-keyed read of one message of the caller's own locked chat.
        "SELECT message_id, role, status, created_at FROM web_messages "
        "WHERE conversation_id = %s::uuid AND message_id = %s::uuid AND user_id = %s",
        (conversation_id, message_id, user_id),
    )
    if row is None:
        raise ReplaceTargetNotFoundError(message_id)
    if row["role"] != "assistant":
        raise NotAnAnswerError(message_id)
    if _is_live_answer(row):
        raise AnswerInProgressError(conversation_id)


def set_message_rating(user_id: str, conversation_id: str, message_id: str, rating: int) -> None:
    """Rate (``1`` up, ``-1`` down) or re-rate one answer in the caller's own chat.

    The rating is changed in place (one row per answer and member). Only the owner of a chat
    can rate its answers today: ``_lock_own_chat`` refuses anyone else with
    ``ConversationNotFoundError``. LUM-594 (whole-transcript sharing) must add a visibility
    check here before a non-owner can rate.
    """
    ms = config.get_metadata_store()
    with ms.transaction():
        _ratable_answer(ms, user_id, conversation_id, message_id)
        ms.execute(
            "INSERT INTO web_message_ratings (message_id, user_id, rating) "
            "VALUES (%s::uuid, %s, %s) "
            "ON CONFLICT (message_id, user_id) DO UPDATE "
            "SET rating = EXCLUDED.rating, updated_at = NOW()",
            (message_id, user_id, rating),
        )


def clear_message_rating(user_id: str, conversation_id: str, message_id: str) -> None:
    """Remove the caller's rating of an answer. Idempotent; same checks as the set."""
    ms = config.get_metadata_store()
    with ms.transaction():
        _ratable_answer(ms, user_id, conversation_id, message_id)
        ms.execute(
            # SCOPE-EXEMPT: the caller's own rating row.
            "DELETE FROM web_message_ratings WHERE user_id = %s AND message_id = %s::uuid",
            (user_id, message_id),
        )


def set_proposal_state(
    user_id: str, conversation_id: str, message_id: str, state: Literal["done", "declined"]
) -> None:
    """Remember what the member did with an answer's card, so it isn't offered again.

    ``declined`` removes the card; ``done`` never goes back. Only the chat's owner reaches it.
    """
    ms = config.get_metadata_store()
    with ms.transaction():
        _lock_own_chat(ms, user_id, conversation_id)
        where = "WHERE conversation_id = %s::uuid AND message_id = %s::uuid AND user_id = %s"
        keys = (conversation_id, message_id, user_id)
        row = ms.fetch_one(
            # SCOPE-EXEMPT: owner-keyed read of one answer of the caller's own locked chat.
            f"SELECT proposal->>'state' AS state FROM web_messages {where}",
            keys,
        )
        if row is None or row["state"] is None:
            raise NoProposalError(message_id)
        if state == "declined":
            if row["state"] == "done":
                raise ProposalDoneError(message_id)
            # SCOPE-EXEMPT: owner-keyed write of the caller's own answer.
            ms.execute(f"UPDATE web_messages SET proposal = NULL {where}", keys)
        else:
            ms.execute(
                # SCOPE-EXEMPT: owner-keyed write of the caller's own answer.
                "UPDATE web_messages SET proposal = jsonb_set(proposal, '{state}', '\"done\"') "
                + where,
                keys,
            )


def _ratings_for(ms: Any, user_id: str, message_ids: Sequence[str]) -> dict[str, str]:
    """The caller's ratings of ``message_ids`` as ``{message_id: "up" | "down"}``."""
    if not message_ids:
        return {}
    rows = ms.fetch_all(
        # SCOPE-EXEMPT: the caller's own ratings.
        "SELECT message_id, rating FROM web_message_ratings "
        "WHERE user_id = %s AND message_id = ANY(%s::uuid[])",
        (user_id, [str(i) for i in message_ids]),
    )
    return {str(r["message_id"]): ("up" if int(r["rating"]) > 0 else "down") for r in rows}


def answer_rating_counts() -> list[dict[str, Any]]:
    """Thumbs per model across every member and every version (admin view, counts only)."""
    ms = config.get_metadata_store()
    rows = ms.fetch_all(
        # ADMIN-BYPASS: household aggregate for admins; counts only, no member, text or chat.
        "SELECT m.model AS model, "
        "COUNT(*) FILTER (WHERE r.rating = 1) AS up, "
        "COUNT(*) FILTER (WHERE r.rating = -1) AS down "
        "FROM web_message_ratings r JOIN web_messages m ON m.message_id = r.message_id "
        "GROUP BY m.model ORDER BY COUNT(*) DESC, m.model ASC NULLS LAST"
    )
    return [
        {"model": r["model"], "up": int(r["up"] or 0), "down": int(r["down"] or 0)} for r in rows
    ]
