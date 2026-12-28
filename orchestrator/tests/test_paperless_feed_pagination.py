# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The paperless page walk, through the real adapter and a fake server."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from adapters import paperless_source
from models.signals import SourceConfig
from services.ingest import IngestResult
from services.ingest import chunk_text
from signals import feed_monitor

from services import ingest as ingest_mod
from services import paperless_credentials as pwc

_BASE = "http://paperless:8000"
_SAME = "2024-01-01T00:00:00Z"


def _doc(doc_id: int, content: str = "text", added: str | None = None) -> dict:
    return {
        "id": doc_id,
        "content": content,
        "added": added or f"2024-01-01T00:00:{doc_id:02d}Z",
        "title": f"doc {doc_id}",
    }


def _install_paperless(
    monkeypatch, docs, fail_pages=frozenset(), after_page=None
) -> list[httpx.Request]:
    """Serve ``docs`` over HTTP as paperless does; return the page requests made.

    ``after_page(page)`` runs once a page's answer is built, and may change ``docs``.
    """
    requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params
        if request.url.path != "/api/documents/" or "id__in" in query:
            # The deletion sweep's requests: it then concludes nothing.
            raise httpx.ConnectError("not served", request=request)
        requests.append(request)
        page = int(query["page"])
        size = int(query["page_size"])
        if page in fail_pages:
            return httpx.Response(500, text="upstream")
        since = query.get("added__gt")
        rows = sorted(
            (d for d in docs if since is None or d["added"] > since),
            key=lambda d: d["added"],
        )
        start = (page - 1) * size
        if page > 1 and start >= len(rows):
            return httpx.Response(404, json={"detail": "Invalid page."})
        more = start + size < len(rows)
        response = httpx.Response(
            200,
            json={
                "count": len(rows),
                "next": str(request.url.copy_set_param("page", page + 1)) if more else None,
                "previous": None,
                "results": rows[start : start + size],
            },
        )
        if after_page:
            after_page(page)
        return response

    real_client = httpx.Client

    def _client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(_handler)
        return real_client(*args, **kwargs)

    # Replace the adapter's `httpx` name only; patching httpx.Client reaches the whole process.
    fake_httpx = SimpleNamespace(**{**vars(httpx), "Client": _client})
    monkeypatch.setattr(paperless_source, "httpx", fake_httpx)
    return requests


def _pages(requests: list[httpx.Request]) -> list[int]:
    return [int(r.url.params["page"]) for r in requests]


def _poll(monkeypatch, *, cursor: str | None = None, blocked: tuple[str, ...] = ()) -> list[str]:
    """Run one poll tick; return the ids handed to ingest.

    The stored cursor starts at ``cursor`` and moves as documents are taken in;
    ``feed_monitor._fetch_poll_cursor`` still returns it after the tick.
    """
    ingested: list[str] = []
    stored = cursor

    def fake_ingest(
        *, external_document_id: str, content: str, poll_watermark: str, **_kwargs
    ) -> IngestResult:
        nonlocal stored
        ingested.append(external_document_id)
        is_blocked = external_document_id in blocked
        if not is_blocked:
            stored = max(stored or "", poll_watermark)
        return IngestResult(
            file_path=f"paperless://s/documents/{external_document_id}",
            chunk_count=0 if is_blocked else len(chunk_text(content)),
            advance_external_poll_cursor=not is_blocked,
        )

    monkeypatch.setattr(feed_monitor, "_fetch_poll_cursor", lambda _sid: stored)
    monkeypatch.setattr(feed_monitor, "_update_poll_timestamp", lambda _source: None)
    monkeypatch.setattr(pwc, "load_connection", lambda _uid: MagicMock(base_url=_BASE, token="t"))
    monkeypatch.setattr(ingest_mod, "ingest_external_document", fake_ingest)

    feed_monitor._poll_paperless_source(
        SourceConfig(
            id="550e8400-e29b-41d4-a716-446655440001",
            name="p",
            source_type="paperless",
            url=_BASE,
            category="",
            active=True,
            poll_interval=60,
            extraction_method="paperless_http",
            css_selector_override=None,
            last_polled_at=None,
            last_signal_at=None,
            poll_cursor=cursor,
            user_id="u1",
        )
    )
    return ingested


def test_a_page_of_documents_without_text_does_not_end_the_sync(monkeypatch):
    docs = [_doc(i, content="") for i in range(1, 26)] + [_doc(i) for i in range(26, 31)]
    monkeypatch.setenv("PAPERLESS_POLL_PAGE_SIZE", "25")
    _install_paperless(monkeypatch, docs)

    assert _poll(monkeypatch) == ["26", "27", "28", "29", "30"]


def test_a_document_without_text_beside_a_normal_one_is_the_only_one_left_out(monkeypatch):
    docs = [_doc(1, content=""), _doc(2), _doc(3)]
    monkeypatch.setenv("PAPERLESS_POLL_PAGE_SIZE", "2")
    _install_paperless(monkeypatch, docs)

    assert _poll(monkeypatch) == ["2", "3"]


