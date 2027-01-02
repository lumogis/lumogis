# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The facts a member confirms: all their SQL and their system-text block (LUM-1222).

One row per fact in ``facts``. A fact is ``kept`` (the person said, wrote or confirmed it)
or ``offered`` (noticed, waiting for a tap; only its owner ever sees it). A shared fact is
the same row with ``scope = 'shared'``: every read of another member's facts goes through
``owned_or_visible_filter``. A deleted, corrected or refused fact leaves a mark of hashed
words in ``fact_marks`` (``services.fact_words``). No text, name or word is logged.
"""

from __future__ import annotations

import contextvars
import logging
import math
import secrets
import threading
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from typing import Sequence

from auth import UserContext
from models.facts import MAX_FACTS
from services.context_budget import estimate_tokens
from services.injection_sanitiser import apply_pattern_pass
from services.injection_sanitiser import neutralize_wrapper_breakout_literals
from visibility import owned_or_visible_filter

import config
from services import fact_words
from services import member_instructions
from services import users

_log = logging.getLogger(__name__)

MAX_BLOCK_TOKENS = 600
MAX_MARKS = 500
_EMBED_LIMIT_S = 2.0
_VECTOR_CACHE_SIZE = 2000

_WRAPPER_TAGS = ("member_facts", "project_instructions", *member_instructions._WRAPPER_TAGS)

_FRAMING = (
    'Facts that {name}, the person you are talking to, asked Lumogis to remember. "I" and '
    '"my" in them mean {name}. The date is when it was said. Use a fact when it makes this '
    "answer better or safer, as if you had always known it. Leave out every fact that has "
    "nothing to do with the message, and do not list facts unless they ask what you know "
    "about them; then answer from this list. If a fact and an earlier chat disagree, the "
    "fact is right. If two facts disagree, the later one is right."
)

_COLUMNS = (
    "f.id, f.user_id, f.scope, f.state, f.text, f.source, f.source_conversation_id, "
    "f.said_at, f.updated_at"
)


class TooManyFacts(Exception):
    """The member already has ``MAX_FACTS`` kept facts."""


class IdTaken(Exception):
    """The id belongs to another member's row."""


@dataclass(frozen=True)
class Saved:
    fact: dict[str, Any]
    created: bool
    #: A kept fact with mostly the same words, which may be out of date.
    also: str | None = None


@dataclass(frozen=True)
class FactsBlock:
    text: str
    tokens: int
    #: The member's own fact lines: their own words for the tool-call check.
    own_text: str
    #: ``{"id", "text", "mine", "shared_by"}`` of each fact in the block.
    facts: tuple[dict[str, Any], ...]


def _store():
    return config.get_metadata_store()


def _lock_member(ms: Any, user_id: str) -> None:
    ms.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"facts:{user_id}",))


# ── reading ─────────────────────────────────────────────────────────────


def _visible_rows(user: UserContext) -> list[dict[str, Any]]:
    """The member's kept facts and the ones others shared that they may see, newest first.

    ``title`` is that of the member's own source chat; ``None`` when there is none.
    """
    seen, seen_params = owned_or_visible_filter(user, qualifier="f")
    title = (
        "(SELECT COALESCE(NULLIF(wc.title, ''), 'Chat') FROM web_conversations wc "
        "WHERE wc.conversation_id = f.source_conversation_id AND wc.user_id = %s) AS title"
    )
    rows = _store().fetch_all(
        # SCOPE-EXEMPT: own rows by user_id; others' through owned_or_visible_filter.
        f"(SELECT {_COLUMNS}, {title} FROM facts f "  # noqa: S608
        "WHERE f.user_id = %s AND f.state = 'kept' ORDER BY f.said_at DESC LIMIT %s) "
        "UNION ALL "
        f"(SELECT {_COLUMNS}, NULL AS title FROM facts f "
        f"WHERE f.state = 'kept' AND f.user_id <> %s AND {seen} "
        "ORDER BY f.said_at DESC LIMIT %s)",
        (user.user_id, user.user_id, MAX_FACTS, user.user_id, *seen_params, MAX_FACTS),
    )
    return sorted(rows, key=lambda r: r["said_at"], reverse=True)


