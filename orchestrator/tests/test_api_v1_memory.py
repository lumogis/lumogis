# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/memory/{search,recent}`` — happy path + degradation contract."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        c.app.state.embedding_ready = True
        yield c


def test_search_rejects_blank_q(client):
    resp = client.get("/api/v1/memory/search", params={"q": ""})
    assert resp.status_code == 422


def test_search_returns_hits_from_semantic_search(client, monkeypatch):
    fake_hit = SimpleNamespace(
        file_path="/scope/file.md",
        score=0.91,
        chunk_text="hello world snippet",
        metadata={
            "title": "File",
            "source": "ingest",
            "created_at": "2026-04-01T10:00:00+00:00",
            "scope": "personal",
            "owner_user_id": "default",
        },
    )

    def _fake_search(q, limit, user_id):
        assert q == "hello"
        assert limit == 5
        return [fake_hit]

    import services.search as ss

    monkeypatch.setattr(ss, "semantic_search", _fake_search)

    resp = client.get("/api/v1/memory/search", params={"q": "hello", "limit": 5})
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is False
    assert len(body["hits"]) == 1
    h = body["hits"][0]
    assert h["score"] == pytest.approx(0.91)
    assert h["snippet"] == "hello world snippet"
    assert h["title"] == "File"
    assert h["excerpt"] == "hello world snippet"
    assert h["highlights"] == [{"start": 0, "end": 5}]


def test_search_title_falls_back_to_filename(client, monkeypatch):
    fake_hit = SimpleNamespace(
        file_path="/data/reports/Q1-summary.pdf",
        score=0.5,
        chunk_text="quarterly figures",
        metadata={"file_path": "/data/reports/Q1-summary.pdf"},
    )

    import services.search as ss

    monkeypatch.setattr(ss, "semantic_search", lambda *a, **kw: [fake_hit])

    resp = client.get("/api/v1/memory/search", params={"q": "quarterly"})
    assert resp.status_code == 200
    assert resp.json()["hits"][0]["title"] == "Q1-summary.pdf"


