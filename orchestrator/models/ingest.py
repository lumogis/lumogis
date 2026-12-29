# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
from dataclasses import dataclass
from dataclasses import field as _dc_field
from typing import Literal

from pydantic import BaseModel
from pydantic import Field

# --- LUM-972: structured extractor output -----------------------------------
# Plain frozen dataclasses (internal, not API models). Extractors may return
# ``str`` (parsed by ``services.document_elements.elements_from_text``), a
# ``list[DocElement]`` or an ``ExtractResult``.

ElementKind = Literal["heading", "paragraph", "list_item", "table"]


@dataclass(frozen=True)
class DocElement:
    """One block of a document, in reading order.

    ``kind`` is ``heading`` (``level`` 1..6), ``paragraph``, ``list_item`` or
    ``table`` (``rows``; row 0 is the header). ``page`` is 1-based, ``None`` when
    unknown. Validation catches programmer errors; extractors drop blank
    content instead of building invalid elements.
    """

    kind: ElementKind
    text: str = ""
    page: int | None = None
    level: int | None = None
    rows: tuple[tuple[str, ...], ...] | None = None

    def __post_init__(self) -> None:
        if self.kind not in ("heading", "paragraph", "list_item", "table"):
            raise ValueError(f"DocElement: unknown kind {self.kind!r}")
        if self.page is not None and (
            isinstance(self.page, bool) or not isinstance(self.page, int) or self.page < 1
        ):
            raise ValueError(f"DocElement: page must be an int >= 1 or None, got {self.page!r}")
        if self.kind == "heading":
            if (
                isinstance(self.level, bool)
                or not isinstance(self.level, int)
                or not 1 <= self.level <= 6
            ):
                raise ValueError("DocElement: heading level must be 1..6")
            if not self.text.strip():
                raise ValueError("DocElement: heading text must not be blank")
            if self.rows is not None:
                raise ValueError("DocElement: heading cannot carry rows")
        elif self.kind == "table":
            if not self.rows:
                raise ValueError("DocElement: table needs at least one row")
            if self.text != "":
                raise ValueError("DocElement: table text must be empty")
            if self.level is not None:
                raise ValueError("DocElement: table cannot carry a level")
        else:
            if self.level is not None or self.rows is not None:
                raise ValueError(f"DocElement: {self.kind} cannot carry level or rows")


@dataclass(frozen=True)
class ExtractResult:
    """Elements plus OCR bookkeeping (``ocr_pages_skipped`` = pages a later try may read)."""

    elements: list[DocElement] = _dc_field(default_factory=list)
    ocr_pages: int = 0
    ocr_pages_skipped: int = 0


class IngestResult(BaseModel):
    file_path: str
    chunk_count: int
    ocr_used: bool = False
    skipped: bool = False
    # No text was found and the file has no document.
    no_text: bool = False
    # No document because all text, or part of a new file, was held back.
    blocked: bool = False
    # LUM-281: paperless poller advances ``sources.poll_cursor`` only when True.
    advance_external_poll_cursor: bool = False
    # LUM-604: personal entity ids whose DOCUMENT relation was pruned on this
    # re-ingest (prior extraction minus current). Consumed by
    # ``reproject_shared_on_reingest`` to diff-retract doc-origin shared rows.
    removed_document_entity_ids: list[str] = Field(default_factory=list)


class IngestStats(BaseModel):
    total_files: int
    ingested: int
    skipped: int
    errors: int
