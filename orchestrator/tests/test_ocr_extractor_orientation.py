# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — the image OCR extractor reads a phone photo upright, and reads ``.webp``.

Nothing before LUM-1017 applied the EXIF orientation, so a phone photo stored sideways was
OCR'd sideways. ``extract_ocr`` now gets its image from ``image_prepare.ocr_copy``.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from PIL import Image
from PIL import ImageDraw
from PIL import ImageFont
from tests.helpers.document_fixtures import require_module

import config

_ORIENTATION = 0x0112


def _sideways_jpeg(path: Path, *, width: int, height: int) -> None:
    """A ``width`` x ``height`` stored image whose EXIF says "rotate 90° to view"."""
    exif = Image.Exif()
    exif[_ORIENTATION] = 6
    Image.new("RGB", (width, height), "white").save(path, format="JPEG", exif=exif)


def _letter_png(path: Path) -> None:
    img = Image.new("RGB", (900, 220), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=64)
    draw.text((30, 60), "Warranty valid until March", fill="black", font=font)
    img.save(path, format="PNG")


def _require_tesseract() -> None:
    import os

    if shutil.which("tesseract"):
        return
    if os.environ.get("GITHUB_ACTIONS") == "true":
        pytest.fail("tesseract must be installed in CI")
    pytest.skip("tesseract not installed")


def test_extractor_registry_when_ocr_enabled_then_webp_registered() -> None:
    require_module("pytesseract")
    assert ".webp" in config.get_extractors()


def test_extract_ocr_when_exif_sideways_then_tesseract_gets_the_upright_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    require_module("pytesseract")
    from adapters import ocr_extractor

    seen: list[tuple[int, int]] = []

    def fake_image_to_data(img, **kw):
        seen.append(img.size)
        return {"text": [], "conf": []}

    monkeypatch.setattr(ocr_extractor.pytesseract, "image_to_data", fake_image_to_data)
    p = tmp_path / "side.jpg"
    _sideways_jpeg(p, width=600, height=200)
    ocr_extractor.extract_ocr(str(p))
    assert seen == [(200, 600)]


def test_extract_ocr_when_photo_is_huge_then_library_ocr_keeps_full_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    require_module("pytesseract")
    from adapters import ocr_extractor

    from services import image_prepare

    seen: list[tuple[int, int]] = []
    monkeypatch.setattr(
        ocr_extractor.pytesseract,
        "image_to_data",
        lambda img, **kw: (seen.append(img.size), {"text": [], "conf": []})[1],
    )
    p = tmp_path / "wide.png"
    Image.new("RGB", (4000, 1000), "white").save(p, format="PNG")
    ocr_extractor.extract_ocr(str(p))
    # Library OCR is not downscaled (a 300 dpi A4 scan keeps its resolution); only the
    # chat read caps the long edge at OCR_LONG_EDGE.
    assert max(seen[0]) == 4000
    assert image_prepare.ocr_copy(str(p)).size[0] == image_prepare.OCR_LONG_EDGE


def test_extract_ocr_when_png_over_pixel_cap_then_refused_without_decoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    require_module("pytesseract")
    from adapters import ocr_extractor

    from services import image_prepare

    p = tmp_path / "huge.png"
    Image.new("L", (10000, 5000)).save(p, format="PNG")  # before ``load`` is patched

    def decoded(self, *a, **k):
        raise AssertionError("decoded")

    monkeypatch.setattr(Image.Image, "load", decoded)
    ocr_calls: list[int] = []
    monkeypatch.setattr(
        ocr_extractor.pytesseract,
        "image_to_data",
        lambda img, **kw: (ocr_calls.append(1), {"text": [], "conf": []})[1],
    )
    with pytest.raises(image_prepare.ImageTooLarge):
        ocr_extractor.extract_ocr(str(p))
    assert ocr_calls == []


def test_extract_ocr_when_real_tesseract_and_rotated_jpeg_with_exif_then_text_found(
    tmp_path: Path,
) -> None:
    require_module("pytesseract")
    _require_tesseract()
    from adapters import ocr_extractor

    upright = tmp_path / "letter.png"
    _letter_png(upright)
    # A phone holds the sensor sideways: the stored pixels are the letter turned 90°
    # anticlockwise, and EXIF Orientation=6 says "turn it 90° clockwise to view it".
    # VERIFY-PLAN: updated to match implementation — the fixture used rotate(-90) (clockwise),
    # which a correct Orientation=6 transpose turns upside down; PIL's rotate(90) is anticlockwise.
    stored = Image.open(upright).rotate(90, expand=True)
    exif = Image.Exif()
    exif[_ORIENTATION] = 6
    p = tmp_path / "phone.jpg"
    stored.save(p, format="JPEG", exif=exif, quality=95)

    res = ocr_extractor.extract_ocr(str(p))
    text = " ".join(e.text for e in res.elements).lower()
    assert "warranty" in text and "march" in text


def test_extract_ocr_when_real_tesseract_and_transpose_disabled_then_text_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Proves the test above bites: without the orientation fix the same file reads as noise."""
    require_module("pytesseract")
    _require_tesseract()
    from adapters import ocr_extractor
    from PIL import ImageOps

    upright = tmp_path / "letter.png"
    _letter_png(upright)
    # VERIFY-PLAN: updated to match implementation — same anticlockwise fixture as above.
    stored = Image.open(upright).rotate(90, expand=True)
    exif = Image.Exif()
    exif[_ORIENTATION] = 6
    p = tmp_path / "phone.jpg"
    stored.save(p, format="JPEG", exif=exif, quality=95)

    monkeypatch.setattr(ImageOps, "exif_transpose", lambda im, **kw: im)
    res = ocr_extractor.extract_ocr(str(p))
    text = " ".join(e.text for e in res.elements).lower()
    assert not ("warranty" in text and "march" in text)
