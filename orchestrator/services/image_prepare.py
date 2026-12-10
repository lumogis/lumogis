# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Turn a photo into a safe, upright image (LUM-1017).

* ``sniff_image`` identifies a photo **by content** (never by its name) and refuses a
  pixel bomb from the header alone.
* ``oriented`` reads frame 0, applies the EXIF orientation and normalises the colour mode.
  It is the one place Core decodes an image file, so it refuses an oversized or disallowed one
  from the header, before decoding (LUM-1053).
* ``model_copy`` is the copy that may go to a model: resized (never enlarged), re-encoded,
  and built from raw pixels so no metadata block (EXIF GPS, camera, ICC, PNG text) survives.
* ``ocr_copy`` is the one image both the Library OCR extractor and the chat read give to
  Tesseract, so both OCR the same pixels.

LUM-92 (capture) will reuse this module.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from PIL import ImageOps
from PIL import UnidentifiedImageError
from services.image_constants import MAX_IMAGE_PART_BYTES

# ``MPO`` is a JPEG with a multi-picture header (depth maps, HDR gain maps on recent phones);
# it is stored as ``.jpg`` and only its first frame is ever read.
ALLOWED_FORMATS = {"JPEG": ".jpg", "MPO": ".jpg", "PNG": ".png", "WEBP": ".webp"}
MIME_FOR = {
    "JPEG": "image/jpeg",
    "MPO": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
}
# Pillow's *open* IDs for ``ALLOWED_FORMATS``; keep the two in step when adding a format.
# MPO has no open ID of its own: the JPEG opener returns it as ``format == "MPO"``. Listing
# "MPO" here makes ``Image.open`` raise ``KeyError`` for every file that is not a JPEG.
_OPEN_FORMATS = ("JPEG", "PNG", "WEBP")
MAX_IMAGE_PIXELS = 40_000_000
# MAX_IMAGE_PART_BYTES (the encoded copy's ceiling) lives in ``image_constants``, shared with
# the LLM adapters.
# Long edge of the image Tesseract sees (phone photos are 4000+ px; OCR gains nothing there).
OCR_LONG_EDGE: int | None = 2500

_JPEG_QUALITIES = (85, 70, 55)


class UnsupportedImage(Exception):
    """Not a JPEG, PNG or WebP photo (HEIC, GIF, text bytes, a corrupt header...)."""


class ImageTooLarge(Exception):
    """Over the pixel cap, or no encoding of it fits the per-image byte ceiling."""


@dataclass(frozen=True)
class ImageInfo:
    format: str
    width: int
    height: int


# These messages reach the Library row and the inbox quarantine reason: no paths in them.
_NOT_AN_IMAGE = "not a readable JPEG, PNG or WebP image"
_TOO_LARGE_TO_OPEN = "image is too large to open safely"


def _check(img: Image.Image) -> ImageInfo:
    """The format and pixel-cap rule, from the header of an opened, not yet decoded, image."""
    fmt = img.format
    width, height = img.size
    if fmt not in ALLOWED_FORMATS:
        raise UnsupportedImage(_NOT_AN_IMAGE)
    if width * height > MAX_IMAGE_PIXELS:
        raise ImageTooLarge(
            f"image is {width} by {height} pixels, "
            f"over the {MAX_IMAGE_PIXELS / 1_000_000:g}-megapixel limit"
        )
    return ImageInfo(format=fmt, width=width, height=height)


def sniff_image(path: str | Path) -> ImageInfo:
    """Identify the photo from its header. ``Image.open`` without ``load()``."""
    try:
        with Image.open(path, formats=_OPEN_FORMATS) as img:
            return _check(img)
    except Image.DecompressionBombError as exc:
        raise ImageTooLarge(_TOO_LARGE_TO_OPEN) from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise UnsupportedImage(_NOT_AN_IMAGE) from exc


def _fresh(img: Image.Image) -> Image.Image:
    """A copy built from raw pixels: no ``info``, no ``format``, no metadata block."""
    return Image.frombytes(img.mode, img.size, img.tobytes())