def _labels(rows: Sequence[dict[str, Any]], viewer_id: str) -> dict[str, str | None]:
    return {
        owner: users.display_label_for(owner)
        for owner in {r["user_id"] for r in rows if r["user_id"] != viewer_id}
    }


def _to_fact(row: dict[str, Any], viewer_id: str, labels: dict[str, str | None]) -> dict:
    mine = row["user_id"] == viewer_id
    chat = row.get("source_conversation_id") if mine else None
    title = row.get("title") if chat else None
    return {
        "id": str(row["id"]),
        "text": row["text"],
        "mine": mine,
        "shared": row["scope"] == "shared",
        "shared_by": None if mine else labels.get(row["user_id"]),
        # A deleted chat has no title any more, and then nothing to link to.
        "source": {
            "kind": row["source"],
            "conversation_id": str(chat) if chat and title is not None else None,
            "title": title,
        },
        "said_at": row["said_at"],
        "updated_at": row["updated_at"],
    }


def list_for(user: UserContext) -> list[dict[str, Any]]:
    rows = _visible_rows(user)
    labels = _labels(rows, user.user_id)
    return [_to_fact(r, user.user_id, labels) for r in rows]


def any_for(user: UserContext) -> bool:
    """A fact goes with this member's chats (when their switch is on)."""
    return bool(_visible_rows(user))


def _own_fact(user_id: str, fact_id: str) -> dict[str, Any]:
    row = _store().fetch_one(
        # SCOPE-EXEMPT: owner-keyed read of the member's own fact.
        f"SELECT {_COLUMNS}, "  # noqa: S608
        "(SELECT COALESCE(NULLIF(wc.title, ''), 'Chat') FROM web_conversations wc "
        "WHERE wc.conversation_id = f.source_conversation_id AND wc.user_id = f.user_id) AS title "
        "FROM facts f WHERE f.id = %s::uuid AND f.user_id = %s",
        (fact_id, user_id),
    )
    return _to_fact(row, user_id, {})


def offers(user_id: str, conversation_id: str | None = None) -> list[dict[str, Any]]:
    """The member's own open offers, of one chat or of all, newest first."""
    by_chat = "AND f.source_conversation_id = %s::uuid " if conversation_id else ""
    rows = _store().fetch_all(
        # SCOPE-EXEMPT: offers are private: owner-keyed.
        "SELECT f.id, f.text, f.source_conversation_id, f.said_at, "  # noqa: S608
        "(SELECT COALESCE(NULLIF(wc.title, ''), 'Chat') FROM web_conversations wc "
        "WHERE wc.conversation_id = f.source_conversation_id AND wc.user_id = f.user_id) AS title "
        f"FROM facts f WHERE f.user_id = %s AND f.state = 'offered' {by_chat}"
        "ORDER BY f.said_at DESC, f.id LIMIT 100",
        (user_id, conversation_id) if conversation_id else (user_id,),
    )
    return [
        {
            "id": str(r["id"]),
            "text": r["text"],
            "conversation_id": str(r["source_conversation_id"])
            if r.get("source_conversation_id")
            else None,
            "title": r.get("title"),
            "said_at": r["said_at"],
        }
        for r in rows
    ]


# ── marks ───────────────────────────────────────────────────────────────


def marks(user_id: str) -> list[dict[str, Any]]:
    """The member's newest marks. Raises when they can't be read."""
    return _store().fetch_all(
        # SCOPE-EXEMPT: owner-keyed; marks are never read for anyone else.
        "SELECT id, salt, words, must, recall FROM fact_marks WHERE user_id = %s "
        "ORDER BY created_at DESC LIMIT %s",
        (user_id, MAX_MARKS),
    )


