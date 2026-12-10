# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — ``image_prepare``: sniff a photo, fix its orientation, make a safe model copy."""

from __future__ import annotations

import io
import random
from pathlib import Path

import pytest
from PIL import GifImagePlugin
from PIL import Image
from PIL import ImageStat

from services import image_prepare as ip

# EXIF tag 0x0112 = Orientation; 0x8825 = GPS IFD; 0x010F = Make.
_ORIENTATION = 0x0112


def _save(tmp_path: Path, name: str, img: Image.Image, fmt: str, **kw) -> Path:
    p = tmp_path / name
    img.save(p, format=fmt, **kw)
    return p


def _gps_exif(orientation: int | None = None) -> Image.Exif:
    exif = Image.Exif()
    exif[0x010F] = "SecretCameraMaker"
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (52.0, 31.0, 12.0)
    gps[3] = "E"
    gps[4] = (13.0, 24.0, 18.0)
    if orientation is not None:
        exif[_ORIENTATION] = orientation
    return exif


# ---- sniff ---------------------------------------------------------------------------


def test_sniff_image_when_jpeg_bytes_named_heic_then_format_jpeg(tmp_path: Path) -> None:
    p = _save(tmp_path, "IMG_1.heic", Image.new("RGB", (40, 30), "red"), "JPEG")
    info = ip.sniff_image(p)
    assert (info.format, info.width, info.height) == ("JPEG", 40, 30)
    assert ip.ALLOWED_FORMATS[info.format] == ".jpg"
    assert ip.MIME_FOR[info.format] == "image/jpeg"


def test_sniff_image_when_mpo_then_accepted_as_jpeg(tmp_path: Path) -> None:
    a, b = Image.new("RGB", (32, 24), "red"), Image.new("RGB", (32, 24), "blue")
    p = _save(tmp_path, "phone.jpg", a, "MPO", save_all=True, append_images=[b])
    info = ip.sniff_image(p)
    assert info.format == "MPO"
    assert ip.ALLOWED_FORMATS["MPO"] == ".jpg"
    assert ip.MIME_FOR["MPO"] == "image/jpeg"


def test_sniff_image_when_gif_then_unsupported(tmp_path: Path) -> None:
    p = _save(tmp_path, "a.gif", Image.new("P", (8, 8)), "GIF")
    with pytest.raises(ip.UnsupportedImage):
        ip.sniff_image(p)


def test_sniff_image_when_text_bytes_then_unsupported(tmp_path: Path) -> None:
    p = tmp_path / "a.jpg"
    p.write_text("this is not an image")
    with pytest.raises(ip.UnsupportedImage):
        ip.sniff_image(p)


