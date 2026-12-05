# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""PDF extractor: per-page text via pdfminer.six, per-page OCR for scanned pages (LUM-972).

One ``extract_pages`` pass, consumed as a generator: each page's layout is read,
judged, OCR'd when it is a candidate, turned into elements and dropped before the
next page is parsed.

Notes:
* PDF tables stay paragraphs (a layout model such as Docling is LUM-972 "Later").
* Text drawn from a Form XObject (PowerPoint/Keynote, many invoice generators) is
  kept: the layout tree is walked recursively into ``LTFigure`` children, and
  ``all_texts=True`` makes pdfminer group the characters of a figure into boxes.
* OCR adds to a page's text layer and never replaces it.
* ``pytesseract``, ``pdf2image`` and ``adapters.ocr_extractor`` are imported
  lazily inside the OCR branch. A module-level import of ``ocr_extractor`` would
  run its ``@extractor(".jpg", …)`` decorator even with OCR disabled, and would
  drop this extractor entirely when pytesseract is missing.
"""

import logging
import math
import re
import time

from models.ingest import DocElement
from models.ingest import ExtractResult
from pdfminer.high_level import extract_pages
from pdfminer.layout import LAParams
from pdfminer.layout import LTImage
from pdfminer.layout import LTTextContainer

import config
from config import extractor

_log = logging.getLogger(__name__)

# One hostile page must not hold the batch job (Pass 0 measures s/page << 60).
_OCR_PAGE_TIMEOUT_S = 60
# Longest side of a rendered page, in pixels (enforced by ``pdftoppm -scale-to``).
_OCR_MAX_SIDE_PX = 6000
_OCR_MIN_DPI = 50
# A page whose text layer is a stamp ("Scanned with CamScanner", "Page 3 of 12").
_OCR_MIN_CONF_MERGE = 60
_OCR_IMAGE_COVER = 0.6
_OCR_STAMP_MAX_CHARS = 200

_LIGATURES = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"}
_BULLET_RE = re.compile(r"(?m)^[ \t]*[•▪◦●][ \t]*")
_HYPHEN_BREAK_RE = re.compile(r"(\w)-\n([a-z])")


def clean_pdf_text(s: str) -> str:
    """Ligatures to ASCII, soft hyphens removed, ``word-\\nword`` joined, bullets to ``- ``.

    Idea credit: Unstructured ``cleaners/core.py`` (Apache-2.0, pinned ``0bf5f787``);
    no code copied.
    """
    for lig, rep in _LIGATURES.items():
        s = s.replace(lig, rep)
    s = s.replace("­", "")
    s = _HYPHEN_BREAK_RE.sub(r"\1\2", s)
    s = _BULLET_RE.sub("- ", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s


def _walk_layout(obj, texts: list[str], images: list[tuple]) -> None:
    """Collect text containers and image boxes, descending into ``LTFigure`` children."""
    for child in obj:
        if isinstance(child, LTTextContainer):
            texts.append(child.get_text())
        elif isinstance(child, LTImage):
            images.append(child.bbox)
        elif hasattr(child, "__iter__"):
            _walk_layout(child, texts, images)


def _image_cover(page_bbox, boxes: list[tuple]) -> float:
    px0, py0, px1, py1 = page_bbox
    area = max((px1 - px0) * (py1 - py0), 1e-6)
    total = 0.0
    for x0, y0, x1, y1 in boxes:
        w = min(x1, px1) - max(x0, px0)
        h = min(y1, py1) - max(y0, py0)
        if w > 0 and h > 0:
            total += w * h
    return min(total / area, 1.0)


def _norm(line: str) -> str:
    return " ".join(line.casefold().split())


def _ocr_group_paragraphs(lines: list[str]) -> list[str]:
    # Lazy: only reached inside the OCR branch, after _load_ocr imported the module.
    from adapters.ocr_extractor import group_paragraphs

    return group_paragraphs(lines)


def _load_ocr():
    """Return ``(convert_from_path, ocr_image_lines)`` or ``None`` when OCR is unavailable."""
    if not config.is_extractor_ocr_enabled():
        _log.debug("Scanned PDF page found but OCR disabled")
        return None
    try:
        import pytesseract  # noqa: F401
        from adapters.ocr_extractor import ocr_image_lines
        from pdf2image import convert_from_path
    except ImportError:
        _log.debug("pdf2image/pytesseract not available for OCR")
        return None
    return convert_from_path, ocr_image_lines


@extractor(".pdf")
def extract_pdf(path: str) -> ExtractResult:
    min_chars = config.get_extractor_ocr_min_page_chars()
    max_pages = config.get_extractor_ocr_max_pages()
    dpi = config.get_extractor_ocr_dpi()
    budget_s = config.get_extractor_ocr_time_budget_s()

    elements: list[DocElement] = []
    ocr_pages = 0
    skipped_cap = 0
    skipped_budget = 0
    skipped_failed = 0
    ocr_attempts = 0
    ocr_start: float | None = None
    ocr_tools = None
    ocr_tools_loaded = False

    for page_no, layout in enumerate(
        extract_pages(path, laparams=LAParams(all_texts=True)), start=1
    ):
        texts: list[str] = []
        image_boxes: list[tuple] = []
        _walk_layout(layout, texts, image_boxes)

        page_paras: list[str] = []
        for raw in texts:
            cleaned = clean_pdf_text(raw)
            for block in re.split(r"\n\s*\n", cleaned):
                block = "\n".join(ln.strip() for ln in block.strip().split("\n") if ln.strip())
                if block:
                    page_paras.append(block)
        chars = sum(len(p) for p in page_paras)

        cover = _image_cover(layout.bbox, image_boxes) if image_boxes else 0.0
        candidate = bool(image_boxes) and (
            chars < min_chars or (cover >= _OCR_IMAGE_COVER and chars < _OCR_STAMP_MAX_CHARS)
        )

        ocr_paras: list[str] = []
        if candidate:
            if not ocr_tools_loaded:
                ocr_tools = _load_ocr()
                ocr_tools_loaded = True
            if ocr_tools is not None:
                if ocr_attempts >= max_pages:
                    skipped_cap += 1
                elif ocr_start is not None and time.monotonic() - ocr_start > budget_s:
                    skipped_budget += 1
                else:
                    long_pt = max(float(layout.width), float(layout.height), 1.0)
                    long_px = long_pt * dpi / 72.0
                    dpi_eff = dpi
                    if long_px > _OCR_MAX_SIDE_PX:
                        dpi_eff = math.floor(_OCR_MAX_SIDE_PX * 72.0 / long_pt)
                    if dpi_eff < _OCR_MIN_DPI:
                        # Can never succeed, so it is not counted as "skipped, try later".
                        _log.warning("pdf_ocr_page_too_large path=%s page=%d", path, page_no)
                    else:
                        if ocr_start is None:
                            ocr_start = time.monotonic()
                        ocr_attempts += 1
                        convert_from_path, ocr_image_lines = ocr_tools
                        size = min(math.ceil(long_pt * dpi_eff / 72.0), _OCR_MAX_SIDE_PX)
                        imgs = []
                        try:
                            imgs = convert_from_path(
                                path,
                                dpi=dpi_eff,
                                first_page=page_no,
                                last_page=page_no,
                                size=size,
                                timeout=_OCR_PAGE_TIMEOUT_S,
                            )
                            if imgs:
                                lines = ocr_image_lines(
                                    imgs[0],
                                    min_conf=0 if chars == 0 else _OCR_MIN_CONF_MERGE,
                                    timeout=_OCR_PAGE_TIMEOUT_S,
                                )
                                ocr_paras = _ocr_group_paragraphs(lines)
                            ocr_pages += 1
                        except Exception as exc:  # noqa: BLE001 - one bad page must not fail the file
                            skipped_failed += 1
                            ocr_paras = []
                            _log.warning(
                                "pdf_ocr_page_failed path=%s page=%d err=%s",
                                path,
                                page_no,
                                type(exc).__name__,
                            )
                        finally:
                            for im in imgs or []:
                                try:
                                    im.close()
                                except Exception:  # noqa: BLE001
                                    pass

        for para in page_paras:
            elements.append(DocElement(kind="paragraph", text=para, page=page_no))
        if ocr_paras:
            if chars > 0:
                have = {_norm(ln) for para in page_paras for ln in para.split("\n")}
                for para in ocr_paras:
                    kept = [ln for ln in para.split("\n") if _norm(ln) not in have]
                    if kept:
                        elements.append(
                            DocElement(kind="paragraph", text="\n".join(kept), page=page_no)
                        )
            else:
                for para in ocr_paras:
                    elements.append(DocElement(kind="paragraph", text=para, page=page_no))

    if skipped_cap:
        _log.warning("pdf_ocr_page_cap path=%s skipped=%d", path, skipped_cap)
    if skipped_budget:
        _log.warning(
            "pdf_ocr_time_budget path=%s done=%d skipped=%d", path, ocr_pages, skipped_budget
        )
    return ExtractResult(
        elements=elements,
        ocr_pages=ocr_pages,
        ocr_pages_skipped=skipped_cap + skipped_budget + skipped_failed,
    )
