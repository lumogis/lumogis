# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""OCR extractor for image files (.jpg, .png, .webp) via pytesseract.

``ocr_image_lines`` is the one OCR helper: the PDF extractor uses it for scanned
pages too (LUM-972), so the two paths no longer diverge.
"""

import logging

import pytesseract
from models.ingest import DocElement
from models.ingest import ExtractResult
from services.image_prepare import ocr_copy

from config import extractor

_log = logging.getLogger(__name__)

# Words below this confidence are noise for an image file (unchanged: 0.6 * 100).
_MIN_CONFIDENCE = 60


def ocr_image_lines(
    img, *, min_conf: int = _MIN_CONFIDENCE, timeout: int | None = None
) -> list[str]:
    """OCR ``img`` and return its lines, with ``""`` between paragraphs.

    Words with ``conf >= min_conf`` are kept (tesseract's ``-1`` non-word boxes are
    always dropped), grouped by ``(block, paragraph, line)`` in order and joined
    with spaces. ``min_conf=0`` keeps every recognised word, as ``image_to_string``
    does.
    """
    kwargs = {"output_type": pytesseract.Output.DICT}
    if timeout is not None:
        kwargs["timeout"] = timeout
    data = pytesseract.image_to_data(img, **kwargs)
    lines: list[str] = []
    current: list[str] = []
    current_key: tuple | None = None
    current_par: tuple | None = None
    n = len(data.get("text", []))
    for i in range(n):
        word = data["text"][i]
        try:
            conf = float(data["conf"][i])
        except (ValueError, TypeError, KeyError, IndexError):
            continue
        if conf < 0 or conf < min_conf or not str(word).strip():
            continue
        key = (
            data.get("block_num", [0] * n)[i],
            data.get("par_num", [0] * n)[i],
            data.get("line_num", [0] * n)[i],
        )
        par = key[:2]
        if key != current_key:
            if current:
                lines.append(" ".join(current))
                current = []
            if current_par is not None and par != current_par and lines and lines[-1] != "":
                lines.append("")
            current_key = key
            current_par = par
        current.append(str(word).strip())
    if current:
        lines.append(" ".join(current))
    return lines


def group_paragraphs(lines: list[str]) -> list[str]:
    """Join ``ocr_image_lines`` output into paragraphs (``""`` separates them).

    Shared with ``pdf_extractor`` (one copy; VERIFY-PLAN LUM-972).
    """
    out: list[str] = []
    cur: list[str] = []
    for ln in lines:
        if ln == "":
            if cur:
                out.append("\n".join(cur))
                cur = []
        else:
            cur.append(ln)
    if cur:
        out.append("\n".join(cur))
    return out


@extractor(".jpg", ".jpeg", ".png", ".webp")
def extract_ocr(path: str) -> ExtractResult:
    # LUM-1017: through image_prepare.ocr_copy so EXIF orientation is fixed. No downscale
    # here: Library OCR keeps full resolution (the chat read caps the long edge instead).
    # LUM-1053: image_prepare.oriented() enforces the 40 MP cap and the format allowlist
    # before decoding; an ImageTooLarge or UnsupportedImage takes the caller's failure route.
    lines = ocr_image_lines(ocr_copy(path, long_edge=None))
    paragraphs = group_paragraphs(lines)
    if not paragraphs:
        _log.debug("No confident text found in %s, skipping", path)
        # The image WAS read by OCR; nothing in it was confident enough to keep.
        return ExtractResult(elements=[], ocr_pages=1)
    return ExtractResult(
        elements=[DocElement(kind="paragraph", text=p) for p in paragraphs],
        ocr_pages=1,
    )