def _spy_on_load(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count decodes. Install it AFTER the fixture is written: ``Image.save`` calls ``load``."""
    loads: list[int] = []
    orig = Image.Image.load

    def spy(self, *a, **k):
        loads.append(1)
        return orig(self, *a, **k)

    monkeypatch.setattr(Image.Image, "load", spy)
    return loads


def test_sniff_image_when_over_pixel_cap_then_image_too_large_without_decoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _save(tmp_path, "huge.png", Image.new("L", (10000, 5000)), "PNG")
    loads = _spy_on_load(monkeypatch)
    with pytest.raises(ip.ImageTooLarge):
        ip.sniff_image(p)
    assert loads == []


def test_sniff_image_when_pillow_bomb_guard_trips_then_image_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # More than twice Pillow's own MAX_IMAGE_PIXELS makes Image.open itself raise.
    p = _save(tmp_path, "a.png", Image.new("L", (100, 100)), "PNG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    with pytest.raises(ip.ImageTooLarge):
        ip.sniff_image(p)


# ---- oriented ------------------------------------------------------------------------


def test_oriented_when_exif_orientation_6_then_turned_upright(tmp_path: Path) -> None:
    img = Image.new("RGB", (60, 20), "white")
    p = _save(tmp_path, "side.jpg", img, "JPEG", exif=_gps_exif(orientation=6))
    out = ip.oriented(p)
    assert out.size == (20, 60)


def test_oriented_when_cmyk_then_rgb(tmp_path: Path) -> None:
    p = _save(tmp_path, "c.jpg", Image.new("CMYK", (16, 16), (0, 255, 255, 0)), "JPEG")
    out = ip.oriented(p)
    assert out.mode == "RGB"
    r, g, b = out.getpixel((2, 2))
    assert r > 200 and g < 80 and b < 80  # red, not inverted


def test_oriented_when_16_bit_grayscale_then_scaled_not_clipped(tmp_path: Path) -> None:
    ref = Image.new("L", (32, 32), 156)
    deep = Image.new("I;16", (32, 32), 156 * 256)
    p = _save(tmp_path, "g16.png", deep, "PNG")
    out = ip.oriented(p)
    assert out.mode == "RGB"
    assert abs(ImageStat.Stat(out.convert("L")).mean[0] - ImageStat.Stat(ref).mean[0]) <= 5


def test_oriented_when_over_pixel_cap_then_image_too_large_without_decoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _save(tmp_path, "huge.png", Image.new("L", (10000, 5000)), "PNG")
    loads = _spy_on_load(monkeypatch)
    with pytest.raises(ip.ImageTooLarge):
        ip.oriented(p)
    assert loads == []


@pytest.mark.parametrize(
    "decode",
    [
        pytest.param(lambda p: ip.ocr_copy(p, long_edge=None), id="library-ocr"),
        pytest.param(lambda p: ip.ocr_copy(p), id="chat-ocr"),
        pytest.param(lambda p: ip.model_copy(p, long_edge=1568), id="model-copy"),
    ],
)
def test_ocr_copy_and_model_copy_when_over_pixel_cap_then_image_too_large_without_decoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decode
) -> None:
    p = _save(tmp_path, "huge.png", Image.new("L", (10000, 5000)), "PNG")
    loads = _spy_on_load(monkeypatch)
    with pytest.raises(ip.ImageTooLarge):
        decode(p)
    assert loads == []


def test_oriented_when_at_pixel_cap_then_decoded_and_one_over_then_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ip, "MAX_IMAGE_PIXELS", 100)
    at_cap = _save(tmp_path, "at.png", Image.new("L", (10, 10)), "PNG")
    over = _save(tmp_path, "over.png", Image.new("L", (10, 11)), "PNG")
    assert ip.oriented(at_cap).size == (10, 10)
    with pytest.raises(ip.ImageTooLarge):
        ip.oriented(over)


def test_oriented_when_gif_named_png_then_unsupported(tmp_path: Path) -> None:
    p = _save(tmp_path, "a.png", Image.new("P", (8, 8)), "GIF")
    with pytest.raises(ip.UnsupportedImage):
        ip.oriented(p)


@pytest.mark.parametrize("read", [ip.sniff_image, ip.oriented], ids=["sniff", "oriented"])
def test_image_open_when_gif_then_the_gif_parser_never_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read
) -> None:
    # An upload must only reach the JPEG, PNG and WebP parsers (LUM-1053).
    p = _save(tmp_path, "a.png", Image.new("P", (8, 8)), "GIF")
    parsed: list[int] = []
    orig = GifImagePlugin.GifImageFile._open

    def spy(self):
        parsed.append(1)
        return orig(self)

    monkeypatch.setattr(GifImagePlugin.GifImageFile, "_open", spy)
    with pytest.raises(ip.UnsupportedImage):
        read(p)
    assert parsed == []


def test_oriented_when_pillow_bomb_guard_trips_then_image_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _save(tmp_path, "a.png", Image.new("L", (100, 100)), "PNG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    with pytest.raises(ip.ImageTooLarge):
        ip.oriented(p)


def test_oriented_when_file_missing_then_file_not_found_not_unsupported(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        ip.oriented(tmp_path / "gone.png")


def test_oriented_when_mpo_then_frame_zero_decoded(tmp_path: Path) -> None:
    a, b = Image.new("RGB", (32, 24), "red"), Image.new("RGB", (32, 24), "blue")
    p = _save(tmp_path, "phone.jpg", a, "MPO", save_all=True, append_images=[b])
    out = ip.oriented(p)
    assert (out.mode, out.size) == ("RGB", (32, 24))
    r, _, bl = out.getpixel((2, 2))
    assert r > 200 and bl < 60


def test_image_too_large_message_is_plain_and_survives_status_sanitiser(tmp_path: Path) -> None:
    from services.documents import _sanitize_error_message

    p = _save(tmp_path, "huge.png", Image.new("L", (10000, 5000)), "PNG")
    with pytest.raises(ip.ImageTooLarge) as caught:
        ip.oriented(p)
    assert str(caught.value) == "image is 10000 by 5000 pixels, over the 40-megapixel limit"
    # The batch queue stores ``repr(exc)``; the Library row must not collapse it.
    assert "40-megapixel limit" in _sanitize_error_message(repr(caught.value))


def test_oriented_when_animated_webp_then_frame_zero_only(tmp_path: Path) -> None:
    a, b = Image.new("RGB", (30, 20), (255, 0, 0)), Image.new("RGB", (30, 20), (0, 0, 255))
    p = _save(tmp_path, "anim.webp", a, "WEBP", save_all=True, append_images=[b], lossless=True)
    assert ip.sniff_image(p).format == "WEBP"
    out = ip.oriented(p)
    r, _, bl = out.getpixel((3, 3))
    assert r > 200 and bl < 60


def test_oriented_when_alpha_png_then_keeps_alpha(tmp_path: Path) -> None:
    p = _save(tmp_path, "a.png", Image.new("RGBA", (10, 10), (255, 0, 0, 100)), "PNG")
    assert ip.oriented(p).mode == "RGBA"


# ---- model_copy ----------------------------------------------------------------------


def test_model_copy_when_large_jpeg_with_gps_then_resized_and_metadata_free(
    tmp_path: Path,
) -> None:
    img = Image.effect_noise((4000, 3000), 60).convert("RGB")
    p = _save(tmp_path, "big.jpg", img, "JPEG", exif=_gps_exif(), quality=60)
    mime, data = ip.model_copy(p, long_edge=1568)
    assert mime == "image/jpeg"
    out = Image.open(io.BytesIO(data))
    assert max(out.size) == 1568
    assert out.format == "JPEG"
    assert len(out.getexif()) == 0
    assert "exif" not in out.info and "icc_profile" not in out.info
    assert b"SecretCameraMaker" not in data
    assert b"Exif" not in data[:64]


def test_model_copy_when_png_with_text_chunk_and_icc_then_metadata_free(tmp_path: Path) -> None:
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("Comment", "secret-comment-xyz")
    img = Image.new("RGBA", (50, 40), (10, 20, 30, 128))
    p = _save(tmp_path, "a.png", img, "PNG", pnginfo=info, icc_profile=b"\x00" * 64)
    mime, data = ip.model_copy(p, long_edge=1568)
    assert mime == "image/png"
    out = Image.open(io.BytesIO(data))
    assert out.mode == "RGBA"
    assert b"secret-comment-xyz" not in data
    assert "icc_profile" not in out.info
    assert not getattr(out, "text", {})


def test_model_copy_when_small_image_then_not_upscaled(tmp_path: Path) -> None:
    p = _save(tmp_path, "s.jpg", Image.new("RGB", (100, 50), "green"), "JPEG")
    _, data = ip.model_copy(p, long_edge=1568)
    assert Image.open(io.BytesIO(data)).size == (100, 50)


def test_model_copy_when_mpo_then_one_jpeg_frame(tmp_path: Path) -> None:
    a, b = Image.new("RGB", (64, 48), "red"), Image.new("RGB", (64, 48), "blue")
    p = _save(tmp_path, "phone.jpg", a, "MPO", save_all=True, append_images=[b])
    mime, data = ip.model_copy(p, long_edge=1568)
    out = Image.open(io.BytesIO(data))
    assert mime == "image/jpeg" and out.format == "JPEG"
    assert getattr(out, "n_frames", 1) == 1


def test_model_copy_when_noisy_png_over_ceiling_then_jpeg_under_ceiling(tmp_path: Path) -> None:
    rnd = random.Random(7)
    raw = bytes(rnd.getrandbits(8) for _ in range(1568 * 1000 * 3))
    img = Image.frombytes("RGB", (1568, 1000), raw)
    p = _save(tmp_path, "shot.png", img, "PNG")
    assert p.stat().st_size > ip.MAX_IMAGE_PART_BYTES  # the premise: a PNG that is too big
    mime, data = ip.model_copy(p, long_edge=1568)
    assert mime == "image/jpeg"
    assert len(data) <= ip.MAX_IMAGE_PART_BYTES
    assert Image.open(io.BytesIO(data)).format == "JPEG"


def test_model_copy_when_even_lowest_quality_over_ceiling_then_image_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ip, "MAX_IMAGE_PART_BYTES", 500)
    img = Image.effect_noise((300, 300), 80).convert("RGB")
    p = _save(tmp_path, "n.jpg", img, "JPEG")
    with pytest.raises(ip.ImageTooLarge):
        ip.model_copy(p, long_edge=1568)


def test_model_copy_when_file_missing_then_oserror(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        ip.model_copy(tmp_path / "gone.jpg", long_edge=1024)


# ---- ocr_copy ------------------------------------------------------------------------


def test_ocr_copy_when_exif_sideways_then_upright_and_has_no_format_label(tmp_path: Path) -> None:
    img = Image.new("RGB", (60, 20), "white")
    p = _save(tmp_path, "side.jpg", img, "JPEG", exif=_gps_exif(orientation=6))
    out = ip.ocr_copy(p)
    assert out.size == (20, 60)
    # pytesseract refuses a Pillow ``format`` it does not know (e.g. "MPO"); a fresh image has none.
    assert out.format is None


def test_ocr_copy_when_over_long_edge_then_downscaled_and_none_means_no_downscale(
    tmp_path: Path,
) -> None:
    p = _save(tmp_path, "w.png", Image.new("RGB", (3000, 1000), "white"), "PNG")
    assert ip.ocr_copy(p).size == (2500, 833)
    assert ip.ocr_copy(p, long_edge=None).size == (3000, 1000)


def test_ocr_copy_when_transparent_png_then_flattened_on_white(tmp_path: Path) -> None:
    p = _save(tmp_path, "t.png", Image.new("RGBA", (10, 10), (0, 0, 0, 0)), "PNG")
    out = ip.ocr_copy(p)
    assert out.mode == "RGB"
    assert out.getpixel((1, 1)) == (255, 255, 255)
