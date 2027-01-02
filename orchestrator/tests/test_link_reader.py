# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``link_reader.read`` over fixture pages (LUM-1102). ``fetch_page`` is the seam."""

from __future__ import annotations

import json
import logging
import pathlib
from datetime import date

import logging_config
import pytest
from services.outbound_signal_fetch import OutboundURLBlocked
from services.outbound_signal_fetch import PageFetch

from services import link_reader

FIX = pathlib.Path(__file__).parent / "fixtures" / "link_pages"


def _serve(monkeypatch, name: str | None = None, *, fetch: PageFetch | None = None, boom=None):
    if fetch is None:
        body = (FIX / f"{name}.html").read_bytes()
        meta_path = FIX / f"{name}.headers.json"
        meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        fetch = PageFetch(
            status=meta.get("status", 200),
            final_url="https://www.example.org/post",
            headers=meta.get("headers", {"content-type": "text/html"}),
            body=body,
        )

    def fake(url, **kwargs):
        assert kwargs["require_global"] is True
        assert kwargs["max_bytes"] == link_reader.MAX_PAGE_BYTES
        assert kwargs["deadline_seconds"] == link_reader.FETCH_DEADLINE_SECONDS
        if boom:
            raise boom
        return fetch

    monkeypatch.setattr(link_reader, "fetch_page", fake)


def test_readable_article_returns_text_title_site_and_date(monkeypatch):
    _serve(monkeypatch, "article")
    got = link_reader.read("https://example.org/a")
    assert got.state == "read" and got.reason is None
    assert got.title == "Heat pumps explained"
    assert got.site == "Home Energy Journal"
    assert got.published == date(2025, 3, 4)
    assert "heat pump" in got.text.lower()


def test_site_falls_back_to_the_host_without_www(monkeypatch):
    _serve(monkeypatch, "article_with_signin_link")
    got = link_reader.read("https://example.org/a")
    assert got.state == "read"
    assert got.site in ("The Slow Kitchen", "example.org")
    # no og:site_name on a page without one -> host
    html = (
        b"<html><head><title>T</title></head><body><article>"
        + (b"<p>word </p>" * 120)
        + b"</article></body></html>"
    )
    _serve(
        monkeypatch,
        fetch=PageFetch(200, "https://www.example.org/x", {"content-type": "text/html"}, html),
    )
    got = link_reader.read("https://example.org/a")
    assert got.state == "read" and got.site == "example.org"


def test_flagged_page_stores_no_text_title_or_date(monkeypatch):
    _serve(monkeypatch, "login_wall")
    got = link_reader.read("https://example.org/a")
    assert got.state == "not_read" and got.reason == "login_wall"
    assert (got.title, got.site, got.published, got.text) == (None, None, None, None)


def test_blocked_url_is_refused(monkeypatch):
    _serve(monkeypatch, "article", boom=OutboundURLBlocked("links in notes reach public..."))
    got = link_reader.read("http://10.0.0.1/")
    assert (got.state, got.reason) == ("not_read", "refused")


@pytest.mark.parametrize("error", ["unreachable", "too_large", "not_a_page"])
def test_fetch_error_maps_to_reason(monkeypatch, error):
    _serve(monkeypatch, fetch=PageFetch(0, "", {}, b"", error))
    got = link_reader.read("https://example.org/a")
    assert (got.state, got.reason) == ("not_read", error)


def test_unexpected_fetch_exception_is_unreachable_and_not_logged_with_the_url(monkeypatch, caplog):
    _serve(monkeypatch, "article", boom=RuntimeError("https://secret.example/x failed"))
    with caplog.at_level(logging.DEBUG):
        got = link_reader.read("https://secret.example/x")
    assert got.reason == "unreachable"
    assert "secret.example" not in caplog.text


def test_extractor_exception_does_not_raise(monkeypatch):
    _serve(monkeypatch, "article")

    def boom(*a, **k):
        raise ValueError("bad html")

    monkeypatch.setattr(link_reader.trafilatura, "bare_extraction", boom)
    got = link_reader.read("https://example.org/a")
    assert got.state == "not_read"
    assert got.reason in ("too_little_text", "needs_javascript", "error_page")


def test_long_text_is_cut_at_whitespace_under_the_limit(monkeypatch):
    _serve(monkeypatch, "article")

    class Doc:
        text = ("lorem " * 25_000).strip() + " tail"
        title = "T"
        sitename = "S"
        date = None

    monkeypatch.setattr(link_reader.trafilatura, "bare_extraction", lambda *a, **k: Doc())
    got = link_reader.read("https://example.org/a")
    assert len(got.text) <= link_reader.MAX_PAGE_TEXT_CHARS
    assert got.text.endswith("lorem")


def test_unparseable_date_is_none(monkeypatch):
    _serve(monkeypatch, "article")
    real = link_reader.trafilatura.bare_extraction

    def patched(*a, **k):
        doc = real(*a, **k)
        doc.date = "not-a-date"
        return doc

    monkeypatch.setattr(link_reader.trafilatura, "bare_extraction", patched)
    got = link_reader.read("https://example.org/a")
    assert got.state == "read" and got.published is None


def test_title_control_characters_and_quotes_are_cleaned():
    assert link_reader.clean_label('A"\nB‮', 300) == "A' B"
    assert link_reader.clean_label("  x\t\t y  ", 300) == "x y"
    assert link_reader.clean_label("a" * 400, 300) == "a" * 300
    assert link_reader.clean_label(None, 300) == ""


def test_page_text_never_logged(monkeypatch, caplog):
    _serve(monkeypatch, "article")
    with caplog.at_level(logging.DEBUG):
        link_reader.read("https://example.org/a")
    assert "refrigerant" not in caplog.text and "Heat pumps" not in caplog.text


def test_stop_at_reaches_the_fetch_and_private_link_is_the_reason(monkeypatch):
    got_kwargs: dict = {}

    def fake(url, **kwargs):
        got_kwargs.update(kwargs)
        return PageFetch(0, "", {}, b"", "private_link")

    monkeypatch.setattr(link_reader, "fetch_page", fake)

    def stop(url):
        return True

    got = link_reader.read("https://example.org/a", stop_at=stop)
    assert (got.state, got.reason) == ("not_read", "private_link")
    assert got_kwargs["stop_at"] is stop


def test_an_empty_page_leaves_no_record_with_its_address(monkeypatch, caplog):
    logging_config.configure_logging()
    root = logging.getLogger()
    root.addHandler(caplog.handler)  # configure_logging() replaced the root's handlers
    _serve(
        monkeypatch,
        fetch=PageFetch(200, "https://secret.example/x", {"content-type": "text/html"}, b""),
    )
    with caplog.at_level(logging.DEBUG):
        got = link_reader.read("https://secret.example/x")
    assert got.state == "not_read"
    root.removeHandler(caplog.handler)
    assert not [r for r in caplog.records if "secret.example" in r.getMessage()]
