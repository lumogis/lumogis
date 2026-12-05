# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""DOCX extractor via python-docx: headings, lists, tables (in reading order) and pages.

LUM-972. Walks ``Document.iter_inner_content()`` (python-docx >= 1.2), which
yields the body's direct paragraphs and tables in document order. Header and
footer parts are never read.

Not read (same as before this change, so nothing regresses): text inside content
controls (``w:sdt``, e.g. a cover page or a generated table of contents) and text
boxes, because ``iter_inner_content`` yields only the body's direct ``w:p`` /
``w:tbl`` children. Considered, not filed.

Pages: Word records ``w:lastRenderedPageBreak`` where it last laid the file out.
When the body has any, elements get pages counted from 1; otherwise ``page`` is
``None``. Explicit ``w:br w:type="page"`` breaks are not counted (they would
double-count with rendered breaks and undercount without them). The numbers are
therefore approximate.
"""

import logging
import re

from docx import Document
from docx.oxml.ns import qn
from models.ingest import DocElement

from config import extractor

_log = logging.getLogger(__name__)

_MAX_TABLE_ROWS = 2000
_MAX_ROW_CELLS = 64
_MAX_NESTED_DEPTH = 5
_HEADING_STYLE_RE = re.compile(r"^Heading\s+(\d)$", re.IGNORECASE)

_W_LRPB = qn("w:lastRenderedPageBreak")
_W_T = qn("w:t")


def _style_name(p) -> str:
    try:
        return (p.style.name or "") if p.style is not None else ""
    except Exception:  # noqa: BLE001 - a broken style reference is not a reason to fail the file
        return ""


def _is_list_paragraph(p, style: str) -> bool:
    ppr = p._p.pPr
    if ppr is not None and ppr.numPr is not None:
        return True
    return style.startswith("List")


def _breaks(el) -> tuple[int, int]:
    """Return ``(breaks before the first text, total breaks)`` inside an XML element."""
    lead = 0
    total = 0
    seen_text = False
    for node in el.iter():
        if node.tag == _W_LRPB:
            total += 1
            if not seen_text:
                lead += 1
        elif node.tag == _W_T and node.text:
            seen_text = True
    return lead, total


def _unique_cells(cells) -> list:
    seen: set = set()
    out = []
    for c in cells:
        tc = c._tc
        if tc in seen:
            continue
        seen.add(tc)
        out.append(c)
    return out


def _cell_text(cell, depth: int = 0) -> str:
    parts = [p.text.strip() for p in cell.paragraphs if p.text.strip()]
    text = " ".join(parts)
    if depth < _MAX_NESTED_DEPTH:
        nested: list[str] = []
        for t in cell.tables:
            for row in _table_cell_grid(t):
                for c in _unique_cells(row):
                    nt = _cell_text(c, depth + 1)
                    if nt:
                        nested.append(nt)
        if nested:
            text = (text + " ; " if text else "") + " ; ".join(nested)
    return " ".join(text.split())


def _table_cell_grid(table) -> list[list]:
    """Rows of cells (merged cells repeated), computed once per table."""
    try:
        ncols = len(table.columns)
        cells = table._cells
    except Exception:  # noqa: BLE001 - odd table XML: no rows rather than a failed file
        return []
    if not ncols or not cells:
        return []
    return [cells[i : i + ncols] for i in range(0, len(cells), ncols)]


def _table_rows(table, path_hint: str) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    truncated_rows = False
    truncated_cells = False
    for row in _table_cell_grid(table):
        if len(rows) >= _MAX_TABLE_ROWS:
            truncated_rows = True
            break
        cells = _unique_cells(row)
        if len(cells) > _MAX_ROW_CELLS:
            cells = cells[:_MAX_ROW_CELLS]
            truncated_cells = True
        texts = tuple(_cell_text(c) for c in cells)
        if any(texts):
            rows.append(texts)
    if truncated_rows or truncated_cells:
        _log.warning(
            "docx_table_truncated path=%s rows=%d cells=%s",
            path_hint,
            len(rows),
            "truncated" if truncated_cells else "ok",
        )
    return rows


@extractor(".docx")
def extract_docx(path: str) -> list[DocElement]:
    doc = Document(path)
    body = doc.element.body
    paged = any(True for _ in body.iter(_W_LRPB))
    page = 1
    elements: list[DocElement] = []

    for block in doc.iter_inner_content():
        if hasattr(block, "rows") and hasattr(block, "columns"):  # Table
            pg = page if paged else None
            rows = _table_rows(block, path)
            if rows:
                elements.append(DocElement(kind="table", page=pg, rows=tuple(rows)))
            if paged:
                page += _breaks(block._tbl)[1]
            continue

        text = block.text.strip()
        lead, total = _breaks(block._p) if paged else (0, 0)
        pg = (page + lead) if paged else None
        if paged:
            page += total
        if not text:
            continue
        style = _style_name(block)
        if style.lower() == "title":
            elements.append(DocElement(kind="heading", text=text, page=pg, level=1))
            continue
        m = _HEADING_STYLE_RE.match(style)
        if m:
            level = min(int(m.group(1)) + 1, 6)
            elements.append(DocElement(kind="heading", text=text, page=pg, level=max(level, 1)))
            continue
        if _is_list_paragraph(block, style):
            elements.append(DocElement(kind="list_item", text=text, page=pg))
            continue
        elements.append(DocElement(kind="paragraph", text=text, page=pg))
    return elements
