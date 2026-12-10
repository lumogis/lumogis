# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Structure-aware chunker and token counting (LUM-972).

``chunk_elements`` never splits a table row or a list item, keeps a table's header
with its rows (repeating it when a table continues into the next chunk), merges
small neighbouring sections, and carries each chunk's heading path. The path is
embedded with the text (``Chunk.embed_text``) but not stored in ``Chunk.text``;
each heading's own line is stored once, in the first chunk after it, so headings
stay keyword-searchable. No word of the source is dropped: text that does not fit
its structured form (a wide table header, a split row's header, heading lines over
the caps or at the end of a document) is written as a plain paragraph (LUM-1052).

Credits (ideas only, no code copied): the heading stack, ``merge_peers``,
``repeat_table_header`` and ``contextualize`` follow docling-core (MIT, pinned
``d7e54595``); ``combine_text_under_n_chars`` follows Unstructured
``chunking/title.py`` (Apache-2.0).
"""

from __future__ import annotations

import logging
import math
import re
from collections import deque
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass

from models.ingest import DocElement
from services.document_elements import elements_from_text
from services.document_elements import render_table_row
from services.document_elements import render_table_separator

_log = logging.getLogger(__name__)

MAX_TOKENS = 512
MERGE_UNDER_TOKENS = 128
OVERLAP_TOKENS = 50  # only inside an oversized paragraph
SPECIAL_TOKENS = 2  # CLS / SEP, added once per chunk by the embedder
FALLBACK_FACTOR = 1.25  # cl100k -> WordPiece (512 WordPiece ~ 420 cl100k tokens)

_HEADING_MAX_CHARS = 200
_PATH_MAX_DEPTH = 6

TokenCounter = Callable[[str], int]


@dataclass(frozen=True)
class Chunk:
    text: str  # stored, shown, BM25
    embed_text: str  # dense embedding input (path prefix + text)
    page_start: int | None
    page_end: int | None
    heading_path: tuple[str, ...]
    oversized: bool = False  # a single unit (a word, a URL) that cannot fit the budget


# ---------------------------------------------------------------------------
# Token counting
# ---------------------------------------------------------------------------

_enc = None
_enc_loaded = False
_fallback_warned = False


def _load_encoder():
    global _enc, _enc_loaded
    if not _enc_loaded:
        _enc_loaded = True
        try:
            import tiktoken

            _enc = tiktoken.get_encoding("cl100k_base")
        except Exception:  # noqa: BLE001 - no cached encoding and no network: use chars/3
            _enc = None
    return _enc


def fallback_counter(text: str) -> int:
    """``ceil(cl100k tokens * 1.25)``; ``ceil(chars / 3)`` when tiktoken cannot load."""
    enc = _load_encoder()
    if enc is None:
        return math.ceil(len(text) / 3)
    return math.ceil(len(enc.encode(text, disallowed_special=())) * FALLBACK_FACTOR)


def resolve_token_counter(embedder) -> TokenCounter:
    """The embedder's own tokenizer when it offers one, else ``fallback_counter``. Never raises."""
    global _fallback_warned
    reason = "no_token_counter"
    try:
        fn = getattr(embedder, "token_counter", None)
        if callable(fn):
            counter = fn()
            if callable(counter):
                probe = counter("probe")
                if isinstance(probe, int) and not isinstance(probe, bool):
                    return counter
                reason = "counter_returned_non_int"
            else:
                reason = "token_counter_unavailable"
    except Exception as exc:  # noqa: BLE001
        reason = f"counter_error:{type(exc).__name__}"
    if not _fallback_warned:
        _fallback_warned = True
        _log.warning("chunking_token_counter_fallback reason=%s", reason)
    return fallback_counter


# ---------------------------------------------------------------------------
# Internal model
# ---------------------------------------------------------------------------


def _trunc(h: str) -> str:
    h = " ".join(h.split())
    return h if len(h) <= _HEADING_MAX_CHARS else h[: _HEADING_MAX_CHARS - 1] + "…"


@dataclass
class _Unit:
    kind: str  # para | item | row | header_only
    text: str  # rendered form (a row line for table rows)
    page: int | None
    cost: int = 0
    table: "_Table | None" = None
    row_index: int = 0  # data-row index inside its table
    cells: tuple[str, ...] = ()  # source cells of a row unit


