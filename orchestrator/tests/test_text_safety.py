# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Text that Postgres can hold, and text files read by their byte order mark (LUM-1188)."""

from __future__ import annotations

import codecs

import pytest
from adapters.text_extractor import extract_text
from models.ingest import DocElement
from models.ingest import ExtractResult
from routes.chat import _snippet
from services.text_safety import open_text
from services.text_safety import storable

import config
from services import document_elements as de

_TEXT = "Müller's garage code is 4711 😀\nThe spare key is at Anna's."


def _read(tmp_path, data: bytes) -> str:
    path = tmp_path / "note.txt"
    path.write_bytes(data)
    with open_text(path) as f:
        return f.read()


def test_storable_returns_the_same_object_when_nothing_changes():
    text = "plain text with an emoji 😀"
    assert storable(text) is text


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("a\x00b", "ab"),
        ("\x00", ""),
        ("a\ud83db", "a\ufffdb"),
        ("a\ude00b", "a\ufffdb"),
        # A model may stream the two halves of an emoji in two pieces.
        ("\ud83d" + "\ude00", "😀"),
        ("😀 \x00\ud83d", "😀 \ufffd"),
    ],
)
def test_storable_cleans_text(raw, clean):
    assert storable(raw) == clean


def test_storable_cleans_nested_values_and_keys():
    raw = [{"a\x00": ["b\x00", ("c\ud83d",)], 1: {"d": "e\x00"}}]
    assert storable(raw) == [{"a": ["b", ["c\ufffd"]], 1: {"d": "e"}}]
    assert raw[0]["a\x00"][0] == "b\x00"  # the input is left alone


@pytest.mark.parametrize("value", [None, True, False, 0, 1.5, b"a\x00"])
def test_storable_leaves_other_values(value):
    assert storable(value) is value


@pytest.mark.parametrize(
    ("bom", "codec"),
    [
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
        (codecs.BOM_UTF8, "utf-8"),
        (b"", "utf-8"),
    ],
)
def test_open_text_reads_by_byte_order_mark(tmp_path, bom, codec):
    assert _read(tmp_path, bom + _TEXT.encode(codec)) == _TEXT


def test_open_text_drops_a_broken_byte(tmp_path):
    assert _read(tmp_path, b"ab\xffcd") == "abcd"


@pytest.mark.parametrize(("data", "text"), [(b"", ""), (b"a", "a"), (b"\xff", "")])
def test_open_text_reads_tiny_files(tmp_path, data, text):
    assert _read(tmp_path, data) == text


def test_open_text_drops_an_odd_last_byte_of_utf16(tmp_path):
    assert _read(tmp_path, codecs.BOM_UTF16_LE + "ab".encode("utf-16-le") + b"c") == "ab"


# ── the readers ──────────────────────────────────────────────────────────────


def _utf16_note(tmp_path) -> str:
    path = tmp_path / "note.txt"
    path.write_bytes(codecs.BOM_UTF16_LE + _TEXT.encode("utf-16-le"))
    return str(path)


def test_extract_text_reads_a_utf16_file(tmp_path):
    assert extract_text(_utf16_note(tmp_path)) == _TEXT


def test_extract_elements_of_a_utf16_file_has_no_zero_character(tmp_path):
    elements = de.extract_elements(_utf16_note(tmp_path), ".txt").elements
    assert elements
    assert all("\x00" not in e.text for e in elements)


def test_elements_from_text_drops_zero_characters():
    assert [e.text for e in de.elements_from_text("a\x00b")] == ["ab"]
    assert de.elements_from_text("\x00\x00") == []


@pytest.mark.parametrize(
    "wrap",
    [list, lambda els: ExtractResult(elements=els, ocr_pages=2)],
    ids=["list", "extract-result"],
)
def test_extract_elements_cleans_elements_an_extractor_built(monkeypatch, wrap):
    clean = DocElement(kind="paragraph", text="kept")
    built = [
        DocElement(kind="heading", text="Ti\x00tle", level=1, page=1),
        DocElement(kind="paragraph", text="\x00"),
        DocElement(kind="table", rows=(("a\x00", "b"), ("1", "\x00"))),
        clean,
    ]
    monkeypatch.setattr(config, "get_extractors", lambda: {".x": lambda p: wrap(list(built))})
    result = de.extract_elements("f", ".x")
    assert result.elements == [
        DocElement(kind="heading", text="Title", level=1, page=1),
        DocElement(kind="table", rows=(("a", "b"), ("1", ""))),
        clean,
    ]
    assert result.elements[-1] is clean
    assert result.ocr_pages == (0 if wrap is list else 2)


def test_snippet_drops_zero_characters():
    assert _snippet("G\x00a\x00") == "Ga"
    assert _snippet("\x00\x00") is None
