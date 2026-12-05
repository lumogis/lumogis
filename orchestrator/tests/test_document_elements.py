# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-972 — DocElement contract, text <-> elements, extractor result normalisation."""

from __future__ import annotations

import pytest
from models.ingest import DocElement
from models.ingest import ExtractResult

import config
from services import document_elements as de


def test_doc_element_rejects_bad_shapes():
    with pytest.raises(ValueError):
        DocElement(kind="heading", text="x")  # no level
    with pytest.raises(ValueError):
        DocElement(kind="heading", text="x", level=7)
    with pytest.raises(ValueError):
        DocElement(kind="heading", text="  ", level=1)
    with pytest.raises(ValueError):
        DocElement(kind="table", text="oops", rows=(("a",),))
    with pytest.raises(ValueError):
        DocElement(kind="paragraph", text="x", rows=(("a",),))
    with pytest.raises(ValueError):
        DocElement(kind="paragraph", text="x", page=0)
    with pytest.raises(ValueError):
        DocElement(kind="paragraph", text="x", page=True)


def test_elements_from_text_headings_lists_tables():
    text = (
        "# A\n\nSCHEDULE\n\n- x\n1. y\n\n"
        "| a | b |\n| --- | --- |\n| 1 | 2 |\n\nA plain paragraph.\n"
    )
    els = de.elements_from_text(text)
    assert [e.kind for e in els] == [
        "heading",
        "heading",
        "list_item",
        "list_item",
        "table",
        "paragraph",
    ]
    assert els[0].level == 1 and els[1].level == 2
    assert els[4].rows == (("a", "b"), ("1", "2"))


def test_elements_from_text_form_feed_pages():
    els = de.elements_from_text("p1\fp2\fp3")
    assert [e.page for e in els] == [1, 2, 3]
    assert [e.page for e in de.elements_from_text("no pages here")] == [None]
    hostile = de.elements_from_text("\f" * 10_001 + "late paragraph")
    assert hostile[0].page is None


def test_elements_round_trip():
    original = [
        DocElement(kind="heading", text="Terms", level=2, page=1),
        DocElement(kind="paragraph", text="Some text here.", page=1),
        DocElement(kind="list_item", text="first", page=2),
        DocElement(kind="table", rows=(("k", "v"), ("a|b", "2")), page=2),
    ]
    assert de.elements_from_text(de.elements_to_text(original)) == original


def test_round_trip_keeps_page_gaps_and_single_page():
    gap = [
        DocElement(kind="paragraph", text="one", page=1),
        DocElement(kind="paragraph", text="three", page=3),
    ]
    assert [e.page for e in de.elements_from_text(de.elements_to_text(gap))] == [1, 3]
    second = [DocElement(kind="paragraph", text=t, page=2) for t in ("a b", "c d")]
    assert [e.page for e in de.elements_from_text(de.elements_to_text(second))] == [2, 2]
    first = [DocElement(kind="paragraph", text=t, page=1) for t in ("a b", "c d")]
    assert [e.page for e in de.elements_from_text(de.elements_to_text(first))] == [1, 1]
    assert "\f" not in de.elements_to_text([DocElement(kind="paragraph", text="x")])


def test_all_caps_heading_needs_to_stand_alone():
    assert de.elements_from_text("\n\nSCHEDULE\n\nText")[0].kind == "heading"
    assert [e.kind for e in de.elements_from_text("TOTAL\n45.00")] == ["paragraph"]
    assert de.elements_from_text("INVOICE NO 12345")[0].kind == "paragraph"
    assert de.elements_from_text("# Total")[0].kind == "heading"


def test_render_table_escapes_pipes_and_newlines():
    out = de.render_table_markdown([("h1", "h2"), ("a|b\nc",)])
    assert "a\\|b c" in out
    last = out.splitlines()[-1]
    assert last.count("|") - last.count("\\|") == 3  # padded to two columns


def test_malformed_table_is_a_paragraph():
    els = de.elements_from_text("| a | b |\n| 1 | 2 |")
    assert [e.kind for e in els] == ["paragraph"]


def test_extract_elements_accepts_str_list_and_result(monkeypatch):
    el = DocElement(kind="paragraph", text="hello")
    reg = {
        ".s": lambda p: "plain text",
        ".l": lambda p: [el],
        ".r": lambda p: ExtractResult(elements=[el], ocr_pages=2),
        ".bad": lambda p: 42,
        ".none": lambda p: None,
        ".mixed": lambda p: ["str"],
    }
    monkeypatch.setattr(config, "get_extractors", lambda: reg)
    assert de.extract_elements("x", ".s").elements[0].text == "plain text"
    assert de.extract_elements("x", ".l").elements == [el]
    assert de.extract_elements("x", ".r").ocr_pages == 2
    for ext in (".bad", ".none", ".mixed"):
        with pytest.raises(TypeError):
            de.extract_elements("x", ext)
    with pytest.raises(KeyError):
        de.extract_elements("x", ".missing")