def without_forgotten(user_id: str, text: str) -> str:
    """``text`` (of the member's own old chats) without what they deleted or corrected.
    Raises when the marks can't be read: the caller then leaves the text out."""
    if not text:
        return text
    return fact_words.without_matching(text, [m for m in marks(user_id) if m["recall"]])


def _add_mark(ms: Any, user_id: str, old: str, new: str | None, *, recall: bool) -> None:
    # One salt for all of a member's marks, so a sentence is hashed once.
    first = ms.fetch_one(
        # SCOPE-EXEMPT: owner-keyed.
        "SELECT salt FROM fact_marks WHERE user_id = %s ORDER BY created_at LIMIT 1",
        (user_id,),
    )
    salt = first["salt"] if first else secrets.token_hex(8)
    mark = fact_words.make_mark(old, new, salt, _display_name(user_id))
    if mark is None:
        return
    ms.execute(
        "INSERT INTO fact_marks (id, user_id, salt, words, must, recall) "
        "VALUES (%s::uuid, %s, %s, %s, %s, %s)",
        (str(uuid.uuid4()), user_id, mark["salt"], mark["words"], mark["must"], recall),
    )
    ms.execute(
        # SCOPE-EXEMPT: owner-keyed trim of the member's oldest marks.
        "DELETE FROM fact_marks WHERE id IN (SELECT id FROM fact_marks WHERE user_id = %s "
        "ORDER BY created_at DESC, id OFFSET %s)",
        (user_id, MAX_MARKS),
    )


def _drop_marks_of(ms: Any, user_id: str, text: str) -> None:
    """A fact the member states again is no longer forgotten."""
    gone = [str(m["id"]) for m in marks(user_id) if fact_words.lifts(m, text)]
    if gone:
        ms.execute(
            # SCOPE-EXEMPT: owner-keyed.
            "DELETE FROM fact_marks WHERE user_id = %s AND id = ANY(%s::uuid[])",
            (user_id, gone),
        )


# ── writing ─────────────────────────────────────────────────────────────


def _kept_texts(ms: Any, user_id: str) -> list[dict[str, Any]]:
    return ms.fetch_all(
        # SCOPE-EXEMPT: the member's own kept facts, to compare words.
        "SELECT id, text FROM facts WHERE user_id = %s AND state = 'kept' ORDER BY said_at DESC",
        (user_id,),
    )


def add(
    user_id: str,
    *,
    fact_id: str,
    text: str,
    source: str,
    conversation_id: str | None = None,
) -> Saved:
    """Save a fact the member stated or typed. The same id or the same fact again is not
    saved twice. Raises :class:`TooManyFacts` or :class:`IdTaken`."""
    ms = _store()
    with ms.transaction():
        _lock_member(ms, user_id)
        existing = ms.fetch_one(
            # SCOPE-EXEMPT: looked up by id to tell a repeat from a foreign id.
            "SELECT user_id, state FROM facts WHERE id = %s::uuid",
            (fact_id,),
        )
        if existing is not None and existing["user_id"] != user_id:
            raise IdTaken(fact_id)
        kept = _kept_texts(ms, user_id)
        if existing is not None and existing["state"] == "kept":
            found, created, also = fact_id, False, None
        else:
            same = next((k for k in kept if fact_words.same_fact(k["text"], text)), None)
            if same is not None:
                found, created, also = str(same["id"]), False, None
                _drop_marks_of(ms, user_id, text)
            else:
                if len(kept) >= MAX_FACTS:
                    raise TooManyFacts()
                near = next((k for k in kept if fact_words.nearly_same(text, k["text"])), None)
                _drop_offers_saying(ms, user_id, text, fact_id)
                ms.execute(
                    "INSERT INTO facts (id, user_id, state, text, source, "
                    "source_conversation_id, kept_at) "
                    "VALUES (%s::uuid, %s, 'kept', %s, %s, %s::uuid, NOW())",
                    (fact_id, user_id, text, source, conversation_id),
                )
                _drop_marks_of(ms, user_id, text)
                found, created, also = fact_id, True, near["text"] if near else None
    return Saved(_own_fact(user_id, found), created, also)


