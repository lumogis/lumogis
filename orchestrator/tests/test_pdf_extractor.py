# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-972 — PDF extractor: per-page text, per-page OCR, bounds, and the lazy-import rule."""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys

import pytest
from tests.helpers.document_fixtures import PdfFormPage
from tests.helpers.document_fixtures import PdfImagePage
from tests.helpers.document_fixtures import make_pdf
from tests.helpers.document_fixtures import require_module

import config


@pytest.fixture()
def pdf_mod(monkeypatch):
    require_module("pdfminer")
    require_module("pytesseract")
    require_module("pdf2image")
    require_module("PIL")
    from adapters import pdf_extractor

    monkeypatch.delenv("EXTRACTOR_OCR_DPI", raising=False)
    monkeypatch.delenv("EXTRACTOR_OCR_MAX_PAGES", raising=False)
    monkeypatch.delenv("EXTRACTOR_OCR_MIN_PAGE_CHARS", raising=False)
    monkeypatch.setenv("EXTRACTOR_OCR_ENABLED", "true")
    return pdf_extractor


class _Img:
    closed = False

    def close(self):
        self.closed = True


@pytest.fixture()
def fake_ocr(monkeypatch):
    """Mock the render and the OCR helper; record how they were called."""
    import adapters.ocr_extractor as ocr_mod
    import pdf2image

    state = {"renders": [], "ocr": [], "lines": ["Scanned words", "second line"], "raise_on": set()}

    def fake_convert(path, **kw):
        state["renders"].append(kw)
        if kw["first_page"] in state["raise_on"]:
            raise RuntimeError("render failed")
        return [_Img()]

    def fake_lines(img, **kw):
        state["ocr"].append(kw)
        return list(state["lines"])

    monkeypatch.setattr(pdf2image, "convert_from_path", fake_convert)
    monkeypatch.setattr(ocr_mod, "ocr_image_lines", fake_lines)
    return state


def _pdf(tmp_path, pages, **kw):
    p = tmp_path / "t.pdf"
    make_pdf(p, pages, **kw)
    return str(p)


def test_pdf_ocr_only_low_text_pages(pdf_mod, fake_ocr, tmp_path):
    res = pdf_mod.extract_pdf(_pdf(tmp_path, ["Alpha text", PdfImagePage("scan"), "Gamma text"]))
    assert len(fake_ocr["renders"]) == 1
    r = fake_ocr["renders"][0]
    assert (r["first_page"], r["last_page"], r["dpi"]) == (2, 2, 200)
    assert sorted({e.page for e in res.elements}) == [1, 2, 3]
    assert res.ocr_pages == 1 and res.ocr_pages_skipped == 0


def test_pdf_ocr_dpi_env_clamped(pdf_mod, fake_ocr, tmp_path, monkeypatch):
    path = _pdf(tmp_path, [PdfImagePage("scan")])
    monkeypatch.setenv("EXTRACTOR_OCR_DPI", "600")
    pdf_mod.extract_pdf(path)
    assert fake_ocr["renders"][-1]["dpi"] == 300
    monkeypatch.setenv("EXTRACTOR_OCR_DPI", "abc")
    pdf_mod.extract_pdf(path)
    assert fake_ocr["renders"][-1]["dpi"] == 200
    monkeypatch.setenv("EXTRACTOR_OCR_DPI", "0")
    assert config.get_extractor_ocr_dpi() == 72
    monkeypatch.setenv("EXTRACTOR_OCR_MAX_PAGES", "-1")
    assert config.get_extractor_ocr_max_pages() == 0


def test_pdf_ocr_disabled(pdf_mod, fake_ocr, tmp_path, monkeypatch):
    monkeypatch.setenv("EXTRACTOR_OCR_ENABLED", "false")
    res = pdf_mod.extract_pdf(_pdf(tmp_path, ["Alpha text", PdfImagePage("scan")]))
    assert fake_ocr["renders"] == []
    assert {e.page for e in res.elements} == {1}
    assert res.ocr_pages == 0