@dataclass
class _Table:
    ncols: int
    header: tuple[str, ...]
    header_text: str = ""  # rendered header + separator
    header_cost: int = 0


@dataclass
class _Section:
    path: tuple[str, ...]
    heads: list[str]  # pending heading lines written at the start of the first chunk
    units: list[_Unit]


@dataclass
class _Piece:
    """One packed chunk before merging."""

    section_index: int
    heads_text: str
    body_text: str  # blocks only
    units: list[_Unit]
    body_cost: int  # heads + blocks (no prefix, no specials)
    oversized: bool = False
    exact: int = 0  # SPECIAL_TOKENS + count(embed_text)


def _heading_line(level: int, text: str) -> str:
    return "#" * level + " " + text


def _plain_cells(cells: Sequence[str]) -> str:
    """Source cells as one plain line: whitespace collapsed, empty cells dropped, ``|`` kept."""
    return " | ".join(c for c in (" ".join(str(x).split()) for x in cells) if c)


def _blocks_text(units: list[_Unit], *, repeat_header: bool) -> str:
    """Render units: list items together, table rows as one Markdown table, paragraphs apart."""
    blocks: list[str] = []
    i = 0
    n = len(units)
    while i < n:
        u = units[i]
        if u.kind == "item":
            j = i
            lines = []
            while j < n and units[j].kind == "item":
                lines.append(units[j].text)
                j += 1
            blocks.append("\n".join(lines))
            i = j
        elif u.kind in ("row", "header_only") and u.table is not None:
            j = i
            lines = []
            tbl = u.table
            while j < n and units[j].table is tbl and units[j].kind in ("row", "header_only"):
                lines.append(units[j].text)
                j += 1
            first = units[i]
            needs_header = first.kind == "header_only" or first.row_index == 0 or repeat_header
            if first.kind == "header_only":
                blocks.append(tbl.header_text)
            elif needs_header:
                blocks.append(tbl.header_text + "\n" + "\n".join(lines))
            else:
                blocks.append("\n".join(lines))
            i = j
        else:
            blocks.append(u.text)
            i += 1
    return "\n\n".join(blocks)


