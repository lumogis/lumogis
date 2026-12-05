# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Builders for DOCX and PDF test documents (LUM-972). No binary files are committed.

* ``make_docx`` — python-docx.
* ``make_pdf`` — a minimal hand-written PDF 1.4 (no PDF writer is installed):
  text pages (Helvetica), image pages (a Pillow-rendered JPEG XObject, optionally
  with a text layer) and Form XObject pages.
* ``require_module`` — ``importorskip`` locally, a hard failure under
  ``GITHUB_ACTIONS`` so the CI lane cannot skip silently.
"""

from __future__ import annotations

import io
import math
import os
from dataclasses import dataclass

import pytest


def require_module(name: str):
    """Import ``name`` or skip locally; fail (not skip) in GitHub Actions."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        try:
            return __import__(name)
        except ImportError:
            pytest.fail(f"{name} must be installed in CI (requirements.txt + requirements-dev.txt)")
    return pytest.importorskip(name)


@dataclass
class PdfImagePage:
    """A page that is one picture of ``text`` (no text layer unless ``stamp``)."""

    text: str
    cover: float = 1.0  # fraction of the page area the picture covers
    stamp: str | None = None  # a text layer on top of the picture
    degrade: bool = False  # low contrast, small type, blur (a fax-quality scan)
    page_extra: str = ""  # extra entries for the page dictionary (/Rotate 90, /UserUnit 75000)


@dataclass
class PdfFormPage:
    """A page whose only content is ``/Fm0 Do``; the text lives in a Form XObject."""

    text: str


def _pdf_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _text_ops(text: str, x: int = 50, y: int = 780, size: int = 12) -> str:
    lines = text.split("\n")
    ops = [f"BT /F1 {size} Tf {size + 2} TL {x} {y} Td"]
    for i, ln in enumerate(lines):
        if i:
            ops.append("T*")
        ops.append(f"({_pdf_escape(ln)}) Tj")
    ops.append("ET")
    return "\n".join(ops)


def _render_text_image(text: str, *, degrade: bool) -> bytes:
    from PIL import Image
    from PIL import ImageDraw
    from PIL import ImageFilter
    from PIL import ImageFont

    width, height = 1654, 2339  # A4 at 200 DPI
    img = Image.new("L", (width, height), 255 if not degrade else 235)
    draw = ImageDraw.Draw(img)
    size = 70 if not degrade else 34
    try:
        font = ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow: no size argument
        font = ImageFont.load_default()
    ink = 0 if not degrade else 150
    y = 200
    for raw in text.split("\n"):
        line = ""
        for word in raw.split(" "):
            trial = (line + " " + word).strip()
            if draw.textlength(trial, font=font) > width - 200 and line:
                draw.text((100, y), line, fill=ink, font=font)
                y += int(size * 1.4)
                line = word
            else:
                line = trial
        draw.text((100, y), line, fill=ink, font=font)
        y += int(size * 1.4)
    if degrade:
        img = img.filter(ImageFilter.GaussianBlur(1.2))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=70 if degrade else 90)
    return buf.getvalue()


def make_pdf(
    path,
    pages: list,
    *,
    mediabox: tuple[int, int] = (595, 842),
) -> None:
    """Write a PDF with one page per item: ``str``, ``PdfImagePage`` or ``PdfFormPage``."""
    objs: dict[int, bytes] = {}
    font_id = 3
    objs[font_id] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    next_id = 4
    page_ids: list[int] = []
    w, h = mediabox

    def add(body: bytes) -> int:
        nonlocal next_id
        oid = next_id
        next_id += 1
        objs[oid] = body
        return oid

    def stream(data: bytes, extra: str = "") -> bytes:
        return f"<< /Length {len(data)} {extra}>>\nstream\n".encode() + data + b"\nendstream"

    for item in pages:
        extra_page = ""
        if isinstance(item, PdfFormPage):
            form = add(
                stream(
                    _text_ops(item.text).encode("latin-1", "replace"),
                    f"/Type /XObject /Subtype /Form /BBox [0 0 {w} {h}] "
                    f"/Resources << /Font << /F1 {font_id} 0 R >> >> ",
                )
            )
            content = add(stream(b"/Fm0 Do"))
            res = f"<< /XObject << /Fm0 {form} 0 R >> /Font << /F1 {font_id} 0 R >> >>"
        elif isinstance(item, PdfImagePage):
            jpeg = _render_text_image(item.text, degrade=item.degrade)
            img = add(
                stream(
                    jpeg,
                    "/Type /XObject /Subtype /Image /Width 1654 /Height 2339 "
                    "/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /DCTDecode ",
                )
            )
            scale = math.sqrt(max(min(item.cover, 1.0), 0.0001))
            iw, ih = w * scale, h * scale
            ops = f"q {iw:.2f} 0 0 {ih:.2f} 0 0 cm /Im0 Do Q\n"
            if item.stamp:
                ops += _text_ops(item.stamp, y=40)
            content = add(stream(ops.encode("latin-1", "replace")))
            res = f"<< /XObject << /Im0 {img} 0 R >> /Font << /F1 {font_id} 0 R >> >>"
            extra_page = item.page_extra
        else:
            content = add(stream(_text_ops(str(item)).encode("latin-1", "replace")))
            res = f"<< /Font << /F1 {font_id} 0 R >> >>"
        page = add(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w} {h}] "
                f"/Resources {res} /Contents {content} 0 R {extra_page} >>"
            ).encode()
        )
        page_ids.append(page)

    kids = " ".join(f"{p} 0 R" for p in page_ids)
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[2] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode()

    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for oid in sorted(objs):
        offsets[oid] = len(out)
        out += f"{oid} 0 obj\n".encode() + objs[oid] + b"\nendobj\n"
    xref_at = len(out)
    n = max(objs) + 1
    out += f"xref\n0 {n}\n".encode()
    out += b"0000000000 65535 f \n"
    for oid in range(1, n):
        out += f"{offsets[oid]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {n} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n".encode()
    with open(path, "wb") as fh:
        fh.write(bytes(out))


def make_docx(path, *, with_rendered_page_break: bool = True) -> None:
    """School-term document: Title, headings, a 4x3 table with a merged cell, a list,
    a header and a footer. With ``with_rendered_page_break`` Word's last-layout page
    break sits at the start of the "Notes" heading, so "Notes" and what follows is page 2.
    """
    require_module("docx")
    from docx import Document
    from docx.oxml import OxmlElement

    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "HEADER-SECRET-TEXT"
    doc.sections[0].footer.paragraphs[0].text = "FOOTER-SECRET-TEXT"
    doc.add_heading("School term", level=0)  # style "Title"
    doc.add_heading("Events", level=1)
    doc.add_paragraph("Term dates and events for the school year.")
    table = doc.add_table(rows=4, cols=3)
    data = [
        ("Event", "Date", "Place"),
        ("Sports day", "Friday 14 June 2026", "Field B"),
        ("Parents evening", "Tuesday 18 June 2026", "Main hall"),
    ]
    for r, row in enumerate(data):
        for c, val in enumerate(row):
            table.cell(r, c).text = val
    merged = table.cell(3, 1).merge(table.cell(3, 2))
    merged.text = "Summer fair"
    table.cell(3, 0).text = "Closing"
    notes = doc.add_heading("Notes", level=2)
    if with_rendered_page_break:
        notes.runs[0]._r.insert(0, OxmlElement("w:lastRenderedPageBreak"))
    for item in ("Bring a water bottle", "Wear sports kit", "Sun cream"):
        doc.add_paragraph(item, style="List Bullet")
    doc.save(str(path))
