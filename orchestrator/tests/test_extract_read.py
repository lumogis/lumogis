# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — ``extract_read.read_text``: a stored file to text, never raising."""

from __future__ import annotations

from pathlib import Path

import pytest
from models.ingest import DocElement
from models.ingest import ExtractResult

import config
from services import extract_read


def test_read_text_when_txt_then_text_with_no_ocr(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("Dear Alice,\n\nThe warranty runs to 2028.", encoding="utf-8")
    out = extract_read.read_text(str(f), ".txt", ocr_time_budget_s=60.0)
    assert out.error is None
    assert out.ocr_used is False
    assert out.ocr_pages == 0
    assert "warranty runs to 2028" in (out.text or "")


def test_read_text_when_suffix_unknown_then_no_extractor(tmp_path: Path) -> None:
    f = tmp_path / "a.zzz"
    f.write_bytes(b"x")
    out = extract_read.read_text(str(f), ".zzz", ocr_time_budget_s=60.0)
    assert out.error == "no_extractor"
    assert out.text is None


def test_read_text_when_extractor_raises_then_extract_failed_and_does_not_raise(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def boom(path):
        raise RuntimeError("corrupt")

    monkeypatch.setattr(config, "get_extractors", lambda: {".pdf": boom})
    out = extract_read.read_text(str(tmp_path / "x.pdf"), ".pdf", ocr_time_budget_s=60.0)
    assert out.error == "extract_failed"
    assert out.text is None


def test_read_text_when_extractor_returns_nothing_then_no_error_and_no_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The real OCR extractor returns an empty ExtractResult (ocr_pages=1) for a photo with
    # no confident text; it does not raise. That is "the file opened, nothing in it".
    monkeypatch.setattr(
        config,
        "get_extractors",
        lambda: {".png": lambda p: ExtractResult(elements=[], ocr_pages=1)},
    )
    out = extract_read.read_text(str(tmp_path / "x.png"), ".png", ocr_time_budget_s=60.0)
    assert out.error is None
    assert out.text is None
    assert out.ocr_used is True


def test_read_text_when_ocr_partial_then_counts_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        config,
        "get_extractors",
        lambda: {
            ".pdf": lambda p: ExtractResult(
                elements=[DocElement(kind="paragraph", text="page one")],
                ocr_pages=1,
                ocr_pages_skipped=2,
            )
        },
    )
    out = extract_read.read_text(str(tmp_path / "s.pdf"), ".pdf", ocr_time_budget_s=60.0)
    assert (out.text, out.ocr_used, out.ocr_pages, out.ocr_pages_skipped) == (
        "page one",
        True,
        1,
        2,
    )


def test_read_text_enters_budget_and_page_cap_around_the_extractor_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("EXTRACTOR_OCR_MAX_PAGES", "100")
    seen: list[tuple[float, int]] = []

    def ex(path):
        seen.append(
            (config.get_extractor_ocr_time_budget_s(), config.get_extractor_ocr_max_pages())
        )
        return "text"

    monkeypatch.setattr(config, "get_extractors", lambda: {".pdf": ex})
    extract_read.read_text(
        str(tmp_path / "s.pdf"), ".pdf", ocr_time_budget_s=120.0, ocr_max_pages=3
    )
    extract_read.read_text(str(tmp_path / "s.pdf"), ".pdf", ocr_time_budget_s=120.0)
    assert seen == [(120.0, 3), (120.0, 100)]
    # and both are scoped to the call
    assert config.get_extractor_ocr_time_budget_s() == 300.0
    assert config.get_extractor_ocr_max_pages() == 100


def test_read_text_when_page_cap_zero_then_extractor_sees_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[int] = []

    def ex(path):
        seen.append(config.get_extractor_ocr_max_pages())
        return "t"

    monkeypatch.setattr(config, "get_extractors", lambda: {".pdf": ex})
    extract_read.read_text(str(tmp_path / "s.pdf"), ".pdf", ocr_time_budget_s=1.0, ocr_max_pages=0)
    assert seen == [0]


def test_extractor_ocr_page_cap_when_lower_than_env_then_cap_wins_else_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EXTRACTOR_OCR_MAX_PAGES", "10")
    assert config.get_extractor_ocr_max_pages() == 10
    with config.extractor_ocr_page_cap(2):
        assert config.get_extractor_ocr_max_pages() == 2
    with config.extractor_ocr_page_cap(50):
        assert config.get_extractor_ocr_max_pages() == 10
    assert config.get_extractor_ocr_max_pages() == 10


def test_chat_attachment_env_getters_when_set_then_clamped(monkeypatch: pytest.MonkeyPatch) -> None:
    assert config.get_chat_attachment_max_image_bytes() == 20 * 1024 * 1024
    assert config.get_chat_attachment_ocr_max_pages() == 20
    monkeypatch.setenv("LUMOGIS_CHAT_ATTACHMENT_MAX_IMAGE_MB", "500")
    monkeypatch.setenv("LUMOGIS_CHAT_ATTACHMENT_OCR_MAX_PAGES", "9999")
    assert config.get_chat_attachment_max_image_bytes() == 100 * 1024 * 1024
    assert config.get_chat_attachment_ocr_max_pages() == 500
    monkeypatch.setenv("LUMOGIS_CHAT_ATTACHMENT_MAX_IMAGE_MB", "0")
    monkeypatch.setenv("LUMOGIS_CHAT_ATTACHMENT_OCR_MAX_PAGES", "0")
    assert config.get_chat_attachment_max_image_bytes() == 1024 * 1024
    assert config.get_chat_attachment_ocr_max_pages() == 0
