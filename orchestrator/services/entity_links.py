# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Names of known entries inside a chat answer (LUM-1037).

When an answer finishes, Core finds names (and other names) of entries the asker can
see and has not hidden, and sends them as ``{"entity_id", "text"}`` hints. Lumogis Web
places the links; it never links a name Core did not send. The hints are saved with the
answer and are **only hints, never grants**: every chat read keeps the ones the *reader*
can see (:func:`visible_entity_ids`).

Postgres only, identical in every ``GRAPH_MODE``. The candidate set is exactly the set
"What Lumogis knows" lists (``entity_browser.list_entities``): visible, not hidden, not
staged (staging is the extraction-quality gate), and the asker's own shared projections
collapsed into their personal source.

Revisit notes (LUM-1037):

* If a household passes ~50,000 visible entries or the match shows in chat latency, swap
  the n-gram dict for a compiled matcher (pyahocorasick, BSD-3). A per-member candidate
  cache was not built: entries change through extraction, merge, edit, share, unshare and
  hide, and a stale cache would link a hidden or unshared entry until it expired.
* A per-member "never link this name" list if wrong links are reported often.
* ``_recheck``: the asker's own *published* entry is matched as the asker's personal row
  id (the collapse hides the projection). Another reader cannot see that row, so a ref to
  it is dropped for them although the shared projection is visible to them. No reader
  gets another member's messages today (LUM-582 Rung 1). When whole-chat transcripts ship
  (LUM-594), :func:`visible_entity_ids` callers must map an unseen personal id to its
  visible projection (``published_from = id``) for that reader.
"""

from __future__ import annotations

import bisect
import json
import logging
import re
import unicodedata
import uuid
from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from auth import UserContext
from visibility import not_hidden_sql
from visibility import visible_filter

import config

_log = logging.getLogger(__name__)

MAX_REFS = 12
MAX_CANDIDATES = 50_000
MIN_NAME_CHARS = 3
MAX_NAME_TOKENS = 8
CANDIDATE_QUERY_TIMEOUT = "2s"
SINGLE_TOKEN_KINDS = frozenset({"PERSON", "ORG", "PROJECT"})
MAX_TEXT_CHARS = 200

# Characters the browser's Markdown reader ends a text leaf at: a name holding one can
# never be found inside one leaf, so it is never sent (rule 2a).
_UNLINKABLE = frozenset("\\<>[]`*_~!\n\r")
# What may sit between two tokens of one name (rule 4; ``&`` for "AT&T", "Smith & Sons").
_GAP_CHARS = frozenset(" \t.-'’&")
_MAX_GAP = 3

_WORD_RE = re.compile(r"\w+", re.UNICODE)
# Every pattern below is bounded: the match runs on the chat thread after the last token, and
# Python's ``re`` holds the GIL, so a pattern that backtracks on a hostile answer (a line of
# thousands of backticks, ``<a<a<a…``) would stall all of Core.
_BACKTICK_RUN_RE = re.compile(r"`+")
_LINK_RE = re.compile(r"!?\[[^\]\n]{0,500}\]\([^)\n]{0,2000}\)")
_URL_RE = re.compile(r"https?://\S+")
_AUTOLINK_RE = re.compile(r"<[^>\s]{0,200}[:@][^>\s]{0,200}>")
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][^<>]{0,300}>")
MAX_SCAN_CHARS = 100_000
_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t].*)?$", re.MULTILINE)
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


@dataclass(frozen=True)
class EntryCandidate:
    """One entry the asker may link to. Internal only; never serialised."""

    entity_id: str
    name: str
    aliases: tuple[str, ...]
    entity_type: str
    scope: str
    owner_user_id: str


def _key(token: str) -> str:
    """The repo's name convention (``biography_conflict._normalize_text``): NFKC + casefold."""
    return unicodedata.normalize("NFKC", token).casefold()


# ── candidates ───────────────────────────────────────────────────────────────


def load_candidates(user: UserContext) -> list[EntryCandidate]:
    """The entries ``user`` may link to (one query). Raises on a database error."""
    vis_clause, vis_params = visible_filter(user, qualifier="e")
    hidden_clause, hidden_params = not_hidden_sql(user.user_id, qualifier="e")
    sql = (
        "SELECT e.entity_id::text AS entity_id, e.name, e.aliases, "
        "upper(e.entity_type) AS entity_type, e.scope, e.user_id "
        "FROM entities e "
        "WHERE " + vis_clause + " AND " + hidden_clause + " AND (e.is_staged IS NOT TRUE) "
        "AND NOT (e.published_from IS NOT NULL AND e.user_id = %s) "
        "ORDER BY e.mention_count DESC, e.entity_id "
        "LIMIT %s"
    )
    params = (*vis_params, *hidden_params, user.user_id, MAX_CANDIDATES)
    ms = config.get_metadata_store()
    with ms.transaction():
        # A slow database ends as QueryCanceled → no links, never a held stream.
        # ``set_config(..., true)`` is ``SET LOCAL`` with a bound value (SET takes no params).
        ms.execute("SELECT set_config('statement_timeout', %s, true)", (CANDIDATE_QUERY_TIMEOUT,))
        rows = ms.fetch_all(sql, params)
    rows = rows or []
    if len(rows) >= MAX_CANDIDATES:
        _log.info("entity_links: candidate cap reached")
    return [
        EntryCandidate(
            entity_id=str(r["entity_id"]),
            name=str(r["name"] or ""),
            aliases=tuple(str(a) for a in (r.get("aliases") or ()) if a),
            entity_type=str(r.get("entity_type") or "").upper(),
            scope=str(r["scope"]),
            owner_user_id=str(r["user_id"]),
        )
        for r in rows
    ]


