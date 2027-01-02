# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The reading tools of an agent run (LUM-1201).

Nothing calls them today: they belong to ``services.agent_run.run_agent``, kept and tested for
the household's own routines (LUM-1133).

Four tools, all reads, none goes online. None reads email, nor a document Lumogis made from
mail. They exist on the ``"agent"`` surface only
(``services.tools._surface_specs``), so chat and connected apps never see them. Each handler
acts as the member, through the ordinary visibility rules; notes are the owner's own.

A handler returns ``{"items": [...], "opened": bool}`` or ``{"error": ...}`` as JSON.
``services.agent_run.SourceBook`` turns the items into sources the model can name.
No query, title or text is ever logged.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import asdict
from xml.sax.saxutils import escape

from fastapi import HTTPException
from models.agent import Found
from models.tool_spec import ToolSpec
from services.agent_run import OPENED_CHARS
from services.agent_run import clean
from services.agent_run import cut
from services.captures import get_capture
from services.captures import list_captures
from services.chat_attachments import beginning_and_passages
from services.chat_attachments import library_text
from services.context_budget import estimate_tokens
from services.context_budget import truncate_text
from services.day_facts import day_words
from services.day_facts import member_context
from services.day_facts import note_body
from services.day_facts import note_title
from services.day_facts import without_mail
from services.document_scope import visible_rows
from services.document_search import search_documents
from services.documents import display_name_for
from services.email_search import QueryTooShort
from services.online_activity import member_timezone
from services.query_words import question_words

import config

_log = logging.getLogger(__name__)

SURFACE = "agent"
CONNECTOR = "lumogis-agent"
#: Notes tagged so are earlier briefs' own suggestions; they are not searched.
BRIEF_TAG = "morning-brief"

_MAX_HITS = 5
# Passages and rows of the second search, when documents from mail took places of the first.
_DEEP = 200
# Per word, more than are shown, so that the ranking by matched words has something to rank.
_PER_WORD = 20
_MAX_WORDS = 4
_OPENED_TOKENS = 500
_LIBRARY_CHARS = 60_000
_LIST_TEXT_CHARS = 300
_EXCERPT_CHARS = 160


class _NotFound(Exception):
    """An id the member cannot open: unknown, someone else's or taken out of chat."""


def _query(input_: dict, key: str = "query") -> str:
    value = str(input_.get(key) or "").strip()
    if len(value) < 3:
        raise QueryTooShort("at least 3 characters")
    return value


def _by_words(query: str, search: Callable[[str], list[tuple]]) -> list:
    """The best hits for ``query``: the whole of it first, then word by word.

    ``search`` returns ``(key, time)`` rows. A note search matches its words as one phrase,
    but a model asks for several loose ones. A hit of the whole query comes first, then the
    most words, then the newest.
    """
    hits: dict[str, list] = {}

    def add(rows: list[tuple], score: int) -> None:
        for key, stamp in rows:
            hits.setdefault(key, [0, stamp])[0] += score

    add(search(query), _MAX_WORDS + 1)
    if len(hits) < _MAX_HITS:
        for word in question_words(query, limit=_MAX_WORDS):
            if word != query.lower():
                add(search(word), 1)
    ranked = sorted(hits, key=lambda key: tuple(hits[key]), reverse=True)
    return ranked[:_MAX_HITS]


def find_documents(input_: dict, *, user_id: str) -> tuple[list[Found], bool]:
    query = _query(input_)
    zone = member_timezone(user_id)[0]
    user = member_context(user_id)

    def search(**reach) -> tuple[list, bool]:
        """(the hits that are not from mail, whether any was left out)."""
        response = search_documents(user, query, **reach)
        if not response.hits and response.degraded:
            raise RuntimeError("content not searched")  # "nothing found" would not be true
        rows = visible_rows(user, [hit.document_id for hit in response.hits])
        kept = {doc.id for doc in without_mail(rows.values())}
        hits = [hit for hit in response.hits if hit.document_id in kept]
        return hits, len(hits) < len(response.hits)

    hits, left_out = search(limit=_MAX_HITS * 4)
    if left_out and len(hits) < _MAX_HITS:
        # Mail can fill all the passages that one search reads: look further.
        hits, _ = search(limit=_DEEP, passages=_DEEP)
    hits = hits[:_MAX_HITS]
    return [
        Found(
            kind="document",
            ref=str(hit.document_id),
            title=hit.display_name,
            when=day_words(hit.indexed_at, zone) if hit.indexed_at else "",
            text=hit.excerpt[:_EXCERPT_CHARS],
        )
        for hit in hits
    ], False


