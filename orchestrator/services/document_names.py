# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Matching a document by its name (LUM-173): the only place that decides whether one matches.

The name is the one people read (the stored display name, else the file's leaf without its
upload id), never the folder or the storage id. The same rule exists twice, as SQL (which
rows) and as :func:`name_spans` (what to mark); the live test holds them together.

A query word of three or more characters matches anywhere in a name; a shorter one only at
the start or end of a word, or (letters only) written in capitals anywhere in it, so "cv"
finds ``ThomasCV.pdf`` and ``ThomasCV2026.pdf`` and not ``McVeigh.pdf``.

Query and name are compared in NFC: macOS sends file names decomposed.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass

from auth import UserContext
from services.document_scope import VisibleDocument
from services.query_words import STOP_WORDS
from services.sql_like import escape_like
from visibility import visible_filter

import config

MAX_NAME_WORDS = 8
# A file extension says nothing about which file is meant.
EXTENSIONS = frozenset(
    "pdf doc docx odt txt md rtf xls xlsx csv ppt pptx jpg jpeg png heic".split()
)
EXTRA_STOP = EXTENSIONS | frozenset(
    "my me in of to a an is it on at by or i we us find show open search file files "
    "document documents".split()
)

_QUERY_SPLIT = re.compile(r"""[\s_\-.,;:()\[\]{}'"‘’“”„!?/\\+&]+""")
# What separates the words of a name. The same class is written into the SQL below.
_NAME_SEPARATORS = r"[_\-.,;:()\[\]{}‘’“”„+&\s]"
_ALIAS = re.compile(r"[a-z_]+")


@dataclass(frozen=True)
class NameHit(VisibleDocument):
    all_words: bool = False
    whole_words: int = 0


def split_words(text: str) -> list[str]:
    """``text`` split as names are split: lower case, order and repeats kept."""
    text = unicodedata.normalize("NFC", text.replace("\x00", ""))
    return [w.lower() for w in _QUERY_SPLIT.split(text) if w]


def name_words(q: str) -> list[str]:
    """The words of a query to look for in names. Never raises on a ``str``."""
    words = list(dict.fromkeys(split_words(q)))
    # A query of only common words ("files") still searches for them.
    words = [w for w in words if w not in STOP_WORDS | EXTRA_STOP] or words
    if len(words) > 1:
        # Single letters say little, unless they are all there is ("R&D").
        words = [w for w in words if len(w) > 1 or w.isdigit()] or words
    if len(words) > MAX_NAME_WORDS:
        # sorted() is stable, so equal lengths keep first-seen order.
        keep = set(sorted(words, key=len, reverse=True)[:MAX_NAME_WORDS])
        words = [w for w in words if w in keep]
    return words


def NAME_SQL(alias: str) -> str:
    """The shown name of a ``file_index`` row. ``alias`` is a literal from code."""
    if not _ALIAS.fullmatch(alias):
        raise ValueError(f"invalid alias={alias!r}")
    return (
        f"normalize(COALESCE(NULLIF(btrim({alias}.display_name), ''), "
        f"regexp_replace(regexp_replace({alias}.file_path, '^.*/', ''), "
        "'^[0-9a-f]{32}_', '')), NFC)"
    )


def _spaced_sql(alias: str) -> str:
    """The shown name with one space between its words and one at each end."""
    return f"' ' || regexp_replace({NAME_SQL(alias)}, '{_NAME_SEPARATORS}+', ' ', 'g') || ' '"


def _capitals(word: str) -> str | None:
    """A short word of letters as it stands inside a joined name ("cv" -> "CV")."""
    return word.upper() if len(word) < 3 and word.isalpha() else None


def _part(col: str, word: str) -> tuple[str, list[str]]:
    esc = escape_like(word)
    like = f"{col} ILIKE %s ESCAPE '\\'"
    if len(word) >= 3:
        return like, [f"%{esc}%"]
    pieces, params = [like, like], [f"% {esc}%", f"%{esc} %"]
    if capitals := _capitals(word):
        pieces.append(f"{col} LIKE %s ESCAPE '\\'")
        params.append(f"%{escape_like(capitals)}%")
    return f"({' OR '.join(pieces)})", params