# ---------------------------------------------------------------------------
# Oversized units
# ---------------------------------------------------------------------------

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def _split_oversized(
    text: str, avail_first: int, avail_rest: int, count: TokenCounter
) -> list[tuple[str, bool]]:
    """Split ``text`` into pieces that fit; returns ``(piece, oversized)`` pairs.

    Sentences first, then (for a sentence that is still too long) words. Pieces
    after the first overlap their predecessor by up to ``OVERLAP_TOKENS`` (or a
    quarter of the budget, whichever is smaller). Every piece takes at least one
    new atom, so this always terminates.
    """
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]
    atoms: list[tuple[str, int]] = []
    for s in sentences:
        c = count(s)
        if c <= max(avail_rest, 1):
            atoms.append((s, c))
        else:
            for w in s.split():
                atoms.append((w, count(w)))
    pieces: list[tuple[str, bool]] = []
    i = 0
    carried: list[tuple[str, int]] = []
    while i < len(atoms):
        avail = avail_first if not pieces else avail_rest
        avail = max(avail, 1)
        overlap_budget = min(OVERLAP_TOKENS, max(avail // 4, 0))
        cur: list[tuple[str, int]] = list(carried)
        cur_cost = sum(c for _, c in cur)
        new_count = 0
        # Drop the carried overlap when the next atom would not fit with it.
        if cur and cur_cost + atoms[i][1] > avail:
            cur, cur_cost = [], 0
        while i < len(atoms):
            a, c = atoms[i]
            if c > avail and " " in a:
                # Sentences were sized against avail_rest; the first piece has less
                # room (pending heading lines), so a sentence can fit later pieces
                # but not this one. Cut it into words here rather than emit it whole
                # over budget (VERIFY-PLAN LUM-972).
                atoms[i : i + 1] = [(w, count(w)) for w in a.split()]
                continue
            if cur and cur_cost + c > avail and new_count > 0:
                break
            if cur and cur_cost + c > avail and new_count == 0:
                cur, cur_cost = [], 0  # overlap + this atom do not fit: no overlap
            cur.append((a, c))
            cur_cost += c
            new_count += 1
            i += 1
            if cur_cost >= avail:
                break
        text_piece = " ".join(a for a, _ in cur)
        pieces.append((text_piece, cur_cost > avail))
        # Overlap for the next piece: trailing atoms of this piece.
        carried = []
        if i < len(atoms) and overlap_budget > 0 and len(cur) > 1:
            total = 0
            for a, c in reversed(cur):
                if total + c > overlap_budget or len(carried) >= len(cur) - 1:
                    break
                carried.insert(0, (a, c))
                total += c
    return pieces


# ---------------------------------------------------------------------------
# Chunker
# ---------------------------------------------------------------------------


def chunk_elements(
    elements: Sequence[DocElement],
    count_tokens: TokenCounter,
    *,
    max_tokens: int = MAX_TOKENS,
) -> list[Chunk]:
    """Pack ``elements`` into chunks of at most ``max_tokens`` embedder tokens."""
    count = count_tokens
    warned: set[str] = set()

    def warn_once(key: str, msg: str, *args) -> None:
        if key not in warned:
            warned.add(key)
            _log.info(msg, *args)

    # --- 1-3: heading stack, units, sections ---------------------------------
    stack: list[tuple[int, str]] = []
    pending: list[str] = []
    sections: list[_Section] = []
    current: _Section | None = None

    def path_now() -> tuple[str, ...]:
        return tuple(t for _, t in stack)[-_PATH_MAX_DEPTH:]

    def new_unit_section() -> _Section:
        nonlocal current
        if current is None:
            current = _Section(path=path_now(), heads=list(pending), units=[])
            if len(pending) > _PATH_MAX_DEPTH:
                # Too many lines for a heading block: all of them become body text.
                current.heads = []
                current.units.append(_Unit(kind="para", text="\n".join(pending), page=None))
            pending.clear()
            sections.append(current)
        return current

    for el in elements:
        if el.kind == "heading":
            text = _trunc(el.text)
            level = el.level or 1
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, text))
            # The path is truncated; the stored line keeps every word.
            pending.append(_heading_line(level, " ".join(el.text.split())))
            current = None  # a heading always starts a new section
            continue
        if el.kind == "table":
            rows = [tuple(r) for r in (el.rows or ())]
            if not rows:
                continue
            ncols = max(len(r) for r in rows) or 1
            header = rows[0]
            tbl = _Table(
                ncols=ncols,
                header=header,
                header_text=render_table_row(header, ncols) + "\n" + render_table_separator(ncols),
            )
            tbl.header_cost = count(tbl.header_text)
            sec = new_unit_section()
            if len(rows) == 1:
                sec.units.append(
                    _Unit(kind="header_only", text=tbl.header_text, page=el.page, table=tbl)
                )
            else:
                for ri, row in enumerate(rows[1:]):
                    sec.units.append(
                        _Unit(
                            kind="row",
                            text=render_table_row(row, ncols),
                            page=el.page,
                            table=tbl,
                            row_index=ri,
                            cells=row,
                        )
                    )
            continue
        text = el.text.strip()
        if not text:
            continue
        sec = new_unit_section()
        if el.kind == "list_item":
            sec.units.append(_Unit(kind="item", text="- " + text, page=el.page))
        else:
            sec.units.append(_Unit(kind="para", text=text, page=el.page))

    # Heading lines left at the end (a closing "Signatures", or a document of headings
    # only) would otherwise be in no chunk, and a re-read would delete what was indexed.
    if pending:
        sections.append(_Section(path=path_now(), heads=[], units=[]))
        sections[-1].units.append(_Unit(kind="para", text="\n".join(pending), page=None))
        pending.clear()

    # --- 4-5: pack each section into pieces ----------------------------------
    pieces_by_section: list[list[_Piece]] = []
    prefix_by_section: list[str] = []

    for si, sec in enumerate(sections):
        for u in sec.units:
            u.cost = count(u.text)
        heads_text = "\n".join(sec.heads)
        heads_cost = count(heads_text) if heads_text else 0

        # Budget precedence: repeated table header, then prefix depth, then prefix.
        hdr_costs = [u.table.header_cost for u in sec.units if u.table is not None]
        max_hdr = max(hdr_costs, default=0)
        quarter = max_tokens // 4

        def avail_with(prefix: str, hdr: int, heads: int) -> int:
            pc = count(prefix + "\n\n") if prefix else 0
            return max_tokens - SPECIAL_TOKENS - pc - heads - hdr

        full_prefix = " > ".join(sec.path)
        last_prefix = sec.path[-1] if sec.path else ""
        prefix = full_prefix
        repeat_header = True
        if avail_with(prefix, max_hdr, heads_cost) < quarter:
            repeat_header = False
            if avail_with(prefix, 0, heads_cost) < quarter:
                prefix = last_prefix
                if avail_with(prefix, 0, heads_cost) < quarter:
                    prefix = ""
            warn_once(
                "budget",
                "chunking_budget_reduced path_len=%d header_tokens=%d",
                len(sec.path),
                max_hdr,
            )
        # Heading lines over half the budget are packed as body text, not repeated
        # as a block. The precedence above keeps using their cost.
        if heads_cost > max_tokens // 2:
            sec.units.insert(0, _Unit(kind="para", text=heads_text, page=None, cost=heads_cost))
            sec.heads = []
            heads_text = ""
            heads_cost = 0
            warn_once(
                "budget",
                "chunking_budget_reduced path_len=%d header_tokens=%d",
                len(sec.path),
                max_hdr,
            )
        prefix_cost = count(prefix + "\n\n") if prefix else 0
        base = SPECIAL_TOKENS + prefix_cost

        # A table whose header leaves too little room is packed as plain row text.
        for tbl in {id(u.table): u.table for u in sec.units if u.table is not None}.values():
            if tbl.header_cost * 2 > max_tokens - base - heads_cost:
                warn_once("row", "chunking_oversized_row header_tokens=%d", tbl.header_cost)
                # An all-empty header or row falls back to its old text (bare pipes),
                # so that output is the same as before LUM-1052.
                htext = _plain_cells(tbl.header)
                first_row = next(
                    (i for i, u in enumerate(sec.units) if u.table is tbl and u.kind == "row"),
                    None,
                )
                if first_row is not None and htext:
                    # The header is not repeated, so write it once before its rows.
                    page = sec.units[first_row].page
                    sec.units.insert(
                        first_row, _Unit(kind="para", text=htext, page=page, cost=count(htext))
                    )
                for u in sec.units:
                    if u.table is tbl and u.kind == "row":
                        u.kind = "para"
                        u.text = _plain_cells(u.cells) or u.text
                        u.cost = count(u.text)
                        u.table = None
                    elif u.table is tbl and u.kind == "header_only":
                        u.kind = "para"
                        u.text = htext or " | ".join(tbl.header)
                        u.cost = count(u.text)
                        u.table = None

        out: list[_Piece] = []
        queue: deque[_Unit] = deque(sec.units)
        first_chunk = True

        def make_piece(units: list[_Unit], first: bool, oversized: bool = False) -> _Piece:
            body = _blocks_text(units, repeat_header=repeat_header)
            h = heads_text if first else ""
            full = (h + "\n\n" + body) if (h and body) else (h or body)
            # One exact count of the chunk as it will be embedded; the body cost used
            # by the merge pass is derived from it (the prefix is constant per section).
            embed_probe = (prefix + "\n\n" + full) if prefix else full
            exact = SPECIAL_TOKENS + count(embed_probe)
            # Flag any chunk that still exceeds the budget after best effort (a single
            # unit, or pending heading lines, that cannot be made to fit).
            if exact > max_tokens:
                oversized = True
            return _Piece(
                section_index=si,
                heads_text=h,
                body_text=full,
                units=units,
                body_cost=max(exact - base, 0),
                oversized=oversized,
                exact=exact,
            )

        while queue:
            cur: list[_Unit] = []
            cur_cost = base + (heads_cost if first_chunk else 0)
            tables_in_chunk: set[int] = set()
            while queue:
                u = queue[0]
                need = u.cost
                if u.table is not None and id(u.table) not in tables_in_chunk:
                    if u.kind == "header_only" or u.row_index == 0 or repeat_header:
                        need += u.table.header_cost if u.kind != "header_only" else 0
                if cur and cur_cost + need > max_tokens:
                    break
                if not cur and cur_cost + need > max_tokens:
                    # Oversized unit: split it on its own.
                    queue.popleft()
                    avail_rest = max(max_tokens - base, 1)
                    avail_first = max(avail_rest - (heads_cost if first_chunk else 0), 1)
                    plain = u.text
                    if u.kind == "row":
                        plain = _plain_cells(u.cells) or u.text
                        header = ""
                        if u.table is not None and (u.row_index == 0 or repeat_header):
                            header = _plain_cells(u.table.header)
                        if header:
                            plain = header + "\n" + plain
                        warn_once("row", "chunking_oversized_row header_tokens=%d", 0)
                    split = _split_oversized(plain, avail_first, avail_rest, count)
                    for k, (piece_text, over) in enumerate(split):
                        if over:
                            warn_once("word", "chunking_oversized_word")
                        pu = _Unit(
                            kind="para", text=piece_text, page=u.page, cost=count(piece_text)
                        )
                        out.append(make_piece([pu], first_chunk, oversized=over))
                        first_chunk = False
                    cur_cost = base
                    break
                queue.popleft()
                cur.append(u)
                cur_cost += need
                if u.table is not None:
                    tables_in_chunk.add(id(u.table))
            if cur:
                piece = make_piece(cur, first_chunk)
                # Exact check against the real counter; give units back until it fits.
                while piece.exact > max_tokens and len(cur) > 1:
                    queue.appendleft(cur.pop())
                    piece = make_piece(cur, first_chunk)
                if piece.exact > max_tokens:
                    piece.oversized = True
                out.append(piece)
                first_chunk = False
        pieces_by_section.append(out)
        prefix_by_section.append(prefix)

    # --- 6: merge small single-chunk sibling sections ------------------------
    final: list[Chunk] = []

    def pages_of(units: list[_Unit]) -> tuple[int | None, int | None]:
        ps = [u.page for u in units if u.page is not None]
        return (min(ps), max(ps)) if ps else (None, None)

    def build(
        text: str, path: tuple[str, ...], prefix: str, units: list[_Unit], over: bool
    ) -> None:
        text = text.strip()
        if not text:
            return
        ps, pe = pages_of(units)
        embed = (prefix + "\n\n" + text) if prefix else text
        final.append(
            Chunk(
                text=text,
                embed_text=embed,
                page_start=ps,
                page_end=pe,
                heading_path=path,
                oversized=over,
            )
        )

    si = 0
    n_sections = len(sections)
    while si < n_sections:
        pcs = pieces_by_section[si]
        sec = sections[si]
        if len(pcs) != 1 or not sec.path or pcs[0].oversized:
            for pc in pcs:
                build(pc.body_text, sec.path, prefix_by_section[si], pc.units, pc.oversized)
            si += 1
            continue
        acc = pcs[0]
        acc_units = list(acc.units)
        acc_text = acc.body_text
        acc_body_cost = acc.body_cost
        parent = sec.path[:-1]
        parent_prefix = " > ".join(parent)
        parent_prefix_cost = count(parent_prefix + "\n\n") if parent_prefix else 0
        merged_any = False
        nxt = si + 1
        while nxt < n_sections:
            npcs = pieces_by_section[nxt]
            nsec = sections[nxt]
            if (
                len(npcs) != 1
                or not nsec.path
                or npcs[0].oversized
                or nsec.path[:-1] != parent
                or SPECIAL_TOKENS + parent_prefix_cost + acc_body_cost >= MERGE_UNDER_TOKENS
            ):
                break
            # Count the joined text itself: the "\n\n" join and token boundaries can
            # cost more than the two parts did apart (VERIFY-PLAN LUM-972).
            cand_text = acc_text + "\n\n" + npcs[0].body_text
            cand_body_cost = count(cand_text)
            cand_cost = SPECIAL_TOKENS + parent_prefix_cost + cand_body_cost
            if cand_cost > max_tokens:
                break
            acc_text = cand_text
            acc_body_cost = cand_body_cost
            acc_units.extend(npcs[0].units)
            merged_any = True
            nxt += 1
        if merged_any:
            build(acc_text, parent, parent_prefix, acc_units, False)
        else:
            build(acc.body_text, sec.path, prefix_by_section[si], acc.units, acc.oversized)
        si = nxt if merged_any else si + 1

    return final


def chunk_text(text: str, count_tokens: TokenCounter | None = None) -> list[str]:
    """Split plain text into chunk strings (estimates only; use ``chunk_elements`` to write)."""
    if not text or not text.strip():
        return []
    chunks = chunk_elements(elements_from_text(text), count_tokens or fallback_counter)
    return [c.text for c in chunks]
