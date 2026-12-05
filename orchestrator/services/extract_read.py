# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A stored file to text through the extractor registry, never raising (LUM-1017).

The path-to-text part of ``email_attachment_ingest._extract_text``, lifted so the chat
attachment read and the email attachment ingest share one helper. It enters the OCR
time budget and page cap **itself**, around the extractor call: contextvars set by a
caller do not reach a ``ThreadPoolExecutor`` thread, and the chat read runs on one.

Known cost (LUM-1017 follow-up): a chat attachment is read here, then the Library job
(``ingest_upload`` -> ``ingest_file``) extracts it again, so a scanned file is OCR'd twice.
To remove it, pass this ``ReadOutcome`` into ``ingest_file``; do not add a third reader.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from services.document_elements import elements_to_text
from services.document_elements import extract_elements

import config

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReadOutcome:
    """What reading one file gave.

    ``error`` is ``"no_extractor"`` (the suffix has no extractor), ``"extract_failed"``
    (the extractor raised) or ``None``. ``text`` is ``None`` when there was no error but
    nothing readable in the file.
    """

    text: str | None
    ocr_used: bool = False
    ocr_pages: int = 0
    ocr_pages_skipped: int = 0
    error: str | None = None


def read_text(
    path: str,
    suffix: str,
    *,
    ocr_time_budget_s: float,
    ocr_max_pages: int | None = None,
) -> ReadOutcome:
    """Read ``path`` (dotted, lowercased ``suffix``) to text. Never raises.

    ``ocr_max_pages`` only lowers the env page cap; ``0`` means no OCR pages at all.
    """
    if suffix not in (config.get_extractors() or {}):
        return ReadOutcome(text=None, error="no_extractor")
    try:
        with config.extractor_ocr_time_budget(ocr_time_budget_s):
            if ocr_max_pages is None:
                extracted = extract_elements(path, suffix)
            else:
                with config.extractor_ocr_page_cap(ocr_max_pages):
                    extracted = extract_elements(path, suffix)
        text = elements_to_text(extracted.elements)
    except Exception as exc:
        # Type name only: the message of an extractor error can quote the file's text.
        _log.warning("extract_read_failed suffix=%s exc=%s", suffix, type(exc).__name__)
        return ReadOutcome(text=None, error="extract_failed")
    if not isinstance(text, str) or not text.strip():
        text = None
    return ReadOutcome(
        text=text,
        ocr_used=extracted.ocr_pages > 0,
        ocr_pages=extracted.ocr_pages,
        ocr_pages_skipped=extracted.ocr_pages_skipped,
    )