def _all_parts(col: str, words: list[str]) -> tuple[str, list[str]]:
    pieces = [_part(col, w) for w in words]
    sql = " AND ".join(p[0] for p in pieces) or "FALSE"
    return f"({sql})", [value for p in pieces for value in p[1]]


def list_name_sql(alias: str, words: list[str]) -> tuple[str, list[str]]:
    """``(condition, params)``: every word is in the name. No words matches nothing."""
    return _all_parts(f"({_spaced_sql(alias)})", words)


def find_by_name(
    user: UserContext,
    words: list[str],
    *,
    limit: int,
    scope_filter: str | None = None,
    ids: Collection[int] | None = None,
    readable_only: bool = False,
) -> list[NameHit]:
    """Documents this caller can see whose name matches, best first.

    A row qualifies when every word is in the name, or at least one is a whole word of it.
    The ranking happens before the limit, so newer weak matches never push out a good one.
    ``ids`` narrows to those rows (empty: nothing); ``readable_only`` to rows with text.
    """
    if not words or (ids is not None and not ids):
        return []
    all_sql, all_params = _all_parts("n.spaced", words)
    whole_sql = " + ".join("(n.spaced ILIKE %s ESCAPE '\\')::int" for _ in words)
    whole_params = [f"% {escape_like(w)} %" for w in words]
    clause, vis_params = visible_filter(user, scope_filter, qualifier="fi")
    # The reader's own shared copy is the same document as their source row (LUM-157), unless
    # one scope is asked for: then the source row may not be in it.
    hide_own_copy, hide_params = "", ()
    if scope_filter is None:
        hide_own_copy = "AND NOT (fi.published_from IS NOT NULL AND fi.user_id = %s)"
        hide_params = (user.user_id,)
    narrow = ""
    narrow_params: tuple = ()
    if ids is not None:
        narrow += " AND fi.id = ANY(%s)"
        narrow_params = (sorted(ids),)
    if readable_only:
        narrow += " AND fi.chunk_count > 0"
    rows = config.get_metadata_store().fetch_all(
        f"SELECT * FROM (SELECT n.*, {all_sql} AS all_words, {whole_sql} AS whole_words FROM ("
        "SELECT fi.id, fi.file_path, fi.file_type, fi.scope, fi.user_id, fi.chunk_count, "
        f"fi.display_name, fi.published_from, fi.updated_at, {_spaced_sql('fi')} AS spaced "
        f"FROM file_index fi WHERE {clause} "
        f"{hide_own_copy}{narrow}"
        # OFFSET 0 stops Postgres inlining the name expression into every ILIKE.
        " OFFSET 0) n) m WHERE m.all_words OR m.whole_words > 0 "
        "ORDER BY m.all_words DESC, m.whole_words DESC, m.updated_at DESC, m.id DESC LIMIT %s",
        (*all_params, *whole_params, *vis_params, *hide_params, *narrow_params, limit),
    )
    return [
        NameHit(
            id=int(r["id"]),
            file_path=str(r["file_path"]),
            scope=str(r["scope"]),
            owner_user_id=str(r["user_id"]),
            chunk_count=int(r.get("chunk_count") or 0),
            display_name=r.get("display_name"),
            file_type=str(r.get("file_type") or ""),
            published_from=r.get("published_from"),
            updated_at=r.get("updated_at"),
            all_words=bool(r.get("all_words")),
            whole_words=int(r.get("whole_words") or 0),
        )
        for r in rows or []
    ]


def name_spans(name: str, words: list[str]) -> list[tuple[int, int]]:
    """Where ``words`` are in the shown ``name``: merged code-point offsets, end exclusive."""
    spaced = " " + re.sub(_NAME_SEPARATORS, " ", name) + " "
    found: list[tuple[int, int]] = []
    for word in words:
        # A lookahead, so that overlapping occurrences are all seen.
        for m in re.finditer(f"(?={re.escape(word)})", spaced, re.IGNORECASE):
            start, end = m.start(), m.start() + len(word)
            inside = spaced[start - 1] != " " and spaced[end] != " "
            if len(word) < 3 and inside and spaced[start:end] != _capitals(word):
                continue
            found.append((start - 1, end - 1))
    merged: list[tuple[int, int]] = []
    for start, end in sorted(found):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged
