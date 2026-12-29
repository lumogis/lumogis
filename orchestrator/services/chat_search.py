# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Search the words of a member's own chats (LUM-1049).

Finds the caller's chats whose title, or one question or answer, holds **every** search
word (part of a word, any case, LIKE wildcards literal), and household chats other members
shared, by their shared summary only. Newest activity first; not ranked.

Isolation: message text and titles are read only from rows where
``web_conversations.user_id`` **and** ``web_messages.user_id`` are the caller. Another
member's chat is reached only through the ``sessions`` projection ``visible_filter`` lets the
caller see, and only its ``summary`` is matched or shown. Arm C never joins ``web_messages``.

Bound: one search holds a pool connection for at most ``TOTAL_BUDGET_MS`` (one deadline for
every statement together), runs one per member at a time and ``MAX_CONCURRENT`` at once.
The search words are never logged here (they do travel in the request URL, as for every
search).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any

import psycopg2.errors
from auth import UserContext
from models.api_v1 import ConversationSearchHit
from models.api_v1 import ConversationSearchMatch
from models.api_v1 import TextSpan
from ports.metadata_store import PoolExhaustedError
from services.sql_like import escape_like
from visibility import visible_filter

import config
from services import conversations as _conv

_log = logging.getLogger(__name__)

MAX_WORDS = 8
SNIPPET_CHARS = 160
RAW_WINDOW_CHARS = 4 * SNIPPET_CHARS
DEFAULT_LIMIT = 20
MAX_LIMIT = 50
# One deadline for every statement of one search, started before the gates.
TOTAL_BUDGET_MS = 2000
_MIN_LEFT_MS = 50
MAX_CONCURRENT = 3
_GATE_WAIT_SECONDS = 0.5
# How many of the member's newest chats the first step checks one by one, and how long that
# step may run before the index form answers instead (measured, LUM-1049 Pass 0).
PROBE_CHATS = 100
PROBE_BUDGET_MS = 200
# pg_trgm indexes runs of this many alphanumeric characters; a pattern without one cannot use
# the index and would scan every message.
TRIGRAM_RUN = 3

_INDEX_NAME = "idx_web_messages_user_content_trgm"
# A2 runs with sequential scans off (see ``_arm_a``), then the setting goes back.
A2_INDEX_ONLY = "SET LOCAL enable_seqscan = off"
A2_PLAN_RESET = "SET LOCAL enable_seqscan TO DEFAULT"
_ROLES_STATUSES = "m.role IN ('user', 'assistant') AND m.status IN ('complete', 'stopped')"


class QueryTooShortError(ValueError):
    """Fewer than two characters after trimming."""


class TooManyWordsError(ValueError):
    """More than ``MAX_WORDS`` distinct words."""


class InvalidCursorError(ValueError):
    """The paging cursor does not parse."""


class ChatSearchUnavailableError(RuntimeError):
    """A store call failed or the search ran over its budget."""


class ChatSearchBusyError(RuntimeError):
    """The member (or the process) already runs its share of searches."""


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def has_trigram(word: str) -> bool:
    """True when the word holds ``TRIGRAM_RUN`` consecutive alphanumeric characters.

    ``pg_trgm`` splits words at every non-alphanumeric character, so ``50%``, ``a_b``,
    ``c++`` or ``e.g.`` give no usable trigram. It uses the database locale's ``iswalnum``,
    which agrees with ``str.isalnum()`` for letters and digits; where they differ for an
    exotic character the search is still correct, just bounded by the deadline.
    """
    run = 0
    for ch in word:
        if ch.isalnum():
            run += 1
            if run >= TRIGRAM_RUN:
                return True
        else:
            run = 0
    return False


def search_words(q: str) -> list[str]:
    """The distinct words of a query. Raises ``QueryTooShortError`` / ``TooManyWordsError``."""
    cleaned = q.replace("\x00", "").strip()
    if len(cleaned) < 2:
        raise QueryTooShortError("query_too_short")
    words: list[str] = []
    seen: set[str] = set()
    for w in cleaned.split():
        key = w.casefold()
        if key not in seen:
            seen.add(key)
            words.append(w)
    if len(words) > MAX_WORDS:
        raise TooManyWordsError("too_many_words")
    return words


# Linear-time patterns only: bounded, non-nested quantifiers on negated classes; anything a
# pattern does not match stays as text. The input is cut first (see ``plain_text``).
_RE_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+")
_RE_QUOTE = re.compile(r"^(?:\s{0,3}>){1,6}\s?")
_RE_LIST = re.compile(r"^\s{0,20}(?:[-*+]|\d{1,9}[.)])\s+")
_RE_TASK = re.compile(r"^\[[ xX]\]\s+")
_RE_TABLE_SEP = re.compile(r"[\s:\-|]{3,}")
_RE_IMAGE = re.compile(r"!\[([^\]\n]{0,300})\]\(([^)\s]{0,2000})\)")
_RE_LINK = re.compile(r"\[([^\]\n]{0,300})\]\(([^)\s]{0,2000})\)")
_RE_AUTOLINK = re.compile(r"<(https?://[^>\s]{1,2000})>")
_RE_STRONG = re.compile(r"(\*\*|__|~~)([^*_~\n]{1,300})\1")
_RE_EM_STAR = re.compile(r"\*([^*\n]{1,300})\*")
_RE_EM_UNDER = re.compile(r"(?<![A-Za-z0-9])_([^_\n]{1,300})_(?![A-Za-z0-9])")


def plain_text(markdown: str) -> str:
    """Light Markdown removal for display; never raises.

    The input is cut to ``2 * RAW_WINDOW_CHARS`` first, so no caller can hand it a whole
    100 KB answer. LUM-1082 search excerpts should import this rather than write a second
    one.
    """
    text = markdown[: 2 * RAW_WINDOW_CHARS]
    out: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            continue
        if "-" in stripped and _RE_TABLE_SEP.fullmatch(stripped):
            continue
        line = _RE_HEADING.sub("", line)
        line = _RE_QUOTE.sub("", line)
        line = _RE_LIST.sub("", line)
        line = _RE_TASK.sub("", line)
        out.append(line)
    s = "\n".join(out)
    s = _RE_IMAGE.sub(r"\1", s)
    s = _RE_LINK.sub(r"\1", s)
    s = _RE_AUTOLINK.sub(r"\1", s)
    s = _RE_STRONG.sub(r"\2", s)
    s = _RE_EM_STAR.sub(r"\1", s)
    s = _RE_EM_UNDER.sub(r"\1", s)
    s = s.replace("`", "").replace("|", " ")
    return " ".join(s.split())


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def excerpt(
    text: str, words: list[str], *, width: int = SNIPPET_CHARS, word_start: bool = False
) -> tuple[str, list[tuple[int, int]]]:
    """A plain-text window around the match and the highlight spans inside it.

    Spans are ``(start, end)`` Unicode **code-point** offsets into the returned snippet.
    The anchor is the longest word (ties: the first given), so "roofer a" anchors on
    "roofer" and does not mark every "a". Highlights cover each word that ``has_trigram``
    (every word when none does). A word found nowhere in the plain text (it only sat in a
    removed link target or Markdown mark) gives the opening of the text and no highlights.

    Siblings, neither of which fits (``email_search._snippet`` is bound to the digits index,
    ``routes.chat._snippet`` only cuts the opening): this one also strips Markdown and
    returns offsets.

    ``word_start`` (LUM-1082, memory search): the anchor and every mark match only at the
    start of a word, so ``roof`` marks "roofer" but not "proof". Default off: the Chats
    group's SQL matches parts of words, so its marks must too.
    """
    anchor = max(words, key=len) if words else ""

    def pattern(w: str) -> re.Pattern[str]:
        return re.compile((r"(?<!\w)" if word_start else "") + re.escape(w), re.IGNORECASE)

    raw = text
    if len(raw) > RAW_WINDOW_CHARS:
        found = pattern(anchor).search(raw) if anchor else None
        start = max(0, found.start() - RAW_WINDOW_CHARS // 3) if found else 0
        if word_start and found and start > 0 and re.match(r"\w\w", raw[start - 1 : start + 1]):
            # The cut would land inside a word, and its tail would look like a word start.
            # (Skipping ahead can drop the leading "…" when the rest is short: an edge that
            # needs an unbroken run of hundreds of characters before the match.)
            gap = re.search(r"\W", raw[start : found.start()])
            if gap:
                start += gap.end()
        raw = raw[start : start + RAW_WINDOW_CHARS]
    plain = plain_text(raw)
    n = len(plain)
    hit = pattern(anchor).search(plain) if anchor else None
    if n <= width:
        start, end = 0, n
    else:
        idx = hit.start() if hit else 0
        start = max(0, idx - width // 3)
        end = start + width
        if end > n:
            end = n
            start = max(0, n - width)
        if hit and start > hit.start():  # never cut the anchor off
            start = hit.start()
        if start > 0 and plain[start - 1] != " ":
            sp = plain.find(" ", start, hit.start() if hit else end)
            if sp != -1:
                start = sp + 1
        if end < n and plain[end] != " ":
            lo = hit.end() if hit and hit.end() > start else start
            sp = plain.rfind(" ", lo, end)
            if sp != -1:
                end = sp
    body = plain[start:end]
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < n else ""
    to_mark = [w for w in words if has_trigram(w)] or list(words)
    spans: list[tuple[int, int]] = []
    for w in to_mark:
        if not w:
            continue
        for m in pattern(w).finditer(body):
            spans.append((len(prefix) + m.start(), len(prefix) + m.end()))
    return prefix + body + suffix, _merge_spans(spans)


def passage_excerpt(text: str, words: list[str]) -> tuple[str, list[TextSpan]]:
    """The memory-search excerpt of a passage (LUM-1082): plain text, marks at word starts.

    ``words`` come from ``query_words.question_words``. Not wrapped in ``try``: the caller
    catches, so the traceback is still in flight when it logs.
    """
    snippet, spans = excerpt(text, words, word_start=True)
    return snippet, [TextSpan(start=s, end=e) for s, e in spans]


def choose_match(
    tree_rows: list[dict[str, Any]], current_leaf_id: str | None, matching_ids: set[str]
) -> tuple[str, bool] | None:
    """``(message_id, in_other_version)`` for one chat, or ``None``.

    The highest-``seq`` matching row on the shown path, else the highest-``seq`` matching
    row anywhere in the tree with ``True``.
    """
    if not matching_ids:
        return None
    on_path = {str(r["message_id"]) for r in _conv.shown_path(tree_rows, current_leaf_id)}
    seq = {str(r["message_id"]): int(r["seq"]) for r in tree_rows}
    shown = [m for m in matching_ids if m in on_path and m in seq]
    if shown:
        return max(shown, key=lambda m: seq[m]), False
    elsewhere = [m for m in matching_ids if m in seq]
    if elsewhere:
        return max(elsewhere, key=lambda m: seq[m]), True
    return None


# ---------------------------------------------------------------------------
# SQL (the only built SQL is a constant ILIKE fragment repeated per word)
# ---------------------------------------------------------------------------


def _all_words(col: str, n: int) -> str:
    return " AND ".join(f"{col} ILIKE %s ESCAPE '\\'" for _ in range(n))


_A_COLS = """wc.conversation_id AS session_id, wc.title AS wc_title, wc.message_count,
           wc.updated_at, wc.pinned_at, wc.archived_at, wc.current_leaf_id,
           COALESCE(wc.last_message_at, wc.updated_at) AS activity,
           'personal' AS scope, wc.user_id,
           COALESCE(s.summary, '') AS summary, (s.session_id IS NOT NULL) AS has_session"""
_A_FROM = """FROM web_conversations wc
           LEFT JOIN sessions s
             ON s.session_id = wc.conversation_id AND s.user_id = wc.user_id
            AND s.scope = 'personal'"""
_A_KEYSET = "(COALESCE(wc.last_message_at, wc.updated_at), wc.conversation_id) < (%s, %s::uuid)"
# LUM-1040: only the chats filed in one project (the route checked it is visible).
_A_PROJECT = "AND wc.project_id = %s::uuid"
_A_ORDER = "ORDER BY COALESCE(wc.last_message_at, wc.updated_at) DESC, wc.conversation_id DESC"


# SCOPE-EXEMPT: arms A and the match steps read only the caller's own chats and messages,
# keyed by owner on both tables (web_conversations.user_id and web_messages.user_id).
def arm_a_probe_sql(n_words: int, *, with_project: bool = False) -> str:
    """A1: the newest chats under the cursor, each checked for a matching message."""
    proj = _A_PROJECT if with_project else ""
    return f"""
        SELECT p.*, (h.hit IS NOT NULL) AS msg_hit FROM (
          SELECT {_A_COLS}, ({_all_words("wc.title", n_words)}) AS title_hit
          {_A_FROM}
          WHERE wc.user_id = %s AND wc.message_count > 0 AND {_A_KEYSET} {proj}
          {_A_ORDER}
          LIMIT %s
        ) p
        LEFT JOIN LATERAL (
          SELECT TRUE AS hit FROM web_messages m
          WHERE m.conversation_id = p.session_id AND m.user_id = %s
            AND {_ROLES_STATUSES}
            AND {_all_words("m.content", n_words)}
          LIMIT 1) h ON TRUE
        ORDER BY p.activity DESC, p.session_id DESC
        """


def arm_a_index_sql(n_words: int, *, with_messages: bool = True, with_project: bool = False) -> str:
    """A2: the rest through the trigram index (titles only when ``with_messages`` is false)."""
    title = _all_words("wc.title", n_words)
    if with_messages:
        pred = f"""(({title})
               OR wc.conversation_id IN (
                    SELECT m.conversation_id FROM web_messages m
                    WHERE m.user_id = %s AND {_ROLES_STATUSES}
                      AND {_all_words("m.content", n_words)}))"""
    else:
        pred = f"({title})"
    proj = _A_PROJECT if with_project else ""
    return f"""
        SELECT {_A_COLS}, ({title}) AS title_hit
        {_A_FROM}
        WHERE wc.user_id = %s AND wc.message_count > 0 AND {_A_KEYSET} {proj}
          AND {pred}
        {_A_ORDER}
        LIMIT %s
        """


def _arm_b_sql(n_words: int) -> str:
    head = """
        SELECT s.session_id, s.summary, s.scope, s.updated_at,
               s.updated_at AS activity, s.user_id, s.published_from,
               wc.title AS wc_title, wc.message_count, TRUE AS has_session
        FROM sessions s
        LEFT JOIN web_conversations wc
          ON wc.conversation_id = s.session_id AND wc.user_id = s.user_id
        """
    return (
        head
        # SCOPE-EXEMPT: arm B reads the caller's own personal summaries, by owner.
        + f"""
        WHERE s.user_id = %s AND s.scope = 'personal' AND s.published_from IS NULL
          AND NOT EXISTS (
            SELECT 1 FROM web_conversations w2
            WHERE w2.conversation_id = s.session_id AND w2.user_id = s.user_id
              AND w2.message_count > 0)
          AND (s.updated_at, s.session_id) < (%s, %s::uuid)
          AND {_all_words("s.summary", n_words)}
        ORDER BY s.updated_at DESC, s.session_id DESC
        LIMIT %s
        """
    )


def _arm_c_sql(vis_clause: str, n_words: int, *, with_project: bool = False) -> str:
    # ``visible_filter`` emits bare ``scope``/``user_id``: the sessions scan is a derived table
    # so they stay unambiguous. The collapse predicate hides the caller's OWN shared
    # projection. No join from this arm to web_messages, ever.
    # SCOPE-EXEMPT: (LUM-1040) the subquery reads the ids of chats in one project the route
    # found visible; they are only a filter, never returned.
    proj = (
        "AND published_from IN (SELECT pc.conversation_id FROM web_conversations pc "
        "WHERE pc.project_id = %s::uuid)"
        if with_project
        else ""
    )
    return f"""
        SELECT s.session_id, s.summary, s.scope, s.updated_at,
               s.updated_at AS activity, s.user_id, s.published_from,
               wc.title AS wc_title, wc.message_count, TRUE AS has_session
        FROM (
            SELECT session_id, summary, scope, updated_at, user_id, published_from
            FROM sessions
            WHERE {vis_clause}
              AND scope IN ('shared', 'system')
              AND NOT (published_from IS NOT NULL AND user_id = %s)
              {proj}
              AND {_all_words("summary", n_words)}
        ) s
        LEFT JOIN web_conversations wc
          ON wc.conversation_id = s.session_id AND wc.user_id = s.user_id
        WHERE (s.updated_at, s.session_id) < (%s, %s::uuid)
        ORDER BY s.updated_at DESC, s.session_id DESC
        LIMIT %s
        """


def _match_ids_sql(n_words: int) -> str:
    return f"""
        SELECT m.conversation_id, m.message_id FROM web_messages m
        WHERE m.user_id = %s AND m.conversation_id = ANY(%s::uuid[])
          AND {_ROLES_STATUSES}
          AND {_all_words("m.content", n_words)}
        """


_CONTENT_SQL = (
    "SELECT message_id, role, content FROM web_messages "
    # SCOPE-EXEMPT: the caller's own messages, by owner.
    "WHERE user_id = %s AND message_id = ANY(%s::uuid[])"
)

# ---------------------------------------------------------------------------
# Gates and deadline
# ---------------------------------------------------------------------------

_global_gate = threading.BoundedSemaphore(MAX_CONCURRENT)
_member_gates: dict[str, threading.BoundedSemaphore] = {}
_member_gates_lock = threading.Lock()
_index_present: bool | None = None  # a definite answer is cached for the process


def _member_gate(user_id: str) -> threading.BoundedSemaphore:
    with _member_gates_lock:
        gate = _member_gates.get(user_id)
        if gate is None:
            gate = _member_gates[user_id] = threading.BoundedSemaphore(1)
        return gate


def _remaining_ms(t0: float) -> int:
    return TOTAL_BUDGET_MS - int((time.monotonic() - t0) * 1000)


def _is_query_canceled(exc: BaseException) -> bool:
    return isinstance(exc, psycopg2.errors.QueryCanceled) or (type(exc).__name__ == "QueryCanceled")


def _unavailable(exc: BaseException) -> ChatSearchUnavailableError:
    _log.warning("chat_search: DB query failed — %s", exc.__class__.__name__)
    _log.debug("chat_search: DB query failed", exc_info=True)
    return ChatSearchUnavailableError(exc.__class__.__name__)


def _store(fn: Any, *args: Any) -> Any:
    """Run one store call; any failure of it reads as 'unavailable' (never the words)."""
    try:
        return fn(*args)
    except (ChatSearchUnavailableError, PoolExhaustedError):
        raise
    except Exception as exc:  # noqa: BLE001 — every store failure is one outcome
        raise _unavailable(exc) from exc


def _set_timeout(ms: Any, t0: float, cap_ms: int | None = None) -> None:
    """``SET LOCAL statement_timeout`` to what is left of the one deadline (an int)."""
    left = _remaining_ms(t0)
    if left < _MIN_LEFT_MS:
        _log.warning("chat_search: DB query failed — budget spent")
        raise ChatSearchUnavailableError("budget spent")
    ms_value = min(left, cap_ms) if cap_ms is not None else left
    # Postgres takes no bind parameter in SET; the value is an int from our own clock.
    _store(ms.execute, "SET LOCAL statement_timeout = %d" % ms_value)


def _check_index(ms: Any) -> None:
    """Warn once per process when the trigram index is missing (the search still runs)."""
    global _index_present
    if _index_present is not None:
        return
    try:
        rows = ms.fetch_all("SELECT 1 FROM pg_indexes WHERE indexname = %s", (_INDEX_NAME,))
    except Exception:  # noqa: BLE001 — not cached; the next search checks again
        return
    _index_present = bool(rows)
    if not _index_present:
        _log.warning(
            "chat_search: index %s is missing (did migration 103 fail?); chat search is slower",
            _INDEX_NAME,
        )


# ---------------------------------------------------------------------------
# The search
# ---------------------------------------------------------------------------


def search_chats(
    user: UserContext,
    q: str,
    *,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
    project_id: str | None = None,
) -> tuple[list[ConversationSearchHit], str | None]:
    """The caller's chats (and household shared summaries) holding every word of ``q``.

    ``project_id`` (LUM-1040) keeps only chats filed in that project (the route checks it is
    visible): arm A by the chat's project, arm B skipped (no project), arm C by the source
    chat of a shared summary. Without it every project is searched ("All projects").
    """
    t0 = time.monotonic()
    words = search_words(q)
    limit = max(1, min(int(limit), MAX_LIMIT))
    try:
        bound_ts, bound_id = _conv._decode_cursor(cursor) if cursor else _conv._CURSOR_TOP
    except ValueError as exc:
        raise InvalidCursorError("invalid_cursor") from exc

    member_gate = _member_gate(user.user_id)
    if not member_gate.acquire(timeout=max(0.0, min(_GATE_WAIT_SECONDS, _remaining_ms(t0) / 1000))):
        _log.info("chat_search: busy")
        raise ChatSearchBusyError("busy")
    try:
        if not _global_gate.acquire(
            timeout=max(0.0, min(_GATE_WAIT_SECONDS, _remaining_ms(t0) / 1000))
        ):
            _log.info("chat_search: busy")
            raise ChatSearchBusyError("busy")
        try:
            return _run(user, words, limit, bound_ts, bound_id, t0, project_id)
        finally:
            _global_gate.release()
    finally:
        member_gate.release()


def _run(
    user: UserContext,
    words: list[str],
    limit: int,
    bound_ts: Any,
    bound_id: str,
    t0: float,
    project_id: str | None = None,
) -> tuple[list[ConversationSearchHit], str | None]:
    ms = config.get_metadata_store()
    caller = user.user_id
    n = len(words)
    pats = [f"%{escape_like(w)}%" for w in words]
    fetch = limit + 1
    msg_words = words if any(has_trigram(w) for w in words) else None
    _check_index(ms)

    rows: list[dict[str, Any]] = []
    matches: dict[str, tuple[str, bool]] = {}
    contents: dict[str, dict[str, Any]] = {}
    try:
        with ms.transaction():
            # --- arm A: the caller's own saved chats -------------------------------
            arm_a = _arm_a(
                ms, t0, caller, pats, n, msg_words, bound_ts, bound_id, fetch, project_id
            )
            for r in arm_a:
                r["_arm"] = "A"
            rows.extend(arm_a)
            # --- arm B: own legacy summaries ---------------------------------------
            _set_timeout(ms, t0)
            if project_id is None:  # a chat with no saved row has no project
                rows.extend(
                    _store(ms.fetch_all, _arm_b_sql(n), (caller, bound_ts, bound_id, *pats, fetch))
                )
            # --- arm C: household shared summaries ---------------------------------
            vis_clause, vis_params = visible_filter(user, None)
            _set_timeout(ms, t0)
            rows.extend(
                _store(
                    ms.fetch_all,
                    _arm_c_sql(vis_clause, n, with_project=project_id is not None),
                    (
                        *vis_params,
                        caller,
                        *((project_id,) if project_id is not None else ()),
                        *pats,
                        bound_ts,
                        bound_id,
                        fetch,
                    ),
                )
            )
            rows.sort(key=lambda r: (r["activity"], str(r["session_id"])), reverse=True)
            page = rows[:limit]
            # --- match steps for the page's arm-A rows ------------------------------
            a_ids = [str(r["session_id"]) for r in page if r.get("_arm") == "A"]
            if a_ids and msg_words is not None:
                _set_timeout(ms, t0)
                found = _store(ms.fetch_all, _match_ids_sql(n), (caller, a_ids, *pats))
                matching: dict[str, set[str]] = {}
                for f in found:
                    matching.setdefault(str(f["conversation_id"]), set()).add(str(f["message_id"]))
                if matching:
                    _set_timeout(ms, t0)
                    trees_raw = _store(_conv.chat_rows_for, ms, caller, list(matching))
                    trees: dict[str, list[dict[str, Any]]] = {}
                    for t in trees_raw:
                        trees.setdefault(str(t["conversation_id"]), []).append(t)
                    for r in page:
                        cid = str(r["session_id"])
                        if r.get("_arm") != "A" or cid not in matching:
                            continue
                        chosen = choose_match(
                            trees.get(cid, []), r["current_leaf_id"], matching[cid]
                        )
                        if chosen is not None:
                            matches[cid] = chosen
                if matches:
                    _set_timeout(ms, t0)
                    got = _store(
                        ms.fetch_all, _CONTENT_SQL, (caller, [mid for mid, _ in matches.values()])
                    )
                    contents = {str(g["message_id"]): g for g in got}
    except (ChatSearchUnavailableError, PoolExhaustedError):
        raise
    except psycopg2.Error as exc:  # the transaction's own enter/exit
        raise _unavailable(exc) from exc

    shared_source_ids = _conv._fetch_shared_session_ids(caller)
    summaries = [
        _conv._row_to_summary(r, caller_user_id=caller, shared_source_ids=shared_source_ids)
        for r in page
    ]
    _conv._fill_shared_by(summaries, page)
    _conv._attach_project_ids(summaries, caller)

    hits: list[ConversationSearchHit] = []
    for s, r in zip(summaries, page):
        cid = str(r["session_id"])
        match = _build_match(s.title, r, words, matches.get(cid), contents)
        hits.append(
            ConversationSearchHit(
                **{**s.model_dump(), "summary": "", "shared_summary": None, "match": match}
            )
        )
    next_cursor = None
    if len(rows) > limit and page:
        last = page[-1]
        next_cursor = _conv._encode_cursor(last["activity"], str(last["session_id"]))
    return hits, next_cursor


def _build_match(
    title: str,
    row: dict[str, Any],
    words: list[str],
    chosen: tuple[str, bool] | None,
    contents: dict[str, dict[str, Any]],
) -> ConversationSearchMatch:
    if row.get("_arm") != "A":
        snippet, spans = excerpt(row.get("summary") or "", words)
        return ConversationSearchMatch(
            field="summary",
            snippet=snippet,
            highlights=[TextSpan(start=a, end=b) for a, b in spans],
        )
    if chosen is not None and chosen[0] in contents:
        message_id, other = chosen
        content = contents[message_id]
        snippet, spans = excerpt(content["content"] or "", words)
        return ConversationSearchMatch(
            field="message",
            message_id=message_id,
            role=content["role"],
            snippet=snippet,
            highlights=[TextSpan(start=a, end=b) for a, b in spans],
            in_other_version=other,
        )
    # A title hit, or a message that was edited away or deleted since the arm ran: the row is
    # kept (page size and cursor stay consistent), shown by its title. The title is shown as it
    # is (no Markdown removal), so the spans are offsets into the raw title.
    return ConversationSearchMatch(
        field="title",
        snippet=title,
        highlights=[TextSpan(start=a, end=b) for a, b in _title_spans(title, words)],
    )


def _title_spans(title: str, words: list[str]) -> list[tuple[int, int]]:
    """Code-point spans of the searched words in a title, same word rule as ``excerpt``."""
    to_mark = [w for w in words if has_trigram(w)] or list(words)
    spans = [
        (m.start(), m.end())
        for w in to_mark
        if w
        for m in re.finditer(re.escape(w), title, re.IGNORECASE)
    ]
    return _merge_spans(spans)


def _arm_a(
    ms: Any,
    t0: float,
    caller: str,
    pats: list[str],
    n: int,
    msg_words: list[str] | None,
    bound_ts: Any,
    bound_id: str,
    fetch: int,
    project_id: str | None = None,
) -> list[dict[str, Any]]:
    """Arm A in two steps: probe the newest chats one by one, then the index form."""
    wp = project_id is not None
    pp: tuple = (project_id,) if wp else ()
    if msg_words is None:  # titles only: one cheap statement
        _set_timeout(ms, t0)
        return _store(
            ms.fetch_all,
            arm_a_index_sql(n, with_messages=False, with_project=wp),
            (*pats, caller, bound_ts, bound_id, *pp, *pats, fetch),
        )

    hits: list[dict[str, Any]] = []
    a2_ts, a2_id, a2_limit = bound_ts, bound_id, fetch
    probed: list[dict[str, Any]] | None = None
    try:
        with ms.transaction():  # a SAVEPOINT: a slow probe rolls back to here
            _set_timeout(ms, t0, cap_ms=PROBE_BUDGET_MS)
            probed = ms.fetch_all(
                arm_a_probe_sql(n, with_project=wp),
                (*pats, caller, bound_ts, bound_id, *pp, PROBE_CHATS, caller, *pats),
            )
    except ChatSearchUnavailableError:
        raise
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, PoolExhaustedError):
            raise
        if not _is_query_canceled(exc):
            raise _unavailable(exc) from exc
        _log.debug("chat_search: probe over budget")
        probed = None
    if probed is not None:
        hits = [r for r in probed if r["title_hit"] or r["msg_hit"]]
        if len(hits) >= fetch:
            return hits[:fetch]
        if len(probed) < PROBE_CHATS:  # the member has no older chats
            return hits
        a2_ts, a2_id, a2_limit = (
            probed[-1]["activity"],
            str(probed[-1]["session_id"]),
            fetch - len(hits),
        )
    _set_timeout(ms, t0)
    # The planner cannot correlate user_id with content: a word frequent in OTHER members'
    # messages reads as frequent in the caller's too, and on some statistics it seq-scans
    # every member's messages instead (measured 1.45 s at 170,900 messages, LUM-1049
    # verification). The index answers in milliseconds, so A2 always takes it; the setting is
    # put back before the next statement. On an error the transaction is lost anyway.
    _store(ms.execute, A2_INDEX_ONLY)
    rest = _store(
        ms.fetch_all,
        arm_a_index_sql(n, with_project=wp),
        (*pats, caller, a2_ts, a2_id, *pp, *pats, caller, *pats, a2_limit),
    )
    _store(ms.execute, A2_PLAN_RESET)
    return hits + rest