def _drop_offers_saying(ms: Any, user_id: str, text: str, fact_id: str) -> None:
    rows = ms.fetch_all(
        # SCOPE-EXEMPT: the member's own offers.
        "SELECT id, text FROM facts WHERE user_id = %s AND state = 'offered'",
        (user_id,),
    )
    gone = [
        str(r["id"])
        for r in rows
        if str(r["id"]) == fact_id or fact_words.same_fact(r["text"], text)
    ]
    if gone:
        ms.execute(
            # SCOPE-EXEMPT: owner-keyed.
            "DELETE FROM facts WHERE user_id = %s AND state = 'offered' AND id = ANY(%s::uuid[])",
            (user_id, gone),
        )


def _locked(ms: Any, fact_id: str) -> dict[str, Any] | None:
    return ms.fetch_one(
        # SCOPE-EXEMPT: locked by id; every caller checks the owner before doing anything.
        "SELECT user_id, state, text FROM facts WHERE id = %s::uuid FOR UPDATE",
        (fact_id,),
    )


def change(
    user_id: str, fact_id: str, *, text: str | None = None, shared: bool | None = None
) -> dict[str, Any] | None:
    """Correct and/or share the member's kept fact; ``None`` when there is no such fact."""
    ms = _store()
    with ms.transaction():
        _lock_member(ms, user_id)
        row = _locked(ms, fact_id)
        if row is None or row["user_id"] != user_id or row["state"] != "kept":
            return None
        if text is not None and text != row["text"]:
            ms.execute(
                # SCOPE-EXEMPT: owner checked under the row lock above.
                # Said today: of two facts that disagree, the later one counts.
                "UPDATE facts SET text = %s, said_at = NOW(), updated_at = NOW() "
                "WHERE id = %s::uuid AND user_id = %s",
                (text, fact_id, user_id),
            )
            _drop_marks_of(ms, user_id, text)
            _add_mark(ms, user_id, row["text"], text, recall=True)
        if shared is not None:
            ms.execute(
                # SCOPE-EXEMPT: owner checked under the row lock above.
                "UPDATE facts SET scope = %s, updated_at = NOW() "
                "WHERE id = %s::uuid AND user_id = %s",
                ("shared" if shared else "personal", fact_id, user_id),
            )
    return _own_fact(user_id, fact_id)


def _remove(user_id: str, fact_id: str, *, offers_only: bool) -> bool:
    ms = _store()
    with ms.transaction():
        _lock_member(ms, user_id)
        row = _locked(ms, fact_id)
        if row is None:
            return True
        if row["user_id"] != user_id or (offers_only and row["state"] != "offered"):
            return False
        ms.execute(
            # SCOPE-EXEMPT: owner checked under the row lock above.
            "DELETE FROM facts WHERE id = %s::uuid AND user_id = %s",
            (fact_id, user_id),
        )
        _add_mark(ms, user_id, row["text"], None, recall=row["state"] == "kept")
    return True


def delete(user_id: str, fact_id: str) -> bool:
    """``True`` when the fact is gone (also already before); ``False`` for another's."""
    return _remove(user_id, fact_id, offers_only=False)


def dismiss(user_id: str, fact_id: str) -> bool:
    """Refuse an offer. ``False`` for another member's row or a kept fact."""
    return _remove(user_id, fact_id, offers_only=True)


