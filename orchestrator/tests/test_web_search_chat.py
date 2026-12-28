# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# ruff: noqa: F811 - fixtures are imported from the modules that define them
"""Web search on the saved-chat route and in the context builder (LUM-56).

The builder tests use the real ``build_injected_context`` with retrieval faked at its
sources; the route tests fake only the model (``ask`` / ``ask_stream``) and, except in the
per-privacy-level test, the web search outcome.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from models.api_v1 import ChatCompletionRequest
from models.context_injection import ContextInjectionResult
from models.stream import StreamEvent
from pydantic import ValidationError
from routes import chat as chat_route
from routes.chat import build_injected_context
from services.web_search import WebSearchOutcome
from tests.test_api_v1_chat import fake_models  # noqa: F401 - fixture
from tests.test_chat_injection_piece_counts import listener  # noqa: F401 - fixture
from tests.test_chat_injection_piece_counts import sources  # noqa: F401 - fixture
from tests.test_web_search_service import FakeProvider
from tests.test_web_search_service import Writer
from tests.test_web_search_service import _hits
from tests.test_web_search_service import web_privacy  # noqa: F401 - fixture

import config
from services import web_search


def _outcome(n: int = 3, query: str = "full moon") -> WebSearchOutcome:
    out = WebSearchOutcome(
        step={"kind": "web", "label": "Searched the web", "query": query, "count": n, "ran": True}
    )
    for i in range(n):
        out.fragments.append(f"Title {i}\nSnippet {i}\n(https://site{i}.example.org/p)")
        out.origins.append(
            {
                "trusted": False,
                "scope": "unknown",
                "source": f"web:site{i}.example.org",
                "session_id": None,
                "ingested": "2026-12-18T00:00:00Z",
                "pattern_hits": [],
            }
        )
        out.sources.append(
            {
                "url": f"https://site{i}.example.org/p",
                "title": f"Title {i}",
                "host": f"site{i}.example.org",
            }
        )
    out.hit_count = n
    return out


# ── the context builder ─────────────────────────────────────────────────────


def test_web_none_is_unchanged(sources):
    a = build_injected_context("q", [], "m", "u1")
    b = build_injected_context("q", [], "m", "u1", web=None)
    assert a.messages == b.messages and a.piece_counts == b.piece_counts
    assert "web" not in a.piece_counts


def test_web_fragments_in_block_after_hook(sources, listener, monkeypatch):
    monkeypatch.setenv("INJECTION_SANITISER_ENABLED", "true")
    seen: list[list[str]] = []

    def spy(query, context_fragments, user_id):
        seen.append(list(context_fragments))

    listener(spy)
    r = build_injected_context("q", [], "m", "u1", web=_outcome(2))
    assert all(
        "site0.example.org" not in f for batch in seen for f in batch
    )  # plugins see no web text
    block = "\n".join(m["content"] for m in r.messages)
    assert "source='web:site0.example.org'" in block or 'source="web:site0.example.org"' in block
    assert "trusted='false'" in block or 'trusted="false"' in block
    assert r.piece_counts["web"] == 2


def test_plain_path_pooled_budget_keeps_web(sources, monkeypatch):
    monkeypatch.setenv("INJECTION_SANITISER_ENABLED", "false")
    r = build_injected_context("q", [], "m", "u1", web=_outcome(2))
    block = "\n".join(m["content"] for m in r.messages)
    assert "Web result (untrusted) from site0.example.org:" in block
    assert "Snippet 0" in block and "Snippet 1" in block
    assert r.piece_counts["web"] == 2


def test_web_tokens_come_off_history(sources, monkeypatch):
    seen = []
    monkeypatch.setattr(
        chat_route, "truncate_messages", lambda h, **kw: seen.append(kw["max_tokens"]) or h
    )
    build_injected_context("q", [{"role": "user", "content": "a"}], "m", "u1")
    without = seen[-1]
    out = _outcome(2)
    build_injected_context("q", [{"role": "user", "content": "a"}], "m", "u1", web=out)
    used = sum(chat_route.estimate_tokens(f) for f in out.fragments)
    assert seen[-1] == without - used


def test_budget_keeps_only_what_fits_and_counts_only_kept(sources, monkeypatch):
    # VERIFY-PLAN: pin the exact kept count (was "0 <= kept < 6", which passed with none kept).
    out = _outcome(6)
    per = max(chat_route.estimate_tokens(f) for f in out.fragments)
    budget = int((2 * per + 1) / 0.08) + 1  # the web share fits two fragments, not three
    assert 2 * per <= int(0.08 * budget) < 3 * per
    monkeypatch.setattr(chat_route, "get_budget", lambda model: budget)
    r = build_injected_context("q", [], "m", "u1", web=out)
    assert r.piece_counts.get("web", 0) == 2


def test_piece_counts_include_web_label_value(sources):
    r = build_injected_context("q", [], "m", "u1", web=_outcome(3))
    assert chat_route.DataClass.web.value == "web" and r.piece_counts["web"] >= 1


def test_attachment_only_fallback_still_carries_web(sources):
    r = build_injected_context("q", [], "m", "u1", skip_retrieval=True, web=_outcome(2))
    assert r.piece_counts == {"web": 2}


# ── the request ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("value", ["yes", 1, "true", 0])
def test_web_search_must_be_a_real_boolean(value):
    with pytest.raises(ValidationError):
        ChatCompletionRequest(messages=[{"role": "user", "content": "hi"}], web_search=value)
    assert (
        ChatCompletionRequest(
            messages=[{"role": "user", "content": "hi"}], web_search=True
        ).web_search
        is True
    )
    assert ChatCompletionRequest(messages=[{"role": "user", "content": "hi"}]).web_search is False


# ── the route ───────────────────────────────────────────────────────────────


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


def _chunks(resp) -> list[dict]:
    out = []
    for line in resp.text.splitlines():
        if line.startswith("data: ") and line != "data: [DONE]":
            out.append(json.loads(line.removeprefix("data: ")))
    return out


def _steps(chunks) -> list[dict]:
    return [c["lumogis"]["step"] for c in chunks if (c.get("lumogis") or {}).get("step")]


def _first_lumogis(chunks) -> dict:
    return next(c["lumogis"] for c in chunks if c.get("lumogis"))


@pytest.fixture
def route(client, fake_models, monkeypatch):
    import routes.api_v1.chat as v1_chat

    calls = {"run": [], "ask_stream": [], "inject": []}
    state = {"outcome": _outcome(3), "kept": 3}

    def fake_run(question, *, user_id, turn_model=None):
        calls["run"].append({"question": question, "turn_model": turn_model})
        return state["outcome"]

    def fake_inject(question, history, model, user_id, *, web=None, **kw):
        calls["inject"].append(web)
        counts = {"web": state["kept"]} if (web is not None and state["kept"]) else {}
        return ContextInjectionResult(
            messages=[{"role": "user", "content": "ctx"}, {"role": "user", "content": question}],
            citations=[],
            auto_rag_point_ids=set(),
            piece_counts=counts,
            web_search_kept=counts.get("web", 0),
        )

    def fake_ask_stream(*a, **kw):
        calls["ask_stream"].append(kw)
        yield StreamEvent(type="text", content="the answer")

    monkeypatch.setattr(v1_chat.web_search_svc, "run", fake_run)
    monkeypatch.setattr(v1_chat, "build_injected_context", fake_inject)
    monkeypatch.setattr(v1_chat, "ask_stream", fake_ask_stream)
    monkeypatch.setattr(v1_chat, "ask", lambda *a, **kw: "the answer")
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **kw: MagicMock())
    return calls, state


def _post(client, **over):
    body = {"model": "claude", "stream": True, "messages": [{"role": "user", "content": "hi"}]}
    body.update(over)
    return client.post("/api/v1/chat/completions", json=body)


def test_web_search_false_is_unchanged(client, route):
    calls, _ = route
    resp = _post(client)
    assert resp.status_code == 200
    assert calls["run"] == [] and calls["inject"] == [None]
    chunks = _chunks(resp)
    assert _steps(chunks) == []
    assert "web_sources" not in _first_lumogis(chunks)


def test_web_step_and_sources_on_first_chunk(client, route):
    calls, _ = route
    resp = _post(client, web_search=True)
    assert resp.status_code == 200
    assert calls["run"] == [{"question": "hi", "turn_model": "claude"}]
    chunks = _chunks(resp)
    (step,) = _steps(chunks)
    assert step["kind"] == "web" and step["label"] == "Searched the web" and step["count"] == 3
    sources = _first_lumogis(chunks)["web_sources"]
    assert [s["host"] for s in sources] == [
        "site0.example.org",
        "site1.example.org",
        "site2.example.org",
    ]
    assert set(sources[0]) == {"url", "title", "host"}


def test_sources_cut_to_kept_fragments(client, route):
    _, state = route
    state["outcome"], state["kept"] = _outcome(6), 2
    chunks = _chunks(_post(client, web_search=True))
    assert len(_first_lumogis(chunks)["web_sources"]) == 2
    (step,) = _steps(chunks)
    assert step["count"] == 2 and step["label"] == "Searched the web"


def test_results_not_used_label_when_none_reach_the_model(client, route):
    _, state = route
    state["kept"] = 0
    chunks = _chunks(_post(client, web_search=True))
    (step,) = _steps(chunks)
    assert step["label"] == "Searched the web: results not used" and step["count"] == 0
    assert "web_sources" not in _first_lumogis(chunks)


def test_searched_turn_runs_without_tools(client, route):
    calls, state = route
    _post(client, web_search=True)
    assert calls["ask_stream"][-1]["use_tools"] is False
    state["kept"] = 0
    _post(client, web_search=True)
    assert calls["ask_stream"][-1]["use_tools"] is True  # claude is tool-capable: today's value
    _post(client)
    assert calls["ask_stream"][-1]["use_tools"] is True


def test_non_stream_returns_web_sources(client, route):
    resp = _post(client, web_search=True, stream=False)
    assert resp.status_code == 200
    ws = resp.json()["lumogis"]["web_sources"]
    assert len(ws) == 3 and set(ws[0]) == {"url", "title", "host"}


def test_not_run_step_is_passed_through_without_sources(client, route):
    _, state = route
    state["outcome"] = WebSearchOutcome(
        step={"kind": "web", "label": "Web search is off", "ran": False}
    )
    chunks = _chunks(_post(client, web_search=True))
    assert _steps(chunks) == [{"kind": "web", "label": "Web search is off", "ran": False}]
    assert "web_sources" not in _first_lumogis(chunks)


def test_preflight_refusal_sends_nothing(client, route, monkeypatch):
    from routes.api_v1.chat import CredentialUnavailable

    calls, _ = route

    def key_missing(*a, **kw):
        raise CredentialUnavailable("x")

    monkeypatch.setattr(config, "get_llm_provider", key_missing)
    resp = _post(client, web_search=True)
    assert resp.status_code == 503 and resp.json()["detail"]["error"] == "llm_provider_key_missing"
    assert calls["run"] == []
    from services.egress_guard import EgressBlockedError

    def blocked(*a, **kw):
        raise EgressBlockedError()

    monkeypatch.setattr(config, "get_llm_provider", blocked)
    resp = _post(client, web_search=True)
    assert resp.status_code == 503 and resp.json()["detail"]["error"] == "egress_blocked"
    assert calls["run"] == []


def test_both_gatherings_reuse_one_search(client, route, monkeypatch):
    """A route switch gathers twice; the search happens once and both gatherings carry it."""
    import routes.api_v1.chat as v1_chat

    from services import routing

    calls, state = route
    real_finalise = routing.finalise
    flipped = {"done": False}

    def finalise(candidate, counts, **kw):
        decision = real_finalise(candidate, counts, **kw)
        if not flipped["done"]:
            flipped["done"] = True
            from dataclasses import replace

            return replace(decision, switched=True, model=kw["effective_model"])
        return decision

    monkeypatch.setattr(v1_chat.routing, "finalise", finalise)
    resp = _post(client, web_search=True)
    assert resp.status_code == 200
    assert len(calls["run"]) == 1
    # VERIFY-PLAN: pin both gatherings (was ">= 1", which passed without a second gathering).
    assert len(calls["inject"]) == 2 and all(w is not None for w in calls["inject"])
    assert calls["inject"][0] is calls["inject"][1]


def test_refusal_after_search_is_the_existing_error(client, route, monkeypatch):
    """A refusal that follows the search is the existing one (an accepted residual)."""
    import routes.api_v1.chat as v1_chat
    from fastapi import HTTPException

    calls, _ = route

    def begin(**kw):
        raise HTTPException(status_code=409, detail={"error": "answer_in_progress"})

    monkeypatch.setattr(v1_chat, "_begin_turn_or_http", begin)
    import uuid

    resp = _post(
        client,
        web_search=True,
        conversation_id=str(uuid.uuid4()),
        user_message_id=str(uuid.uuid4()),
    )
    assert resp.status_code == 409
    assert len(calls["run"]) == 1


def test_first_chunk_web_sources_keys(client, route):
    ws = _first_lumogis(_chunks(_post(client, web_search=True)))["web_sources"]
    assert all(set(s) == {"url", "title", "host"} for s in ws)


# ── saved refs ──────────────────────────────────────────────────────────────


def _cite(i: int):
    from models.api_v1 import DocumentCitationDTO

    return DocumentCitationDTO(
        chunk_index=i, file_path=f"/w/{i}.pdf", score=0.5, score_kind="bi_encoder"
    )


def test_web_only_refs_saved():
    import routes.api_v1.chat as v1_chat

    src = [{"url": f"https://s{i}.org/p", "title": f"T{i}", "host": f"s{i}.org"} for i in range(3)]
    refs = v1_chat._source_refs_for_save([], src)
    assert refs == [{"kind": "web", "url": s["url"], "title": s["title"]} for s in src]
    assert v1_chat._source_refs_for_save([], []) is None
    assert v1_chat._source_refs_for_save([], None) is None


def test_document_refs_first_then_web_and_cap_drops_web_first():
    import routes.api_v1.chat as v1_chat

    src = [{"url": f"https://s{i}.org/p", "title": f"T{i}", "host": f"s{i}.org"} for i in range(5)]
    refs = v1_chat._source_refs_for_save([_cite(1), _cite(2)], src)
    assert [r.get("kind") for r in refs] == [None, None, "web", "web", "web", "web", "web"]
    cap = v1_chat._MAX_SAVED_SOURCE_REFS
    many = [_cite(i) for i in range(cap)]
    refs = v1_chat._source_refs_for_save(many, src)
    assert len(refs) == cap and all(r.get("kind") != "web" for r in refs)


def test_saved_web_refs_survive_a_read_and_the_document_recheck_ignores_them():
    from models.api_v1 import ConversationMessage

    from services import conversations

    ref = {"kind": "web", "url": "https://a.org/p", "title": "T"}
    msg = ConversationMessage.model_validate(
        {
            "message_id": "m1",
            "role": "assistant",
            "content": "x",
            "created_at": "2026-12-18T00:00:00Z",
            "source_refs": [ref],
            "steps": [
                {"kind": "web", "label": "Searched the web", "query": "q", "count": 1, "ran": True}
            ],
        }
    )
    assert msg.steps[0].kind == "web" and msg.steps[0].query == "q"
    assert (
        conversations._parse_steps(
            [{"kind": "web", "label": "Searched the web", "query": "q", "count": 1, "ran": True}]
        )[0].query
        == "q"
    )
    assert msg.source_refs == [ref]


# ── per privacy level, through the real search ──────────────────────────────


@pytest.mark.parametrize(
    "household,member,searched",
    [
        ("local_only", None, False),
        ("allow_lookups", None, True),
        ("allow_cloud", None, True),
        ("allow_cloud", "local_only", False),
    ],
)
def test_chat_completions_web_search_per_privacy_level(
    client, web_privacy, fake_models, monkeypatch, household, member, searched
):
    import routes.api_v1.chat as v1_chat

    provider = FakeProvider(_hits(2))
    writer = Writer("full moon december")
    monkeypatch.setattr(config, "get_web_search_provider", lambda: provider)
    monkeypatch.setattr(web_search.local_llm_task, "run_bounded_completion", writer)
    monkeypatch.setattr(
        web_search.task_models, "resolve_task_model", lambda t, user_id: "ollama-mistral"
    )
    monkeypatch.setattr(web_search.privacy_mode, "resolve_job_model", lambda m, u: m)
    monkeypatch.setattr(config, "is_ollama_config", lambda cfg: False)
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **kw: MagicMock())
    monkeypatch.setattr(
        v1_chat,
        "build_injected_context",
        lambda q, h, m, u, *, web=None, **kw: ContextInjectionResult(
            messages=[{"role": "user", "content": q}],
            citations=[],
            auto_rag_point_ids=set(),
            piece_counts={"web": len(web.fragments)} if web is not None and web.fragments else {},
            web_search_kept=len(web.fragments) if web is not None else 0,
        ),
    )
    monkeypatch.setattr(
        v1_chat,
        "ask_stream",
        lambda *a, **kw: iter([StreamEvent(type="text", content="ok")]),
    )
    web_privacy.household(household)
    headers = {}
    if member:
        monkeypatch.setenv("AUTH_SECRET", "test-web-search-chat-secret-do-not-use")
        monkeypatch.setenv("AUTH_ENABLED", "true")
        from auth import mint_access_token

        web_privacy.auth(True)
        web_privacy.member("bob", member)
        headers = {"Authorization": f"Bearer {mint_access_token('bob', 'user')}"}
    resp = client.post(
        "/api/v1/chat/completions",
        json={
            "model": "ollama-mistral",
            "stream": True,
            "web_search": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
        headers=headers,
    )
    assert resp.status_code == 200
    chunks = _chunks(resp)
    (step,) = _steps(chunks)
    if searched:
        assert len(provider.searches) == 1 and len(writer.calls) == 1
        assert step["label"] == "Searched the web" and step["query"] == "full moon december"
        assert len(_first_lumogis(chunks)["web_sources"]) == 2
    else:
        assert provider.searches == [] and writer.calls == []
        assert step == {
            "kind": "web",
            "label": "Web search is off at your privacy level",
            "ran": False,
        }
        assert "web_sources" not in _first_lumogis(chunks)


# ── LUM-1102: pages saved in the member's notes are web text too ─────────────


def _with_pages(monkeypatch, *, search_kept: int, pages: int, has_web: bool = True):
    import routes.api_v1.chat as v1_chat

    seen: list[dict] = []

    def fake_inject(question, history, model, user_id, *, web=None, note_pages=False, **kw):
        seen.append({"note_pages": note_pages})
        total = search_kept + pages
        return ContextInjectionResult(
            messages=[{"role": "user", "content": "ctx"}, {"role": "user", "content": question}],
            citations=[],
            auto_rag_point_ids=set(),
            piece_counts={"web": total} if total else {},
            web_search_kept=search_kept,
        )

    monkeypatch.setattr(v1_chat, "build_injected_context", fake_inject)
    return seen


def test_turn_with_a_page_hit_runs_without_tools_and_says_why(client, route, monkeypatch):
    calls, _ = route
    seen = _with_pages(monkeypatch, search_kept=0, pages=1)
    chunks = _chunks(_post(client))
    assert calls["ask_stream"][-1]["use_tools"] is False
    assert seen == [{"note_pages": True}]  # /api/v1/chat asks for pages
    (step,) = _steps(chunks)
    assert step == {
        "kind": "web",
        "label": "Used pages saved in your notes",
        "ran": True,
        "count": 1,
    }
    assert "web_sources" not in _first_lumogis(chunks)


def test_turn_without_a_page_hit_keeps_tools_and_shows_no_page_step(client, route, monkeypatch):
    calls, _ = route
    _with_pages(monkeypatch, search_kept=0, pages=0)
    chunks = _chunks(_post(client))
    assert calls["ask_stream"][-1]["use_tools"] is True
    assert _steps(chunks) == []


def test_web_sources_and_step_use_the_search_count_not_the_page_count(client, route, monkeypatch):
    _, state = route
    state["outcome"] = _outcome(3)
    _with_pages(monkeypatch, search_kept=2, pages=1)
    chunks = _chunks(_post(client, web_search=True))
    steps = _steps(chunks)
    assert [(s["label"], s["count"]) for s in steps] == [
        ("Searched the web", 2),
        ("Used pages saved in your notes", 1),
    ]
    assert len(_first_lumogis(chunks)["web_sources"]) == 2