def test_search_degrades_when_embedder_not_ready(client):
    client.app.state.embedding_ready = False
    resp = client.get("/api/v1/memory/search", params={"q": "x"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is True
    assert body["reason"] == "embedder_not_ready"
    assert body["hits"] == []


def test_search_degrades_when_vector_store_raises(client, monkeypatch):
    def _boom(*a, **kw):
        raise RuntimeError("qdrant down")

    import services.search as ss

    monkeypatch.setattr(ss, "semantic_search", _boom)

    resp = client.get("/api/v1/memory/search", params={"q": "x"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is True
    assert body["reason"] == "vector_store_unavailable"
    assert resp.headers.get("warning", "").startswith("199")


def test_recent_returns_sessions(client, monkeypatch):
    sess = SimpleNamespace(
        session_id="11111111-1111-4111-9111-111111111111",
        summary="trip notes",
        updated_at=datetime(2026, 4, 20, 12, 0, tzinfo=timezone.utc),
    )

    def _fake_recent(*, limit, user_id):
        assert limit == 3
        return [sess]

    import services.memory as mem

    monkeypatch.setattr(mem, "recent_sessions", _fake_recent)

    resp = client.get("/api/v1/memory/recent", params={"limit": 3})
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["sessions"]) == 1
    assert body["sessions"][0]["summary"] == "trip notes"
    assert body["sessions"][0]["ended_at"] is not None


def test_recent_returns_nonempty_via_fetch_all(client, monkeypatch):
    ts = datetime(2026, 6, 10, 15, 45, tzinfo=timezone.utc)
    rows = [
        {
            "session_id": "22222222-2222-4222-9222-222222222222",
            "summary": "recent via db",
            "topics": [],
            "entities": [],
            "entity_ids": [],
            "scope": "personal",
            "updated_at": ts,
        }
    ]

    import config as _config

    ms = _config.get_metadata_store()
    monkeypatch.setattr(ms, "fetch_all", lambda q, p=None: [] if "fact_marks" in q else rows)

    resp = client.get("/api/v1/memory/recent", params={"limit": 5})
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["sessions"]) == 1
    assert body["sessions"][0]["session_id"] == "22222222-2222-4222-9222-222222222222"
    assert body["sessions"][0]["summary"] == "recent via db"
    assert body["sessions"][0]["ended_at"] is not None


def test_recent_skips_sessions_without_timestamp(client, monkeypatch):
    sess = SimpleNamespace(session_id="x", summary="no time")

    def _fake_recent(*, limit, user_id):
        return [sess]

    import services.memory as mem

    monkeypatch.setattr(mem, "recent_sessions", _fake_recent)

    resp = client.get("/api/v1/memory/recent")
    assert resp.status_code == 200
    assert resp.json()["sessions"] == []


# --- LUM-1082: display-ready title, plain excerpt, marked words --------------

HEX = "ebeaf701535e4c0e9a3b2f1d0c9b8a7f"


def _hit(chunk_text, file_path="/data/docs/note.md", **meta):
    return SimpleNamespace(
        file_path=file_path,
        score=0.8,
        chunk_text=chunk_text,
        metadata={"file_path": file_path, **meta},
    )


def _search(client, monkeypatch, q, *hits):
    import services.search as ss

    monkeypatch.setattr(ss, "semantic_search", lambda *a, **kw: list(hits))
    resp = client.get("/api/v1/memory/search", params={"q": q})
    assert resp.status_code == 200
    return resp.json()["hits"]


def _marked(hit):
    return [hit["excerpt"][h["start"] : h["end"]].lower() for h in hit["highlights"]]


def test_search_title_of_an_upload_has_no_storage_id(client, monkeypatch, tmp_path):
    up = (tmp_path / "uploads").resolve()
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(up))
    path = f"{up}/default/{HEX}_household-insurance.md"
    (h,) = _search(client, monkeypatch, "insurance", _hit("policy text", path))
    assert h["title"] == "household-insurance.md"
    assert h["id"] == path


def test_search_excerpt_is_plain_text_around_the_words(client, monkeypatch):
    raw = "## Roof\n\n**They quoted** 2,400 | for the garage roof last spring."
    (h,) = _search(client, monkeypatch, "garage roof", _hit(raw))
    assert "garage roof" in h["excerpt"]
    for junk in ("**", "##", "|", "`"):
        assert junk not in h["excerpt"]
    assert h["highlights"]
    assert set(_marked(h)) <= {"garage", "roof"}
    assert h["snippet"] == raw


def test_search_excerpt_windows_a_long_passage(client, monkeypatch):
    text = "filler " * 260 + "the boiler warranty ends in March"
    (h,) = _search(client, monkeypatch, "warranty", _hit(text))
    assert h["excerpt"].startswith("…")
    assert "warranty" in h["excerpt"]
    assert len(h["excerpt"]) <= 162
    assert _marked(h) == ["warranty"]


def test_search_excerpt_comes_from_the_snippet_only(client, monkeypatch):
    (h,) = _search(client, monkeypatch, "zebra", _hit("a " * 1100 + "zebra"))
    assert "zebra" not in h["excerpt"]
    assert h["highlights"] == []
    assert len(h["snippet"]) == 2000


def test_search_one_letter_query_gives_the_opening_without_marks(client, monkeypatch):
    (h,) = _search(client, monkeypatch, "a", _hit("Alpha beta gamma"))
    assert h["excerpt"] == "Alpha beta gamma"
    assert h["highlights"] == []


def test_search_a_question_with_punctuation_is_marked_around_its_words(client, monkeypatch):
    text = "intro " * 120 + "the boiler warranty ends in March"
    (h,) = _search(client, monkeypatch, "boiler warranty?", _hit(text))
    assert h["excerpt"].startswith("…")
    assert "warranty" in h["excerpt"]
    assert set(_marked(h)) == {"boiler", "warranty"}


def test_search_stop_words_are_not_marked(client, monkeypatch):
    text = "Another weather note: the boiler warranty on the other house"
    (h,) = _search(client, monkeypatch, "what is the boiler warranty on my house", _hit(text))
    assert set(_marked(h)) == {"boiler", "warranty", "house"}


def test_search_a_word_inside_another_word_is_not_marked(client, monkeypatch):
    text = "Another weather note: the other house had proof of the roof"
    (h,) = _search(client, monkeypatch, "other roof", _hit(text))
    starts = [x["start"] for x in h["highlights"]]
    # "other" in "Another" and "roof" in "proof" are mid-word; only the standalone ones mark.
    assert _marked(h) == ["other", "roof"]
    assert h["excerpt"][starts[0] - 1] == " " and h["excerpt"][starts[1] - 1] == " "


def test_search_many_words_keeps_the_longest(client, monkeypatch):
    from services.query_words import question_words

    q = "tell about boiler invoice garden harbour juniper forest cedar eagle ledger"
    text = "The harbour invoice and the tell-tale ledger"
    (h,) = _search(client, monkeypatch, q, _hit(text))
    kept = set(question_words(q, limit=8))
    assert h["highlights"]
    assert set(_marked(h)) <= kept
    assert "tell" not in _marked(h)


def test_search_filename_fallback_hit_has_no_storage_id(client, monkeypatch, tmp_path):
    import services.search as ss

    up = (tmp_path / "uploads").resolve()
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(up))
    path = f"{up}/default/{HEX}_household-insurance.md"
    fallback = ss._fuzzy_to_results(
        [{"path": path, "name": "household-insurance.md", "size_kb": 3}], 10
    )
    (h,) = _search(client, monkeypatch, "insurance", *fallback)
    assert HEX not in h["title"] and HEX not in h["snippet"] and HEX not in h["excerpt"]
    assert h["snippet"] == "File: household-insurance.md (3 KB)"


def test_search_tolerates_a_null_chunk_text(client, monkeypatch):
    (h,) = _search(client, monkeypatch, "roof", _hit(None))
    assert h["snippet"] == "" and h["excerpt"] == ""


def test_search_a_word_only_in_a_link_target_is_not_marked(client, monkeypatch):
    (h,) = _search(client, monkeypatch, "roof", _hit("[see](https://ex.com/roof) later"))
    assert h["highlights"] == []


def test_search_excerpt_marks_by_code_point(client, monkeypatch):
    (h,) = _search(client, monkeypatch, "roof", _hit("Café 🏠 roof"))
    assert _marked(h) == ["roof"]


def test_search_excerpt_failure_never_breaks_search(client, monkeypatch, caplog):
    def boom(*a, **kw):
        raise RuntimeError("excerpt exploded")

    monkeypatch.setattr("services.chat_search.passage_excerpt", boom)
    with caplog.at_level("WARNING"):
        hits = _search(client, monkeypatch, "roof", _hit("the roof"), _hit("the roof again"))
    assert [h["excerpt"] for h in hits] == ["", ""]
    assert [h["highlights"] for h in hits] == [[], []]
    assert all(h["snippet"] for h in hits)
    records = [r for r in caplog.records if "memory.search: excerpt failed" in r.getMessage()]
    assert len(records) == 1
    assert records[0].exc_info is not None