@pytest.mark.parametrize("count, pages", [(5, [1, 2, 3]), (4, [1, 2])])
def test_the_sync_makes_no_request_past_the_last_page(monkeypatch, count, pages):
    monkeypatch.setenv("PAPERLESS_POLL_PAGE_SIZE", "2")
    requests = _install_paperless(monkeypatch, [_doc(i) for i in range(1, count + 1)])

    _poll(monkeypatch)

    assert _pages(requests) == pages


def test_a_library_of_only_documents_without_text_ends(monkeypatch, caplog):
    monkeypatch.setenv("PAPERLESS_POLL_PAGE_SIZE", "2")
    requests = _install_paperless(monkeypatch, [_doc(i, content="") for i in range(1, 6)])

    with caplog.at_level(logging.ERROR, logger="adapters.paperless_source"):
        assert _poll(monkeypatch) == []

    assert _pages(requests) == [1, 2, 3]
    assert not [r for r in caplog.records if r.name == "adapters.paperless_source"]


def test_a_page_that_fails_ends_the_sync(monkeypatch):
    monkeypatch.setattr(paperless_source, "_BASE_DELAY_S", 0.0)
    monkeypatch.setenv("PAPERLESS_POLL_PAGE_SIZE", "2")
    requests = _install_paperless(monkeypatch, [_doc(i) for i in range(1, 7)], fail_pages={2})

    assert _poll(monkeypatch) == ["1", "2"]
    assert set(_pages(requests)) == {1, 2}


def test_paperless_poll_freezes_since_cursor_across_pages(monkeypatch):
    """``added__gt`` is strict; advancing the watermark between HTTP pages drops
    later pages when many rows share the same ``added`` timestamp (bulk import).
    """
    cursor = "2023-01-01T00:00:00Z"
    monkeypatch.setenv("PAPERLESS_POLL_PAGE_SIZE", "2")
    requests = _install_paperless(monkeypatch, [_doc(i, added=_SAME) for i in range(1, 4)])

    assert _poll(monkeypatch, cursor=cursor) == ["1", "2", "3"]
    assert [r.url.params["added__gt"] for r in requests] == [cursor, cursor]


def test_paperless_poll_stalls_tick_when_external_ingest_blocked_high(monkeypatch):
    """If ``ingest_external_document`` hits blocked-high chunks it does not advance
    ``poll_cursor``. Continuing the same tick would let a later document advance the
    cursor past this row's ``added`` while the row was never reconciled; strict
    ``added__gt`` would then omit it permanently.
    """
    docs = [_doc(i, added=_SAME) for i in range(1, 4)] + [_doc(4)]
    monkeypatch.setenv("PAPERLESS_POLL_PAGE_SIZE", "3")
    requests = _install_paperless(monkeypatch, docs)

    assert _poll(monkeypatch, blocked=("2",)) == ["1", "2"]
    assert _pages(requests) == [1]


@pytest.mark.parametrize("large_first", [True, False])
def test_a_very_large_document_does_not_block_the_sync(monkeypatch, large_first):
    large = "word " * 5000
    assert len(chunk_text(large)) > 1
    contents = [large, "text"] if large_first else ["text", large]
    monkeypatch.setattr(feed_monitor, "_MAX_PAPERLESS_CHUNKS_PER_TICK", len(chunk_text(large)) - 1)
    _install_paperless(monkeypatch, [_doc(i, content=c) for i, c in enumerate(contents, 1)])

    assert _poll(monkeypatch) == ["1"]


@pytest.mark.parametrize(
    "first_contents, first_ids, second_ids",
    [("", [], ["3", "4", "5"]), ("text", ["1", "2"], ["3", "4", "5"])],
)
def test_a_document_deleted_during_the_sync_loses_no_other(
    monkeypatch, first_contents, first_ids, second_ids
):
    docs = [_doc(i, content=first_contents) for i in (1, 2)] + [_doc(i) for i in (3, 4, 5)]

    def _delete_first(_page):
        docs[:] = [d for d in docs if d["id"] != 1]

    monkeypatch.setenv("PAPERLESS_POLL_PAGE_SIZE", "2")
    _install_paperless(monkeypatch, docs, after_page=_delete_first)

    assert _poll(monkeypatch) == first_ids
    cursor = feed_monitor._fetch_poll_cursor("")
    assert _poll(monkeypatch, cursor=cursor) == second_ids


def test_a_library_that_grows_during_the_sync_does_not_end_it(monkeypatch):
    docs = [_doc(i) for i in range(1, 5)]

    def _add_one(page):
        if page == 1:
            docs.append(_doc(5))

    monkeypatch.setenv("PAPERLESS_POLL_PAGE_SIZE", "2")
    _install_paperless(monkeypatch, docs, after_page=_add_one)

    assert _poll(monkeypatch) == ["1", "2", "3", "4", "5"]


def test_the_document_cap_ends_the_sync(monkeypatch):
    monkeypatch.setattr(feed_monitor, "_MAX_PAPERLESS_DOCS_PER_TICK", 2)
    monkeypatch.setenv("PAPERLESS_POLL_PAGE_SIZE", "2")
    requests = _install_paperless(monkeypatch, [_doc(i) for i in range(1, 6)])

    assert _poll(monkeypatch) == ["1", "2"]
    assert _pages(requests) == [1]
