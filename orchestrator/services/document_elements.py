# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Turn any extractor result into document elements, and elements back into text (LUM-972).

This module is **the** way to read a file's text: ``extract_elements`` calls the
registered extractor and normalises what it returns (``str``, ``list[DocElement]``
or ``ExtractResult``); ``elements_to_text`` renders elements as Markdown-ish text
(entity extraction, the empty check, email attachments); ``elements_from_text``
is the fallback parser for text that has no structure of its own (``.txt``/``.md``,
paperless OCR, RSS/pages, email-attachment text).

Security note: ``elements_from_text`` infers structure from text the document
controls. A hostile line can only make **its own document's** chunks into
headings, list items, tables or pages; nothing leaves that document.
"""

from __future__ import annotations

import re
from dataclasses import replace

from models.ingest import DocElement
from models.ingest import ExtractResult

import config

__all__ = [
    "DocElement",
    "ExtractResult",
    "MAX_TEXT_PAGE",
    "elements_from_text",
    "elements_to_text",
    "extract_elements",
    "render_table_markdown",
]

# A page number above this (from form feeds in text) becomes ``None``, so ten
# thousand hostile form feeds cannot put a page in the millions on a citation.
MAX_TEXT_PAGE = 10_000

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(\S.*)$")
# An ALL-CAPS label is a section (not a title) only when it has no digits and
# stands alone between blank lines: invoice-style OCR ("TOTAL 45.00", "IBAN
# DE89…") must not be cut into many tiny sections.
_ALLCAPS_RE = re.compile(r"^[A-Z][A-Z\s,.\-]{3,59}$")
_LIST_RE = re.compile(r"^(?:[-*•]\s+|\d{1,4}[.)]\s+)(\S.*)$")
_TABLE_SEP_CELL_RE = re.compile(r"^:?-{3,}:?$")


def extract_elements(path: str, ext: str) -> ExtractResult:
    """Run the extractor registered for ``ext`` and normalise its result.

    No zero character from any reader gets past here, so none reaches the index.

    Raises ``KeyError`` when no extractor is registered (as a direct registry
    lookup would) and ``TypeError`` for an unsupported return type.
    """
    fn = config.get_extractors()[ext]
    result = fn(path)
    if isinstance(result, ExtractResult):
        return replace(result, elements=_without_zero_characters(result.elements))
    if isinstance(result, str):
        return ExtractResult(elements=elements_from_text(result))
    if isinstance(result, list):
        for item in result:
            if not isinstance(item, DocElement):
                raise TypeError(f"extractor returned a list containing {type(item).__name__}")
        return ExtractResult(elements=_without_zero_characters(result))
    raise TypeError(f"extractor returned {type(result).__name__}")


def _without_zero_characters(elements) -> list[DocElement]:
    """For elements an extractor built itself; only one that holds such a character is remade."""
    out: list[DocElement] = []
    for el in elements:
        rows = el.rows or ()
        if "\x00" not in el.text and not any("\x00" in str(c) for row in rows for c in row):
            out.append(el)
            continue
        text = el.text.replace("\x00", "")
        # Left without text: dropped, as ``DocElement`` refuses a blank heading.
        if el.kind != "table" and not text.strip():
            continue
        out.append(replace(el, text=text, rows=None if el.rows is None else _clean_rows(rows)))
    return out


def _clean_rows(rows) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(str(c).replace("\x00", "") for c in row) for row in rows)


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------


def _clean_cell(cell: str) -> str:
    return " ".join(str(cell).split()).replace("|", "\\|")


def render_table_row(cells, ncols: int) -> str:
    """One ``| a | b |`` line, padded to ``ncols`` cells."""
    padded = [_clean_cell(c) for c in cells] + [""] * (ncols - len(cells))
    return "| " + " | ".join(padded) + " |"


def render_table_separator(ncols: int) -> str:
    return "| " + " | ".join(["---"] * ncols) + " |"


def render_table_markdown(rows) -> str:
    """Render ``rows`` (first row = header) as a Markdown table.

    Short rows are padded; cell text has whitespace collapsed and ``|`` escaped.
    A table with one row renders as header + separator only.
    """
    rows = [list(r) for r in rows]
    if not rows:
        return ""
    ncols = max(len(r) for r in rows) or 1
    lines: list[str] = []
    for i, row in enumerate(rows):
        lines.append(render_table_row(row, ncols))
        if i == 0:
            lines.append(render_table_separator(ncols))
    return "\n".join(lines)


def _split_table_line(line: str) -> list[str]:
    """Split a ``| a | b |`` line on unescaped ``|``; ``\\|`` becomes ``|``."""
    s = line.strip()
    cells: list[str] = []
    cur: list[str] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    cells.append("".join(cur))
    if s.startswith("|") and cells:
        cells = cells[1:]
    if s.endswith("|") and not s.endswith("\\|") and cells:
        cells = cells[:-1]
    return [c.strip() for c in cells]


def _is_table_separator(line: str) -> bool:
    if "-" not in line or "|" not in line:
        return False
    cells = _split_table_line(line)
    return bool(cells) and all(_TABLE_SEP_CELL_RE.match(c) for c in cells)


# ---------------------------------------------------------------------------
# Text -> elements
# ---------------------------------------------------------------------------


def _parse_segment(segment: str, page: int | None) -> list[DocElement]:
    lines = [ln.rstrip("\r") for ln in segment.split("\n")]
    out: list[DocElement] = []
    para: list[str] = []
    n = len(lines)

    def flush_para() -> None:
        if para:
            out.append(DocElement(kind="paragraph", text="\n".join(para), page=page))
            para.clear()

    i = 0
    last_was_list = False
    while i < n:
        raw = lines[i]
        line = raw.strip()
        if not line:
            flush_para()
            last_was_list = False
            i += 1
            continue

        m = _MD_HEADING_RE.match(line)
        if m:
            flush_para()
            out.append(
                DocElement(
                    kind="heading", text=m.group(2).strip(), page=page, level=len(m.group(1))
                )
            )
            last_was_list = False
            i += 1
            continue

        if _ALLCAPS_RE.match(line):
            before_blank = i == 0 or not lines[i - 1].strip()
            after_blank = i == n - 1 or not lines[i + 1].strip()
            if before_blank and after_blank and not para:
                out.append(
                    DocElement(kind="heading", text=" ".join(line.split()), page=page, level=2)
                )
                last_was_list = False
                i += 1
                continue

        if "|" in line and i + 1 < n and _is_table_separator(lines[i + 1].strip()):
            header = _split_table_line(line)
            j = i + 2
            data: list[tuple[str, ...]] = []
            while j < n and lines[j].strip() and "|" in lines[j]:
                data.append(tuple(_split_table_line(lines[j])))
                j += 1
            flush_para()
            rows = (tuple(header), *data)
            out.append(DocElement(kind="table", page=page, rows=rows))
            last_was_list = False
            i = j
            continue

        lm = _LIST_RE.match(line)
        if lm:
            flush_para()
            out.append(DocElement(kind="list_item", text=lm.group(1).strip(), page=page))
            last_was_list = True
            i += 1
            continue

        if last_was_list and raw[:1].isspace() and out and out[-1].kind == "list_item":
            prev = out[-1]
            out[-1] = DocElement(kind="list_item", text=f"{prev.text} {line}", page=page)
            i += 1
            continue

        last_was_list = False
        para.append(line)
        i += 1
    flush_para()
    return out


def elements_from_text(text: str) -> list[DocElement]:
    """Parse plain text into elements (the fallback for ``str`` extractors).

    ``\\f`` starts the next page. Pages count from 1 **only if** the text holds a
    form feed, else ``page`` is ``None``.
    """
    text = (text or "").replace("\x00", "")
    if not text.strip():
        return []
    if "\f" not in text:
        return _parse_segment(text, None)
    out: list[DocElement] = []
    for idx, segment in enumerate(text.split("\f")):
        page = idx + 1
        out.extend(_parse_segment(segment, page if page <= MAX_TEXT_PAGE else None))
    return out


# ---------------------------------------------------------------------------
# Elements -> text
# ---------------------------------------------------------------------------


def _render_element(el: DocElement) -> str:
    if el.kind == "heading":
        return "#" * (el.level or 1) + " " + el.text
    if el.kind == "list_item":
        return "- " + el.text
    if el.kind == "table":
        return render_table_markdown(el.rows or ())
    return el.text


def elements_to_text(elements) -> str:
    """Render elements as text (headings ``#``, tables Markdown, items ``- x``).

    Form feeds carry pages: ``first_page - 1`` at the start, ``page - previous``
    before an element on a higher page (so an empty page 2 still gives page 3 its
    number), and one trailing ``\\f`` when no other form feed was written so a
    one-page document keeps ``page=1``. ``elements_from_text(elements_to_text(x))``
    round-trips kind, text, level, rows and page for elements whose paragraph and
    list text is not itself heading, list or table syntax. A single-line ALL-CAPS
    paragraph comes back as a heading; that is accepted.
    """
    elements = list(elements)
    if not elements:
        return ""
    parts: list[str] = []
    pages = [e.page for e in elements if e.page is not None]
    ff_written = 0
    previous: int | None = None
    if pages:
        lead = pages[0] - 1
        if lead > 0:
            parts.append("\f" * lead)
            ff_written += lead
        previous = pages[0]
    for i, el in enumerate(elements):
        if i > 0:
            parts.append("\n\n")
        if el.page is not None and previous is not None and el.page > previous:
            step = el.page - previous
            parts.append("\f" * step)
            ff_written += step
            previous = el.page
        parts.append(_render_element(el))
    if pages and ff_written == 0:
        parts.append("\f")
    return "".join(parts)
