# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-972 — structure on a real Postgres + Qdrant (CI service containers).

Real extractors on generated fixtures, a deterministic hash embedder (so dense
ranking means nothing here: points are checked by scroll/filter or by a direct
BM25 sparse query, never by dense relevance), real OCR where the binaries exist.

Every test takes ``live_stores``, which displaces the autouse mocks and asserts it did
(the LUM-748 defect class: a "live" test that quietly tests fakes).
"""

from __future__ import annotations

import shutil
import uuid

import pytest
from adapters.qdrant_store import _SPARSE_VECTOR_NAME
from adapters.qdrant_store import _tokenize_bm25
from qdrant_client.models import FieldCondition
from qdrant_client.models import Filter
from qdrant_client.models import MatchValue
from qdrant_client.models import SparseVector
from tests.helpers.document_fixtures import PdfImagePage
from tests.helpers.document_fixtures import make_docx
from tests.helpers.document_fixtures import make_pdf
from tests.helpers.document_fixtures import require_module
from tests.integration._paperless_live_stores import DOCUMENTS
from tests.integration._paperless_live_stores import live_stores  # noqa: F401 - fixture

import config
from services import ingest as ing


@pytest.fixture()
def alice():
    return f"alice-{uuid.uuid4().hex[:8]}"


@pytest.fixture(autouse=True)
def _real_extractors(monkeypatch):
    require_module("docx")
    require_module("pdfminer")
    # The autouse conftest does not touch the extractor registry; rebuild it so the
    # real adapters are registered whatever ran before.
    monkeypatch.delitem(config._instances, "extractors", raising=False)


def _bm25_top(vs, user, query, limit=3):
    idx, vals = _tokenize_bm25(query)
    res = vs._client.query_points(
        collection_name=DOCUMENTS,
        query=SparseVector(indices=idx, values=vals),
        using=_SPARSE_VECTOR_NAME,
        query_filter=Filter(must=[FieldCondition(key="user_id", match=MatchValue(value=user))]),
        limit=limit,
        with_payload=True,
    )
    return [p.payload for p in res.points]


def _points(vs, user, path=None):
    return [p["payload"] for p in vs.scroll_collection(DOCUMENTS, user_id=user, file_path=path)]


def _have_ocr():
    return bool(shutil.which("tesseract") and shutil.which("pdftoppm"))


def _require_ocr():
    import os

    if _have_ocr():
        return
    if os.environ.get("GITHUB_ACTIONS") == "true":
        pytest.fail("tesseract and pdftoppm must be installed in CI")
    pytest.skip("tesseract / pdftoppm not installed")


def test_migration_090_applied(live_stores):  # noqa: F811
    ms, _ = live_stores
    row = ms.fetch_one(
        "SELECT column_default, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'file_index' AND column_name = 'ingest_version'"
    )
    assert (
        row is not None
        and str(row["column_default"]).startswith("1")
        and row["is_nullable"] == "NO"
    )


def test_live_docx_table_cell_searchable(live_stores, tmp_path, alice):  # noqa: F811
    ms, vs = live_stores
    docx = tmp_path / "term.docx"
    make_docx(docx)
    control = tmp_path / "control.pdf"
    make_pdf(control, ["Alpha contract terms"])
    ing.ingest_file(str(docx), user_id=alice)
    ing.ingest_file(str(control), user_id=alice)

    # (a) exactly one point holds the table row, as a Markdown row
    hits = [
        p for p in _points(vs, alice) if "Sports day | Friday 14 June 2026 | Field B" in p["text"]
    ]
    assert len(hits) == 1 and hits[0]["file_path"] == str(docx)
    # (b) a direct BM25 query ranks it first; the control document is not returned.
    # Dense relevance is NOT asserted: the embedder's vectors are hashes.
    top = _bm25_top(vs, alice, "Field B")
    assert top and top[0]["chunk_index"] == hits[0]["chunk_index"]
    assert top[0]["file_path"] == str(docx)
    assert all(p["file_path"] != str(control) for p in top)
    # real SQL: version and OCR flag
    row = ms.fetch_one(
        "SELECT ingest_version, ocr_used FROM file_index WHERE file_path = %s AND user_id = %s",
        (str(docx), alice),
    )
    assert (row["ingest_version"], row["ocr_used"]) == (ing.INGEST_VERSION, False)


def test_live_heading_word_bm25(live_stores, tmp_path, alice):  # noqa: F811
    _, vs = live_stores
    note = tmp_path / "note.md"
    note.write_text("# Visa application\n\nBring passport and two photos.\n", encoding="utf-8")
    control = tmp_path / "control.pdf"
    make_pdf(control, ["Alpha contract terms"])
    ing.ingest_file(str(note), user_id=alice)
    ing.ingest_file(str(control), user_id=alice)
    top = _bm25_top(vs, alice, "visa")
    assert top and top[0]["file_path"] == str(note)


def test_live_scanned_page_indexed_with_page(live_stores, tmp_path, alice):  # noqa: F811
    _require_ocr()
    ms, vs = live_stores
    pdf = tmp_path / "mixed.pdf"
    make_pdf(pdf, ["Alpha contract terms", PdfImagePage("Sports day Friday"), "Gamma"])
    ing.ingest_file(str(pdf), user_id=alice)
    page2 = [
        p
        for p in _points(vs, alice, str(pdf))
        if "sports" in p["text"].lower() and "friday" in p["text"].lower()
    ]
    assert page2, _points(vs, alice, str(pdf))
    assert page2[0]["page_start"] <= 2 <= page2[0]["page_end"]
    row = ms.fetch_one(
        "SELECT ingest_version, ocr_used FROM file_index WHERE file_path = %s AND user_id = %s",
        (str(pdf), alice),
    )
    assert (row["ingest_version"], row["ocr_used"]) == (ing.INGEST_VERSION, True)


def test_live_rescan_rereads_v1_once(live_stores, tmp_path, alice, monkeypatch):  # noqa: F811
    ms, vs = live_stores
    docx = tmp_path / "term.docx"
    make_docx(docx)
    path = str(docx)
    ing.ingest_file(path, user_id=alice)
    ms.execute(
        "UPDATE file_index SET ingest_version = 1 WHERE file_path = %s AND user_id = %s",
        (path, alice),
    )
    # without the flag a v1 row is skipped (the start-up scan never re-reads)
    assert ing.ingest_file(path, user_id=alice).skipped is True
    # with it, re-read: the current version again, points rewritten
    res = ing.ingest_file(path, user_id=alice, reread_older=True)
    assert not res.skipped
    row = ms.fetch_one(
        "SELECT ingest_version FROM file_index WHERE file_path = %s AND user_id = %s", (path, alice)
    )
    assert row["ingest_version"] == ing.INGEST_VERSION
    assert len(_points(vs, alice, path)) == res.chunk_count
    # once: the second re-read finds a current row
    assert ing.ingest_file(path, user_id=alice, reread_older=True).skipped is True


def test_live_shared_projection_keeps_pages_after_rescan(live_stores, tmp_path, alice):  # noqa: F811
    from services import projection

    ms, vs = live_stores
    docx = tmp_path / "term.docx"
    make_docx(docx)
    path = str(docx)
    ing.ingest_file(path, user_id=alice)
    src = ms.fetch_one(
        "SELECT * FROM file_index WHERE file_path = %s AND user_id = %s AND scope = 'personal'",
        (path, alice),
    )
    projected, failed = projection._project_file_chunks(dict(src), target_scope="shared")
    assert projected > 0 and failed == 0
    shared = [
        p
        for p in vs.scroll_collection(DOCUMENTS, user_id=alice, file_path=path)
        if p["payload"]["scope"] == "shared"
    ]
    assert shared and all("heading_path" in p["payload"] for p in shared)
    assert any(p["payload"].get("page_start") == 2 for p in shared)