def _is_uuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def visible_entity_ids(user: UserContext, ids: Iterable[str]) -> set[str]:
    """The subset of ``ids`` ``user`` may open (visible, not hidden, not staged). One query.

    Empty input returns ``set()`` without a query; non-UUID strings are dropped first.
    Raises on a database error (the caller decides what a failed check means).
    """
    wanted = sorted({str(uuid.UUID(i)) for i in ids if _is_uuid(i)})
    if not wanted:
        return set()
    vis_clause, vis_params = visible_filter(user, qualifier="e")
    hidden_clause, hidden_params = not_hidden_sql(user.user_id, qualifier="e")
    rows = config.get_metadata_store().fetch_all(
        "SELECT e.entity_id::text AS entity_id FROM entities e "
        "WHERE " + vis_clause + " AND " + hidden_clause + " AND (e.is_staged IS NOT TRUE) "
        "AND NOT (e.published_from IS NOT NULL AND e.user_id = %s) "
        "AND e.entity_id::text = ANY(%s)",
        (*vis_params, *hidden_params, user.user_id, wanted),
    )
    return {str(r["entity_id"]) for r in rows or []}


def clean_saved_refs(raw: Any) -> list[dict] | None:
    """A stored ``entity_refs`` value as valid ``{"entity_id", "text"}`` items, or ``None``."""
    if isinstance(raw, (str, bytes)):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, list):
        return None
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        eid, text = item.get("entity_id"), item.get("text")
        if not _is_uuid(eid) or not isinstance(text, str):
            continue
        if not text or len(text) > MAX_TEXT_CHARS:
            continue
        out.append({"entity_id": str(uuid.UUID(eid)), "text": text})
        if len(out) >= MAX_REFS:
            break
    return out or None


# ── matcher (pure) ───────────────────────────────────────────────────────────


def _blank(m: re.Match[str]) -> str:
    return " " * len(m.group(0))


def _mask_code_spans(text: str) -> str:
    """Spaces over inline code spans: a backtick run closed by the next run of equal length.

    Linear (one pass plus a binary search per opener), unlike one regex with a back-reference.
    """
    runs = [(m.start(), m.end()) for m in _BACKTICK_RUN_RE.finditer(text)]
    by_len: dict[int, list[int]] = {}
    for i, (a, b) in enumerate(runs):
        by_len.setdefault(b - a, []).append(i)
    out = list(text)
    i = 0
    while i < len(runs):
        a, b = runs[i]
        same = by_len[b - a]
        k = bisect.bisect_right(same, i)
        if k >= len(same):
            i += 1
            continue
        j = same[k]
        for pos in range(a, runs[j][1]):
            out[pos] = " " if out[pos] != "\n" else "\n"
        i = j + 1
    return "".join(out)


def _mask(text: str) -> str:
    """Spaces over what the browser never links; offsets are kept (rule 1)."""
    lines = text.split("\n")
    fence: str | None = None
    for i, line in enumerate(lines):
        m = _FENCE_RE.match(line)
        if fence is None:
            if m:
                fence = m.group(1)[0] * 3
                lines[i] = " " * len(line)
        else:
            if m and m.group(1).startswith(fence) and not line.strip(" \t`~"):
                fence = None
            lines[i] = " " * len(line)
    masked = "\n".join(lines)
    masked = _mask_code_spans(masked)
    for rx in (_LINK_RE, _URL_RE, _AUTOLINK_RE, _HTML_TAG_RE, _HEADING_RE):
        masked = rx.sub(_blank, masked)
    return masked


def _name_tokens(name: str) -> list[str] | None:
    """Normalised tokens of a name, or ``None`` when it can never be linked."""
    nfkc = unicodedata.normalize("NFKC", name).strip()
    if not nfkc or any(c in _UNLINKABLE for c in nfkc):
        return None
    tokens = _WORD_RE.findall(nfkc)
    if not tokens or len(tokens) > MAX_NAME_TOKENS:
        return None
    if sum(1 for c in nfkc if c.isalnum()) < MIN_NAME_CHARS:
        return None
    return [t.casefold() for t in tokens]


