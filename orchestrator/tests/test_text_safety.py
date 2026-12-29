# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Text that Postgres can hold, and text files read in their encoding (LUM-1188, LUM-1191)."""

from __future__ import annotations

import codecs
import json
from types import SimpleNamespace

import pytest
from adapters.notebook_extractor import extract_notebook
from adapters.text_extractor import extract_text
from models.ingest import DocElement
from models.ingest import ExtractResult
from routes.chat import _snippet
from services.text_safety import open_text
from services.text_safety import storable

import config
from services import document_elements as de
from services import tools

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


# ── Windows-1252 (LUM-1191) ──────────────────────────────────────────────────

_GERMAN = "Müller sagte: „Gruß“ – 5 €"


def test_open_text_reads_windows_1252(tmp_path):
    assert _read(tmp_path, _GERMAN.encode("cp1252")) == _GERMAN


def test_extract_text_reads_a_windows_1252_notebook(tmp_path):
    notebook = {"cells": [{"cell_type": "markdown", "source": [_GERMAN]}]}
    path = tmp_path / "note.ipynb"
    path.write_bytes(json.dumps(notebook, ensure_ascii=False).encode("cp1252"))
    assert _GERMAN in extract_notebook(str(path))


def test_open_text_keeps_utf8_with_one_broken_byte(tmp_path):
    data = "Müller ".encode() + b"\xff" + " Gruß".encode()
    assert _read(tmp_path, data) == "Müller  Gruß"


def test_open_text_counts_a_character_split_between_two_pieces_as_whole(tmp_path):
    # Read piece by piece without care, both halves of the "ü" would count as broken.
    head = "a" * (1024 * 1024 - 1)
    data = head.encode() + "ü".encode() + b" \xff"
    assert _read(tmp_path, data) == head + "ü "


def test_open_text_trusts_a_utf8_mark(tmp_path):
    assert _read(tmp_path, codecs.BOM_UTF8 + b"ab\xff\xfecd") == "abcd"


def test_open_text_drops_the_bytes_windows_1252_does_not_use(tmp_path):
    assert _read(tmp_path, b"a\x81\x8d\x8f\x90\x9db \xfc") == "ab ü"


@pytest.mark.parametrize(
    ("data", "text"), [(b"", ""), (b"a", "a"), (b"\xff", "ÿ"), (b"ab\xffcd", "abÿcd")]
)
def test_open_text_reads_tiny_files(tmp_path, data, text):
    assert _read(tmp_path, data) == text


def test_open_text_drops_an_odd_last_byte_of_utf16(tmp_path):
    assert _read(tmp_path, codecs.BOM_UTF16_LE + "ab".encode("utf-16-le") + b"c") == "ab"


def test_open_text_judges_only_the_bytes_it_is_told_to_look_at(tmp_path):
    path = tmp_path / "note.txt"
    path.write_bytes(b"a" * 10 + b" " + b"\xfc" * 5)
    with open_text(path, look=10) as f:
        assert f.read(10) == "a" * 10
    with open_text(path, look=10) as f:
        assert f.read() == "a" * 10 + " "  # read as UTF-8: the broken bytes go


def test_open_text_does_not_count_a_character_cut_at_the_end_of_the_look(tmp_path):
    path = tmp_path / "note.txt"
    path.write_bytes("abü".encode() * 2)
    # The look ends inside the first "ü": nothing broken, so still UTF-8.
    with open_text(path, look=3) as f:
        assert f.read() == "abüabü"


def test_read_file_looks_at_the_start_of_a_large_file_only(tmp_path, monkeypatch):
    path = tmp_path / "big.txt"
    path.write_bytes("Gruß ".encode() * 20_000 + b"\xff" * 100_000)
    monkeypatch.setenv("FILESYSTEM_ROOT", str(tmp_path))
    monkeypatch.setattr("visibility.visible_filter", lambda user: ("TRUE", ()))
    monkeypatch.setattr(
        config, "get_metadata_store", lambda: SimpleNamespace(fetch_one=lambda *a: {"ok": 1})
    )
    content = json.loads(tools._read_file({"path": str(path)}, user_id="u1"))["content"]
    assert content.startswith("Gruß Gruß ")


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