def keep(user_id: str, fact_id: str, text: str | None = None) -> dict[str, Any] | None:
    """The member's yes to an offer (a second yes changes nothing); ``None`` when unknown."""
    ms = _store()
    with ms.transaction():
        _lock_member(ms, user_id)
        row = _locked(ms, fact_id)
        if row is None or row["user_id"] != user_id:
            return None
        found = fact_id
        if row["state"] == "offered":
            text = text or row["text"]
            kept = _kept_texts(ms, user_id)
            same = next((k for k in kept if fact_words.same_fact(k["text"], text)), None)
            if same is not None:
                found = str(same["id"])
                ms.execute(
                    # SCOPE-EXEMPT: owner checked under the row lock above.
                    "DELETE FROM facts WHERE id = %s::uuid AND user_id = %s",
                    (fact_id, user_id),
                )
            else:
                if len(kept) >= MAX_FACTS:
                    raise TooManyFacts()
                ms.execute(
                    # SCOPE-EXEMPT: owner checked under the row lock above.
                    "UPDATE facts SET state = 'kept', text = %s, kept_at = NOW(), "
                    "updated_at = NOW() WHERE id = %s::uuid AND user_id = %s",
                    (text, fact_id, user_id),
                )
            _drop_marks_of(ms, user_id, text)
    return _own_fact(user_id, found)


def drop_offers_of_chat(ms: Any, user_id: str, conversation_id: str) -> None:
    """A deleted chat takes its offers with it (in the caller's transaction); kept facts stay."""
    ms.execute(
        # SCOPE-EXEMPT: owner-keyed delete of the member's own offers.
        "DELETE FROM facts WHERE user_id = %s AND source_conversation_id = %s::uuid "
        "AND state = 'offered'",
        (user_id, conversation_id),
    )


# ── the chat block ──────────────────────────────────────────────────────

_VECTORS: OrderedDict[str, list[float]] = OrderedDict()
_VECTORS_LOCK = threading.Lock()


def _remember_vectors(found: dict[str, list[float]]) -> None:
    with _VECTORS_LOCK:
        _VECTORS.update(found)
        while len(_VECTORS) > _VECTOR_CACHE_SIZE:
            _VECTORS.popitem(last=False)


def _nearest_first(question: str, texts: Sequence[str]) -> list[int]:
    """Indexes of ``texts``, nearest to the question first. Raises when embedding fails."""
    known = {t: v for t in dict.fromkeys(texts) if (v := _VECTORS.get(t)) is not None}
    missing = [t for t in dict.fromkeys(texts) if t not in known]
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        embedder = config.get_embedder()

        def embed() -> list[list[float]]:
            # Kept here, so an answer that comes too late still helps the next turn.
            got = embedder.embed_batch([question, *missing])
            _remember_vectors(dict(zip(missing, got[1:])))
            return got

        vectors = pool.submit(contextvars.copy_context().run, embed).result(timeout=_EMBED_LIMIT_S)
    finally:
        pool.shutdown(wait=False)
    asked = vectors[0]
    found = {**known, **dict(zip(missing, vectors[1:]))}

    def similarity(index: int) -> float:
        other = found[texts[index]]
        norm = math.hypot(*asked) * math.hypot(*other)
        return sum(a * b for a, b in zip(asked, other)) / norm if norm else 0.0

    return sorted(range(len(texts)), key=similarity, reverse=True)


def _display_name(user_id: str) -> str:
    """Never a part of the email address: this text can go to an online model."""
    owner = users.get_user_by_id(user_id)
    return " ".join((owner.display_name or "").split()) if owner else ""


def _line(row: dict[str, Any], names: dict[str, str]) -> str:
    """``names``: the display names of the other members whose facts are read."""
    text = row["text"]
    who = ""
    if row["user_id"] in names:
        who = f"{names[row['user_id']] or 'Someone in the household'}: "
        text, who = apply_pattern_pass(text), apply_pattern_pass(who)
    said = row["said_at"]
    line = neutralize_wrapper_breakout_literals(who + text, _WRAPPER_TAGS, case_insensitive=True)
    return f"- {line} ({said.day} {said:%b %Y})"


