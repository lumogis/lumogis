# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-972 — the one OCR helper and the image extractor built on it."""

from __future__ import annotations

import inspect

import pytest
from tests.helpers.document_fixtures import require_module


def _data():
    words = [
        # block, par, line, word, conf
        (1, 1, 1, "Hello", "96"),
        (1, 1, 1, "wrld", "30"),  # low confidence
        (1, 1, 1, "", "-1"),  # tesseract non-word box
        (1, 1, 2, "again", "91.5"),
        (2, 1, 1, "Second", "88"),
    ]
    return {
        "text": [w[3] for w in words],
        "conf": [w[4] for w in words],
        "block_num": [w[0] for w in words],
        "par_num": [w[1] for w in words],
        "line_num": [w[2] for w in words],
    }


@pytest.fixture()
def ocr(monkeypatch):
    require_module("pytesseract")
    require_module("PIL")
    from adapters import ocr_extractor

    calls = []

    def fake_image_to_data(img, **kw):
        calls.append(kw)
        return _data()

    monkeypatch.setattr(ocr_extractor.pytesseract, "image_to_data", fake_image_to_data)
    return ocr_extractor, calls


def test_ocr_image_lines_groups_lines_and_filters_confidence(ocr):
    mod, calls = ocr
    assert mod.ocr_image_lines(object()) == ["Hello", "again", "", "Second"]
    # min_conf=0 keeps the conf-30 word; the -1 box is still dropped.
    assert mod.ocr_image_lines(object(), min_conf=0) == ["Hello wrld", "again", "", "Second"]
    mod.ocr_image_lines(object(), timeout=60)
    assert calls[-1]["timeout"] == 60


def test_extract_ocr_returns_paragraph_elements(ocr, tmp_path, monkeypatch):
    mod, _ = ocr
    from PIL import Image

    p = tmp_path / "a.png"
    Image.new("RGB", (4, 4), "white").save(p)
    res = mod.extract_ocr(str(p))
    assert [e.kind for e in res.elements] == ["paragraph", "paragraph"]
    assert all(e.page is None for e in res.elements)
    assert res.ocr_pages == 1
    monkeypatch.setattr(mod, "ocr_image_lines", lambda img, **kw: [])
    empty = mod.extract_ocr(str(p))
    assert empty.elements == [] and empty.ocr_pages == 1  # it WAS OCR'd


def test_pdf_and_image_use_same_ocr_helper():
    require_module("pytesseract")
    require_module("pdfminer")
    from adapters import ocr_extractor
    from adapters import pdf_extractor

    assert "ocr_image_lines" in inspect.getsource(ocr_extractor.extract_ocr)
    src = inspect.getsource(pdf_extractor)
    assert "ocr_image_lines" in src
    assert "image_to_string" not in src