def _build_index(
    candidates: Sequence[EntryCandidate],
) -> dict[tuple[str, ...], dict[str, tuple[str, str]]]:
    """``key tuple`` → ``{entity_id: (scope, owner)}`` from every name and alias."""
    index: dict[tuple[str, ...], dict[str, tuple[str, str]]] = {}
    for c in candidates:
        for form in (c.name, *c.aliases):
            tokens = _name_tokens(form)
            if tokens is None:
                continue
            if len(tokens) == 1:
                # Single words: people, organisations and projects only, and never a
                # name stored all lower-case (a stored concept "Kessel" would otherwise
                # link in every German sentence that uses the word).
                if c.entity_type not in SINGLE_TOKEN_KINDS or form == form.lower():
                    continue
            index.setdefault(tuple(tokens), {})[c.entity_id] = (c.scope, c.owner_user_id)
    return index


def _resolve(owners: dict[str, tuple[str, str]], reader_id: str) -> str | None:
    if len(owners) == 1:
        return next(iter(owners))
    own = [
        eid for eid, (scope, owner) in owners.items() if scope == "personal" and owner == reader_id
    ]
    return own[0] if len(own) == 1 else None


def _scan(text: str, index: Any, reader_id: str) -> list[dict]:
    masked = _mask(text)
    toks = [(m.start(), m.end(), m.group(0)) for m in _WORD_RE.finditer(masked)]
    keys = [_key(t[2]) for t in toks]
    refs: list[dict] = []
    starts: list[int] = []
    seen: set[str] = set()
    i, n = 0, len(toks)
    while i < n and len(refs) < MAX_REFS:
        # Longest run of tokens joined by a legal gap (1-3 of space . - ' ’ &).
        longest = 1
        while longest < min(MAX_NAME_TOKENS, n - i):
            # The gap is read from the original text: a masked code span or tag is not a gap.
            gap = text[toks[i + longest - 1][1] : toks[i + longest][0]]
            if not (1 <= len(gap) <= _MAX_GAP and all(c in _GAP_CHARS for c in gap)):
                break
            longest += 1
        consumed = 1
        for length in range(longest, 0, -1):
            if length == 1 and not toks[i][2][:1].isupper():
                continue
            owners = index.get(tuple(keys[i : i + length]))
            if not owners:
                continue
            consumed = length
            eid = _resolve(owners, reader_id)
            span = text[toks[i][0] : toks[i + length - 1][1]]
            if eid is not None and eid not in seen and len(span) <= MAX_TEXT_CHARS:
                seen.add(eid)
                refs.append({"entity_id": eid, "text": span})
                starts.append(toks[i][0])
            break
        i += consumed
    return _keep_where_the_browser_agrees(masked, refs, starts)


def _keep_where_the_browser_agrees(masked: str, refs: list[dict], starts: list[int]) -> list[dict]:
    """Drop a ref the browser would place somewhere else (no link beats a wrong link).

    Lumogis Web places each sent name by one rule: longest text first, the first
    word-boundary occurrence that no longer name already took. This scan consumes a longer
    name's later repeats (or an ambiguous name) without sending them, so a shorter name
    sent for a later span could be placed by the browser inside one of those. Run the same
    placement here, on the masked text, and keep only the refs it puts at the span this scan
    meant. The shared cases in ``entry-link-cases.json`` pin both sides.
    """
    claimed: list[tuple[int, int]] = []
    placed: dict[int, int] = {}
    order = sorted(range(len(refs)), key=lambda k: (-len(refs[k]["text"]), k))
    for k in order:
        text = refs[k]["text"]
        rx = re.compile(r"(?<![\w])" + re.escape(text) + r"(?![\w])")
        for m in rx.finditer(masked):
            if any(m.start() < e and s < m.end() for s, e in claimed):
                continue
            claimed.append((m.start(), m.end()))
            placed[k] = m.start()
            break
    return [r for k, r in enumerate(refs) if placed.get(k) == starts[k]]


def match_entry_refs(
    text: str, candidates: Sequence[EntryCandidate], *, reader_id: str
) -> list[dict]:
    """Names of ``candidates`` found in ``text``: ``[{"entity_id", "text"}]``. Pure, no I/O.

    In order of first appearance, one per entry, at most :data:`MAX_REFS`. ``text`` is the
    exact substring of the answer. The rules are in the plan (masking, NFKC keys, kinds,
    gaps, longest match, ambiguity); ``tests/fixtures/entry-link-cases.json`` holds the
    contract shared with the browser's placement.
    """
    if not text or not candidates:
        return []
    # Names late in a very long answer are not linked; the scan stays bounded.
    return _scan(text[:MAX_SCAN_CHARS], _build_index(candidates), reader_id)


def find_entry_refs(user: UserContext, text: str) -> list[dict]:
    """:func:`load_candidates` + :func:`match_entry_refs`; never raises (display feature)."""
    try:
        return match_entry_refs(text, load_candidates(user), reader_id=user.user_id)
    except Exception as exc:  # noqa: BLE001 — a display feature must never cost the answer
        _log.warning("entity_links: match failed (%s)", type(exc).__name__)
        return []
