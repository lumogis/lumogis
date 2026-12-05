# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-972 — DOCX extractor (tables, headings, lists, pages) and the odd-file canary."""

from __future__ import annotations

import logging

import pytest
from tests.helpers.document_fixtures import make_docx
from tests.helpers.document_fixtures import make_pdf
from tests.helpers.document_fixtures import require_module


@pytest.fixture()
def docx_mod():
    require_module("docx")
    from adapters import docx_extractor

    return docx_extractor


@pytest.fixture()
def term_docx(tmp_path):
    p = tmp_path / "term.docx"
    make_docx(p)
    return str(p)


def test_docx_table_rows_in_reading_order(docx_mod, term_docx):
    els = docx_mod.extract_docx(term_docx)
    kinds = [(e.kind, e.text) for e in els]
    i_events = kinds.index(("heading", "Events"))
    i_table = [i for i, e in enumerate(els) if e.kind == "table"][0]
    i_notes = kinds.index(("heading", "Notes"))
    assert i_events < i_table < i_notes
    rows = els[i_table].rows
    assert rows[0] == ("Event", "Date", "Place")
    assert rows[1] == ("Sports day", "Friday 14 June 2026", "Field B")
    assert rows[3] == ("Closing", "Summer fair")  # merged cell appears once


def test_docx_headings_and_levels(docx_mod, term_docx):
    els = docx_mod.extract_docx(term_docx)
    levels = {e.text: e.level for e in els if e.kind == "heading"}
    assert levels == {"School term": 1, "Events": 2, "Notes": 3}


def test_docx_heading_9_collapses_to_6(docx_mod, tmp_path):
    from docx import Document

    d = Document()
    if "Heading 9" not in [s.name for s in d.styles]:
        d.styles.add_style("Heading 9", 1)
    d.add_paragraph("Deep", style="Heading 9")
    p = tmp_path / "h9.docx"
    d.save(str(p))
    els = docx_mod.extract_docx(str(p))
    assert els[0].level == 6


def test_docx_list_items(docx_mod, term_docx):
    items = [e for e in docx_mod.extract_docx(term_docx) if e.kind == "list_item"]
    assert [e.text for e in items] == ["Bring a water bottle", "Wear sports kit", "Sun cream"]


def test_docx_header_footer_excluded(docx_mod, term_docx):
    blob = " ".join(
        e.text + " ".join(c for r in (e.rows or ()) for c in r)
        for e in docx_mod.extract_docx(term_docx)
    )
    assert "HEADER-SECRET-TEXT" not in blob and "FOOTER-SECRET-TEXT" not in blob


def test_docx_pages_from_rendered_breaks(docx_mod, term_docx, tmp_path):
    els = docx_mod.extract_docx(term_docx)
    before = [e.page for e in els if e.kind in ("table",) or e.text in ("School term", "Events")]
    after = [e.page for e in els if e.text in ("Notes", "Sun cream")]
    assert set(before) == {1} and set(after) == {2}
    plain = tmp_path / "plain.docx"
    make_docx(plain, with_rendered_page_break=False)
    assert {e.page for e in docx_mod.extract_docx(str(plain))} == {None}


def test_docx_nested_table_flattened(docx_mod, tmp_path):
    from docx import Document

    d = Document()
    outer = d.add_table(rows=1, cols=2)
    outer.cell(0, 0).text = "Outer"
    inner = outer.cell(0, 1).add_table(rows=1, cols=2)
    inner.cell(0, 0).text = "in1"
    inner.cell(0, 1).text = "in2"
    p = tmp_path / "n.docx"
    d.save(str(p))
    table = [e for e in docx_mod.extract_docx(str(p)) if e.kind == "table"][0]
    assert "in1 ; in2" in table.rows[0][1]


def test_docx_row_cap(docx_mod, tmp_path, caplog):
    from docx import Document

    d = Document()
    t = d.add_table(rows=2001, cols=1)
    for i, row in enumerate(t.rows):
        row.cells[0].text = f"r{i}"
    p = tmp_path / "big.docx"
    d.save(str(p))
    with caplog.at_level(logging.WARNING):
        table = [e for e in docx_mod.extract_docx(str(p)) if e.kind == "table"][0]
    assert len(table.rows) == 2000
    assert sum("docx_table_truncated" in r.message for r in caplog.records) == 1

    d = Document()
    t = d.add_table(rows=1, cols=65)
    for i in range(65):
        t.cell(0, i).text = f"c{i}"
    p2 = tmp_path / "wide.docx"
    d.save(str(p2))
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        table = [e for e in docx_mod.extract_docx(str(p2)) if e.kind == "table"][0]
    assert len(table.rows[0]) == 64
    assert sum("docx_table_truncated" in r.message for r in caplog.records) == 1


def test_docx_blank_content_dropped(docx_mod, tmp_path):
    from docx import Document

    d = Document()
    d.add_heading("", level=1)
    d.add_heading("", level=0)
    d.add_paragraph("", style="List Bullet")
    d.add_paragraph("   ")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text = "A"
    t.cell(1, 1).text = "B"
    p = tmp_path / "blank.docx"
    d.save(str(p))
    els = docx_mod.extract_docx(str(p))
    assert [e.kind for e in els] == ["table"]
    assert els[0].rows == (("A", ""), ("", "B"))  # blank cells stay "" in their row


def test_docx_vertical_merge_rows(docx_mod, tmp_path):
    """python-docx 1.2 returns the TOP cell for each continued row of a vertical merge, so
    the value repeats in every row it spans (what row-atomic chunks want). No row is dropped."""
    from docx import Document

    d = Document()
    t = d.add_table(rows=3, cols=2)
    t.cell(0, 0).text = "Group"
    t.cell(0, 1).text = "Item"
    t.cell(1, 0).merge(t.cell(2, 0)).text = "Fruit"
    t.cell(1, 1).text = "Apple"
    t.cell(2, 1).text = "Pear"
    p = tmp_path / "v.docx"
    d.save(str(p))
    rows = [e for e in docx_mod.extract_docx(str(p)) if e.kind == "table"][0].rows
    assert len(rows) == 3
    assert rows[1] == ("Fruit", "Apple") and rows[2] == ("Fruit", "Pear")


def test_odd_documents_never_raise(docx_mod, tmp_path):
    """Canary: odd but valid DOCX and PDF files extract (possibly to nothing) without raising."""
    from docx import Document

    cases = {}
    d = Document()
    d.add_heading("", level=1)
    cases["empty_headings"] = d
    d = Document()
    d.add_table(rows=1, cols=1)
    cases["one_by_one"] = d
    d = Document()
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).merge(t.cell(0, 1)).add_table(rows=1, cols=1)
    cases["nested_in_merged"] = d
    cases["no_body"] = Document()
    for name, doc in cases.items():
        p = tmp_path / f"{name}.docx"
        doc.save(str(p))
        docx_mod.extract_docx(str(p))

    require_module("pdfminer")
    from adapters import pdf_extractor

    blank = tmp_path / "blank.pdf"
    make_pdf(blank, [""], mediabox=(1, 1))
    pdf_extractor.extract_pdf(str(blank))
    nocontent = tmp_path / "nocontent.pdf"
    make_pdf(nocontent, [""])
    pdf_extractor.extract_pdf(str(nocontent))