def _name_of(user_id: str) -> str:
    name = _display_name(user_id)
    return neutralize_wrapper_breakout_literals(name, _WRAPPER_TAGS) or "the member"


def _build_block(user: UserContext, question: str) -> FactsBlock | None:
    if not member_instructions.get(user.user_id).use_facts:
        return None
    rows = _visible_rows(user)  # newest first
    if not rows:
        return None
    framing = _FRAMING.format(name=_name_of(user.user_id))
    others = {r["user_id"] for r in rows if r["user_id"] != user.user_id}
    names = {owner: _display_name(owner) for owner in others}
    lines = [_line(r, names) for r in rows]
    costs = [estimate_tokens(line) + 1 for line in lines]
    base = estimate_tokens(framing) + estimate_tokens("<member_facts>\n</member_facts>")
    order: Sequence[int] = range(len(rows))
    if base + sum(costs) > MAX_BLOCK_TOKENS:
        try:
            order = _nearest_first(question, [r["text"] for r in rows])
        except Exception as exc:  # noqa: BLE001 - newest first instead
            _log.warning("facts: could not choose by meaning (%s)", type(exc).__name__)
    taken, tokens = [], base
    for index in order:
        if tokens + costs[index] <= MAX_BLOCK_TOKENS:
            taken.append(index)
            tokens += costs[index]
    if not taken:
        return None
    taken.sort(reverse=True)  # back in date order, oldest first
    labels = _labels([rows[i] for i in taken], user.user_id)
    body = "\n".join(lines[i] for i in taken)
    return FactsBlock(
        text=f"{framing}\n\n<member_facts>\n{body}\n</member_facts>",
        tokens=tokens,
        own_text="\n".join(lines[i] for i in taken if rows[i]["user_id"] == user.user_id),
        facts=tuple(_ref(rows[i], user.user_id, labels.get(rows[i]["user_id"])) for i in taken),
    )


def block(user: UserContext, question: str) -> FactsBlock | None:
    """The facts block of a chat turn, or ``None``. Fail-soft; never logs the text."""
    try:
        return _build_block(user, question)
    except Exception as exc:  # noqa: BLE001 - an answer without the facts
        _log.warning("facts: could not read them for a chat (%s)", type(exc).__name__)
        return None


# ── which facts an answer used ──────────────────────────────────────────


def _ref(row: dict[str, Any], viewer_id: str, label: str | None) -> dict[str, Any]:
    mine = row["user_id"] == viewer_id
    return {
        "id": str(row["id"]),
        "text": row["text"],
        "mine": mine,
        "shared_by": None if mine else label,
    }


def used(answer: str, question: str, facts_in_block: Sequence[dict]) -> list[dict[str, Any]]:
    """The facts of the block that the answer drew on (word matching)."""
    ids = set(fact_words.used_in(answer, question, [(f["id"], f["text"]) for f in facts_in_block]))
    return [f for f in facts_in_block if f["id"] in ids]


def visible_refs(user: UserContext, ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """``id -> ref`` for the saved ids this reader may see now."""
    if not ids:
        return {}
    seen, seen_params = owned_or_visible_filter(user, qualifier="f")
    rows = _store().fetch_all(
        # SCOPE-EXEMPT: owned_or_visible_filter.
        f"SELECT f.id, f.user_id, f.text FROM facts f "  # noqa: S608
        f"WHERE f.id = ANY(%s::uuid[]) AND f.state = 'kept' AND {seen}",
        (list(ids), *seen_params),
    )
    labels = _labels(rows, user.user_id)
    return {str(r["id"]): _ref(r, user.user_id, labels.get(r["user_id"])) for r in rows}


def valid_ids(value: Any) -> list[str]:
    """The fact ids of a saved ``fact_refs`` value; anything else is dropped."""
    out: list[str] = []
    for item in value if isinstance(value, list) else []:
        try:
            out.append(str(uuid.UUID(str(item))))
        except ValueError:
            continue
    return out