def _open_for_decode(path: str | Path) -> Image.Image:
    """``Image.open`` for ``oriented``. A missing or unreadable file stays an ``OSError``.

    Only the open is guarded, so a decode error later is never relabelled.
    """
    try:
        return Image.open(path, formats=_OPEN_FORMATS)
    except Image.DecompressionBombError as exc:
        raise ImageTooLarge(_TOO_LARGE_TO_OPEN) from exc
    except UnidentifiedImageError as exc:
        raise UnsupportedImage(_NOT_AN_IMAGE) from exc


def oriented(path: str | Path) -> Image.Image:
    """Frame 0, upright, as ``RGB`` (or ``RGBA`` when there is alpha). Metadata-free.

    Raises ``UnsupportedImage`` or ``ImageTooLarge`` from the header, before any decode, so
    no caller has to call ``sniff_image`` first. Never iterates frames: MPO, animated WebP
    and APNG decode one frame.

    Memory: the peak is about 4.8 times the RGB buffer, so about 570 MB for one image at the
    40 MP cap (Pillow 13.0.0, measured 2026-12-07, LUM-1053). Making fewer full-size copies
    would need the ADR 291 metadata strip proved again.
    """
    with _open_for_decode(path) as opened:
        _check(opened)
        opened.seek(0)
        opened.load()
        upright = ImageOps.exif_transpose(opened)
        mode = upright.mode
        if mode in ("I;16", "I;16L", "I;16B", "I;16N", "I"):
            # 16-bit grey: scale down to 8 bits first, so it is never clipped to white.
            upright = upright.convert("I").point(lambda v: v * (1 / 256)).convert("L")
            mode = "L"
        has_alpha = (
            mode in ("RGBA", "LA", "PA", "RGBa", "La")
            or (mode == "P" and "transparency" in upright.info)
            or (mode in ("L", "RGB") and "transparency" in upright.info)
        )
        target = "RGBA" if has_alpha else "RGB"
        if upright.mode != target:
            upright = upright.convert(target)
        return _fresh(upright)


def _downscaled(img: Image.Image, long_edge: int | None) -> Image.Image:
    if not long_edge:
        return img
    longest = max(img.size)
    if longest <= long_edge:
        return img
    scale = long_edge / longest
    size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
    return img.resize(size, Image.Resampling.LANCZOS)


def _on_white(img: Image.Image) -> Image.Image:
    if img.mode != "RGBA":
        return img
    flat = Image.new("RGB", img.size, (255, 255, 255))
    flat.paste(img, (0, 0), img.getchannel("A"))
    return flat


def _encode_jpeg(img: Image.Image, quality: int) -> bytes:
    buf = io.BytesIO()
    _on_white(img).save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def model_copy(path: str | Path, *, long_edge: int) -> tuple[str, bytes]:
    """The copy that may go to a model: ``(mime, bytes)`` with no metadata at all.

    JPEG q=85, or PNG when there is alpha; downscaled only. The bytes are at most
    ``MAX_IMAGE_PART_BYTES``: over it, a PNG is flattened on white and re-encoded as JPEG,
    then JPEG quality steps down (85, 70, 55). Still over: ``ImageTooLarge`` (the caller
    skips that image; its text stays in context).
    """
    img = _downscaled(oriented(path), long_edge)
    if img.mode == "RGBA":
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        if buf.tell() <= MAX_IMAGE_PART_BYTES:
            return "image/png", buf.getvalue()
    for quality in _JPEG_QUALITIES:
        data = _encode_jpeg(img, quality)
        if len(data) <= MAX_IMAGE_PART_BYTES:
            return "image/jpeg", data
    raise ImageTooLarge("no encoding fits the per-image byte ceiling")


def ocr_copy(path: str | Path, *, long_edge: int | None = OCR_LONG_EDGE) -> Image.Image:
    """The image Tesseract reads: upright, flattened on white, long edge capped.

    Used by both the Library OCR extractor and the chat read. A fresh image carries no
    Pillow ``format`` label (pytesseract refuses labels it does not know, such as MPO).
    """
    return _fresh(_on_white(_downscaled(oriented(path), long_edge)))