def _read_document(input_: dict, *, user_id: str) -> tuple[list[Found], bool]:
    raw_id = str(input_.get("document_id", "")).strip()
    if not (raw_id.isascii() and raw_id.isdigit()):
        raise _NotFound
    document_id = int(raw_id)
    doc = visible_rows(member_context(user_id), [document_id]).get(document_id)
    if doc is None or not without_mail([doc]):
        raise _NotFound
    text, _ = library_text(doc, max_chars=_LIBRARY_CHARS)
    if not text:
        raise RuntimeError("no text")
    looking_for = str(input_.get("looking_for") or "")
    shown = text
    if estimate_tokens(text) > _OPENED_TOKENS or len(escape(text)) > OPENED_CHARS:
        # Cut until it fits, rather than cutting its end off: the matching passages come last.
        for tokens in range(_OPENED_TOKENS, 0, -25):
            shown = beginning_and_passages(text, looking_for, max_tokens=tokens)
            if len(escape(shown)) <= OPENED_CHARS:
                break
    zone = member_timezone(user_id)[0]
    found = Found(
        kind="document",
        ref=str(doc.id),
        title=display_name_for({"display_name": doc.display_name, "file_path": doc.file_path}),
        when=day_words(doc.updated_at, zone) if doc.updated_at else "",
        text=cut(shown, OPENED_CHARS),
    )
    return [found], True


def note_found(user_id: str, capture_id: str, *, max_chars: int) -> Found | None:
    """One own note the member lets the AI use, or None."""
    detail = get_capture(
        config.get_metadata_store(), user_id=user_id, capture_id=capture_id, with_links=False
    )
    if not detail.in_chat:
        return None
    body = note_body(detail)
    return Found(
        kind="note",
        ref=detail.id,
        title=note_title(detail.title, body),
        when=day_words(detail.updated_at, member_timezone(user_id)[0]),
        text=body[:max_chars],
    )


def find_notes(input_: dict, *, user_id: str) -> tuple[list[Found], bool]:
    def search(q: str) -> list[tuple]:
        items, _total = list_captures(
            config.get_metadata_store(),
            user_id=user_id,
            scope="personal",
            limit=_PER_WORD,
            offset=0,
            q=q,
            exclude_tag=BRIEF_TAG,
            in_chat_only=True,
        )
        return [(item.id, item.updated_at) for item in items]

    notes = [
        note_found(user_id, capture_id, max_chars=_LIST_TEXT_CHARS)
        for capture_id in _by_words(_query(input_), search)
    ]
    return [n for n in notes if n is not None], False


def _read_note(input_: dict, *, user_id: str) -> tuple[list[Found], bool]:
    note = note_found(user_id, str(input_.get("note_id", "")).strip(), max_chars=10_000)
    if note is None:
        raise _NotFound
    text = cut(truncate_text(note.text, _OPENED_TOKENS), OPENED_CHARS)
    return [Found(note.kind, note.ref, note.title, note.when, text)], True


def _handler(name: str, read: Callable) -> Callable:
    """``read`` as a tool handler: cleaned JSON, and a fixed answer for every failure."""

    def handle(input_: dict, *, user_id: str) -> str:
        try:
            found, opened = read(input_, user_id=user_id)
            items = [
                {k: clean(v) if isinstance(v, str) else v for k, v in asdict(f).items()}
                for f in found
            ]
            return json.dumps({"items": items, "opened": opened})
        except _NotFound:
            return json.dumps({"error": "not_found"})
        except QueryTooShort:
            return json.dumps({"error": "use at least 3 letters"})
        except HTTPException as exc:
            if exc.status_code == 404:  # get_capture says "no such note" so
                return json.dumps({"error": "not_found"})
            _log.warning("agent tool failed: tool=%s type=HTTPException", name)
        except Exception as exc:  # noqa: BLE001 - the model goes on without it
            _log.warning("agent tool failed: tool=%s type=%s", name, type(exc).__name__)
        return json.dumps({"error": "could_not_read"})

    return handle


def _spec(name: str, read: Callable, description: str, params: dict[str, str]) -> ToolSpec:
    return ToolSpec(
        name=name,
        connector=CONNECTOR,
        action_type=name,
        is_write=False,
        egress=False,
        definition={
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {k: {"type": "string", "description": v} for k, v in params.items()},
                "required": list(params),
            },
        },
        handler=_handler(name, read),
    )


AGENT_TOOL_SPECS: tuple[ToolSpec, ...] = (
    _spec(
        "find_documents",
        find_documents,
        "Search the documents by name and content. Returns up to 5 with their document_id.",
        {"query": "A few words."},
    ),
    _spec(
        "read_document",
        _read_document,
        "Open one document: its beginning and the parts that match what you look for.",
        {
            "document_id": "The document_id shown for the document.",
            "looking_for": "Words to find in it, such as: amount due date.",
        },
    ),
    _spec(
        "find_notes",
        find_notes,
        "Search the member's notes. Returns up to 5 with their note_id.",
        {"query": "A few words."},
    ),
    _spec(
        "read_note",
        _read_note,
        "Open one note.",
        {"note_id": "The note_id shown for the note."},
    ),
)