def test_pdf_ocr_page_cap(pdf_mod, fake_ocr, tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("EXTRACTOR_OCR_MAX_PAGES", "1")
    with caplog.at_level(logging.WARNING):
        res = pdf_mod.extract_pdf(_pdf(tmp_path, [PdfImagePage("a"), PdfImagePage("b")]))
    assert len(fake_ocr["renders"]) == 1
    assert res.ocr_pages_skipped == 1
    assert sum("pdf_ocr_page_cap" in r.message for r in caplog.records) == 1


def test_pdf_ocr_page_failure_isolated(pdf_mod, fake_ocr, tmp_path, caplog):
    fake_ocr["raise_on"] = {2}
    with caplog.at_level(logging.WARNING):
        res = pdf_mod.extract_pdf(_pdf(tmp_path, ["Alpha text", PdfImagePage("x"), "Gamma text"]))
    assert {e.page for e in res.elements} == {1, 3}
    assert any("pdf_ocr_page_failed" in r.message for r in caplog.records)


def test_pdf_text_pages_keep_page_numbers(pdf_mod, fake_ocr, tmp_path):
    res = pdf_mod.extract_pdf(_pdf(tmp_path, ["one text", "two text", "three text"]))
    assert [(e.page, e.text) for e in res.elements] == [
        (1, "one text"),
        (2, "two text"),
        (3, "three text"),
    ]
    assert fake_ocr["renders"] == []


def test_pdf_ocr_passes_timeouts(pdf_mod, fake_ocr, tmp_path, monkeypatch):
    pdf_mod.extract_pdf(_pdf(tmp_path, [PdfImagePage("x")]))
    assert fake_ocr["renders"][0]["timeout"] == 60
    assert fake_ocr["ocr"][0]["timeout"] == 60

    import pdf2image

    calls = []

    def boom(path, **kw):
        calls.append(kw["first_page"])
        if kw["first_page"] == 2:
            raise subprocess.TimeoutExpired("pdftoppm", 60)
        return [_Img()]

    monkeypatch.setattr(pdf2image, "convert_from_path", boom)
    res = pdf_mod.extract_pdf(_pdf(tmp_path, [PdfImagePage("a"), PdfImagePage("b"), "text three"]))
    assert calls == [
        1,
        2,
    ]  # the timeout on page 2 is a per-page failure; page 3 has text, no render
    assert {e.page for e in res.elements} >= {1, 3}


def test_pdf_ocr_huge_page_lowers_dpi_or_skips(pdf_mod, fake_ocr, tmp_path, caplog):
    pdf_mod.extract_pdf(_pdf(tmp_path, [PdfImagePage("x")], mediabox=(3000, 3000)))
    assert fake_ocr["renders"][-1]["dpi"] == 144
    fake_ocr["renders"].clear()
    with caplog.at_level(logging.WARNING):
        res = pdf_mod.extract_pdf(_pdf(tmp_path, [PdfImagePage("x")], mediabox=(14400, 14400)))
    assert fake_ocr["renders"] == []
    assert any("pdf_ocr_page_too_large" in r.message for r in caplog.records)
    assert res.ocr_pages_skipped == 0  # can never succeed: not "skipped, try later"


def test_pdf_ocr_stamped_scan_is_ocrd(pdf_mod, fake_ocr, tmp_path):
    stamp = "Scanned with CamScanner"
    res = pdf_mod.extract_pdf(_pdf(tmp_path, [PdfImagePage("body", stamp=stamp)]))
    assert len(fake_ocr["renders"]) == 1
    texts = [e.text for e in res.elements]
    assert texts[0] == stamp and "Scanned words" in texts[1]
    assert fake_ocr["ocr"][0]["min_conf"] == 60


def test_pdf_ocr_keeps_exact_text_layer(pdf_mod, fake_ocr, tmp_path):
    layer = "Quarterly results: revenue up 12 percent"
    fake_ocr["lines"] = [layer, "Quarterly resu1ts garbled"]
    res = pdf_mod.extract_pdf(_pdf(tmp_path, [PdfImagePage("bg", stamp=layer)]))
    joined = "\n".join(e.text for e in res.elements)
    assert joined.count(layer) == 1  # the exact OCR line is not added twice
    assert "Quarterly resu1ts garbled" in joined
    assert res.elements[0].text == layer


def test_pdf_ocr_no_text_layer_keeps_low_confidence_words(pdf_mod, fake_ocr, tmp_path):
    pdf_mod.extract_pdf(_pdf(tmp_path, [PdfImagePage("scan")]))
    assert fake_ocr["ocr"][0]["min_conf"] == 0


def test_pdf_form_xobject_text_kept(pdf_mod, fake_ocr, tmp_path):
    res = pdf_mod.extract_pdf(_pdf(tmp_path, [PdfFormPage("Contract terms inside a form XObject")]))
    assert [(e.kind, e.page) for e in res.elements] == [("paragraph", 1)]
    assert "Contract terms inside a form XObject" in res.elements[0].text
    assert fake_ocr["renders"] == []


def test_pdf_skipped_count_includes_failures_not_too_large(
    pdf_mod, fake_ocr, tmp_path, monkeypatch
):
    monkeypatch.setenv("EXTRACTOR_OCR_MAX_PAGES", "2")
    fake_ocr["raise_on"] = {2}
    # page 1 ok, page 2 fails, page 3 is over the cap
    res = pdf_mod.extract_pdf(
        _pdf(tmp_path, [PdfImagePage("a"), PdfImagePage("b"), PdfImagePage("c")])
    )
    assert res.ocr_pages == 1 and res.ocr_pages_skipped == 2
    # a too-large page adds nothing
    res2 = pdf_mod.extract_pdf(_pdf(tmp_path, [PdfImagePage("x")], mediabox=(14400, 14400)))
    assert res2.ocr_pages_skipped == 0


def test_pdf_sparse_text_page_without_image_not_ocrd(pdf_mod, fake_ocr, tmp_path):
    long = "A sentence with plenty of characters on this page. " * 6
    pdf_mod.extract_pdf(
        _pdf(
            tmp_path, ["real text on page one", "hi", PdfImagePage("logo", cover=0.05, stamp=long)]
        )
    )
    assert fake_ocr["renders"] == []


def test_pdf_ocr_render_size_bounded(pdf_mod, fake_ocr, tmp_path):
    cases = [
        ([PdfImagePage("a")], {}),
        ([PdfImagePage("a")], {"mediabox": (3000, 3000)}),
        ([PdfImagePage("a", page_extra="/UserUnit 75000")], {}),
        ([PdfImagePage("a", page_extra="/Rotate 90")], {}),
    ]
    for pages, kw in cases:
        pdf_mod.extract_pdf(_pdf(tmp_path, pages, **kw))
        assert fake_ocr["renders"][-1]["size"] <= 6000


def test_pdf_ocr_time_budget(pdf_mod, fake_ocr, tmp_path, monkeypatch, caplog):
    clock = {"now": 0.0}
    import pdf2image

    inner = pdf2image.convert_from_path

    def advancing(path, **kw):
        clock["now"] += 200.0
        return inner(path, **kw)

    monkeypatch.setattr(pdf2image, "convert_from_path", advancing)
    monkeypatch.setattr(pdf_mod.time, "monotonic", lambda: clock["now"])
    path = _pdf(tmp_path, [PdfImagePage("a"), PdfImagePage("b"), PdfImagePage("c")])
    with caplog.at_level(logging.WARNING):
        res = pdf_mod.extract_pdf(path)
    assert len(fake_ocr["renders"]) == 2 and res.ocr_pages_skipped == 1
    assert sum("pdf_ocr_time_budget" in r.message for r in caplog.records) == 1
    fake_ocr["renders"].clear()
    clock["now"] = 0.0
    with config.extractor_ocr_time_budget(60.0):
        res = pdf_mod.extract_pdf(path)
    assert len(fake_ocr["renders"]) == 1
    assert config.get_extractor_ocr_time_budget_s() == 300.0  # restored


def test_ocr_budget_restored_after_exception():
    with pytest.raises(RuntimeError):
        with config.extractor_ocr_time_budget(5.0):
            assert config.get_extractor_ocr_time_budget_s() == 5.0
            raise RuntimeError
    assert config.get_extractor_ocr_time_budget_s() == 300.0


def _run_clean(code: str):
    """Run ``code`` in a fresh interpreter (the extractor registry is process-global)."""
    import pathlib

    root = str(pathlib.Path(__file__).resolve().parents[1])
    return subprocess.run(
        [sys.executable, "-c", f"import sys; sys.path.insert(0, {root!r})\n" + code],
        capture_output=True,
        text=True,
        cwd=root,
    )


def test_pdf_extractor_does_not_register_image_extractors():
    """With OCR off the image extractors stay unregistered, and a missing pytesseract
    must not drop the PDF extractor (the lazy-import rule)."""
    require_module("pdfminer")
    out = _run_clean(
        "import os\n"
        "os.environ['EXTRACTOR_OCR_ENABLED']='false'\n"
        "import config\n"
        "ex = config.get_extractors()\n"
        "assert '.pdf' in ex and '.jpg' not in ex and '.png' not in ex, sorted(ex)\n"
        "assert 'adapters.ocr_extractor' not in sys.modules\n"
    )
    assert out.returncode == 0, out.stderr[-800:]
    out = _run_clean(
        "sys.modules['pytesseract'] = None\n"
        "import config\n"
        "ex = config.get_extractors()\n"
        "assert '.pdf' in ex, sorted(ex)\n"
    )
    assert out.returncode == 0, out.stderr[-800:]


# --- real binaries -------------------------------------------------------------------


def _require_ocr_binaries():
    import os

    if shutil.which("tesseract") and shutil.which("pdftoppm"):
        return
    if os.environ.get("GITHUB_ACTIONS") == "true":
        pytest.fail("tesseract and pdftoppm must be installed in CI")
    pytest.skip("tesseract / pdftoppm not installed")


def test_pdf_real_mixed_scan(pdf_mod, tmp_path):
    _require_ocr_binaries()
    res = pdf_mod.extract_pdf(
        _pdf(tmp_path, ["Alpha contract terms", PdfImagePage("Sports day Friday"), "Gamma"])
    )
    page2 = " ".join(e.text for e in res.elements if e.page == 2).lower()
    assert "sports" in page2 and "friday" in page2
    assert {e.page for e in res.elements} == {1, 2, 3}


def test_pdf_real_degraded_scan_still_yields_text(pdf_mod, tmp_path):
    _require_ocr_binaries()
    res = pdf_mod.extract_pdf(
        _pdf(tmp_path, [PdfImagePage("Invoice total forty five euros", degrade=True)])
    )
    text = " ".join(e.text for e in res.elements).lower()
    hits = sum(w in text for w in ("invoice", "total", "forty", "five", "euros"))
    assert hits >= 3, text


def test_clean_pdf_text():
    # VERIFY-PLAN LUM-972: planned under test_document_elements; clean_pdf_text moved to
    # the adapter (arbitration R1), so the test lives with it.
    require_module("pdfminer")
    from adapters.pdf_extractor import clean_pdf_text

    assert clean_pdf_text("ﬁle ﬂow") == "file flow"
    assert clean_pdf_text("infor-\nmation") == "information"
    assert clean_pdf_text("Anti-\nVirus") == "Anti-\nVirus"  # uppercase continuation kept
    assert clean_pdf_text("• item") == "- item"
    assert clean_pdf_text("soft­hyphen") == "softhyphen"
    assert clean_pdf_text("a    b") == "a b"
