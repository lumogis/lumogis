# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Chat router through the real routes (LUM-878): the unit lane, no database.

The real ``POST /api/v1/chat/completions`` route, the real context builder, the real
loop and the real router run here. Only their edges are faked: retrieval (at its source
modules), the model provider (it records which model it was built for and what it was
sent), the metadata store (it answers the router's label lookups) and the audit writer.
Requests here carry no ``conversation_id``, so nothing is saved; the history's label is
set per test (``history_label`` itself has its own tests, and the saved-turn flows run on
real Postgres in ``tests/integration/test_chat_route_live.py``).
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from datetime import timezone
from pathlib import Path

import loop
import pytest
from fastapi.testclient import TestClient
from models.llm import LLMEvent
from models.llm import LLMResponse
from models.llm import LLMToolCall
from models.memory import DocumentContextHit
from models.search import SearchResult
from services.routing import DataClass
from tests._task_models_support import CLOUD
from tests._task_models_support import GEMMA
from tests._task_models_support import install
from tests._task_models_support import set_policy
from tests.conftest import MockMetadataStore

import config
from services import routing

EMAIL = "email-attachment://acct/1/statement.pdf"
MAILBOX = "paperless://5e0c8a35-0000-4000-8000-000000000001/documents/7:42"
LIB = "/data/u/boiler.pdf"
GEMMA_T = dict(GEMMA, tools=True, vision=True)
CLAUDE_T = dict(CLOUD, tools=True)
OWN = dict(GEMMA_T, model="own:8b")
# Far past llama's plain-turn history share (0.58 x 8192 tokens), well inside claude's.
LONG = [
    {"role": "user", "content": "x " * 8000},
    {"role": "assistant", "content": "y " * 8000},
]


class Store(MockMetadataStore):
    """A metadata store that answers the router's lookups; everything else is empty."""

    def __init__(self):
        super().__init__()
        self.external: list[tuple[str, str, str]] = []  # user_id, logical_path, kind

    def fetch_all(self, query, params=None):
        if "FROM external_documents" in query:
            uid, paths = params
            return [
                {"logical_path": p, "external_kind": k}
                for (u, p, k) in self.external
                if u == uid and p in paths
            ]
        return []


class Provider:
    """One recording provider per model; ``script`` lists the replies, in order."""

    def __init__(self, log: "Providers", model: str):
        self.log, self.model = log, model

    def _next(self, messages):
        self.log.sent.append((self.model, [dict(m) for m in messages]))
        if self.log.fail_on == self.model:
            raise RuntimeError("model down")
        if self.log.script:
            return self.log.script.pop(0)
        return None

    def chat(self, messages, tools=None, system=None, max_tokens=None):
        tc = self._next(messages)
        if tc is not None:
            return LLMResponse(text="", tool_calls=[tc], stop_reason="tool_calls")
        return LLMResponse(text="answer", tool_calls=[], stop_reason="stop")

    def chat_stream(self, messages, tools=None, system=None, max_tokens=None, thinking=False):
        tc = self._next(messages)
        if tc is not None:
            yield LLMEvent("tool_call", tool_call=tc)
            yield LLMEvent("end", stop_reason="tool_calls")
            return
        yield LLMEvent("text", content="answer")
        yield LLMEvent("end", stop_reason="stop")


class Providers:
    def __init__(self):
        self.built: list[str] = []
        self.sent: list[tuple[str, list[dict]]] = []
        self.script: list[LLMToolCall] = []
        self.fail_on: str | None = None

    def get(self, model, user_id=None):
        self.built.append(model)
        return Provider(self, model)


class Env:
    def __init__(self, monkeypatch):
        self.store = Store()
        self.providers = Providers()
        self.docs: list[DocumentContextHit] = []
        self.search: list[SearchResult] = []
        self.audits: list = []
        self.history_class = DataClass.history
        self.history_label_calls = 0

    def route_rows(self):
        return [json.loads(a.input_summary) for a in self.audits if a.action_name == "chat_route"]


@pytest.fixture
def env(monkeypatch):
    e = Env(monkeypatch)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-present")
    monkeypatch.setattr(
        "services.llm_connector_map.key_tier",
        lambda uid, env, *, snapshot=None: "env" if os.environ.get(env) else "none",
    )
    install(monkeypatch, models={"gemma-standard": GEMMA_T, "claude": CLAUDE_T})
    set_policy(monkeypatch, "allow_cloud")
    monkeypatch.setattr("services.default_model.get_setting", lambda key, store: None)
    monkeypatch.setattr(config, "get_metadata_store", lambda: e.store)
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **k: [])
    monkeypatch.setattr("services.auto_rag.retrieve_document_context", lambda *a, **k: list(e.docs))
    monkeypatch.setattr(config, "get_graph_mode", lambda: "disabled")
    monkeypatch.setattr("actions.audit.write_audit", lambda entry, *a, **k: e.audits.append(entry))
    monkeypatch.setattr(config, "get_llm_provider", e.providers.get)
    monkeypatch.setattr(loop, "prepare_llm_tools_for_request", lambda uid: (loop.TOOLS, None))
    monkeypatch.setattr("services.tools._check_permission", lambda *a, **k: True)
    monkeypatch.setattr(
        "services.search.semantic_search", lambda q, limit, user_id, **_: list(e.search)
    )

    def history_label(user_id, conversation_id, history):
        e.history_label_calls += 1
        return e.history_class if history else DataClass.history

    monkeypatch.setattr(routing, "history_label", history_label)
    return e


@pytest.fixture
def client(env):
    import main

    with TestClient(main.app) as c:
        yield c


def _doc(path: str) -> DocumentContextHit:
    return DocumentContextHit(
        file_path=path,
        chunk_text="Balance 1,200.",
        chunk_index=0,
        score=0.9,
        score_kind="bi_encoder",
        point_id=f"p-{path}",
    )


def _hit(path: str) -> SearchResult:
    return SearchResult(file_path=path, chunk_text="Balance 1,200.", score=0.9, metadata={})


def _post(client, *, model="auto", history=(), stream=True, **extra):
    messages = [*history, {"role": "user", "content": "What is my balance?"}]
    return client.post(
        "/api/v1/chat/completions",
        json={"model": model, "stream": stream, "messages": messages, **extra},
    )


def _sse(resp):
    return [
        json.loads(ln.removeprefix("data: "))
        for ln in resp.text.splitlines()
        if ln.startswith("data: ") and ln != "data: [DONE]"
    ]


def _route(resp, stream=True):
    return _sse(resp)[0]["lumogis"]["route"] if stream else resp.json()["lumogis"]["route"]


# ── the decision, through the real gather ────────────────────────────────────────


def test_auto_short_chat_answers_on_this_computer(env, client):
    resp = _post(client)
    assert resp.status_code == 200
    route = _route(resp)
    assert route == {
        "path": "local",
        "auto": True,
        "model": "gemma-standard",
        "reasons": ["local_first"],
        "kept_local_sent": False,
    }
    assert set(env.providers.built) == {"gemma-standard"}  # the stream pre-flight builds it too


def test_auto_long_chat_goes_online(env, client):
    env.docs = [_doc(LIB)]
    resp = _post(client, history=LONG)
    assert _route(resp)["path"] == "cloud"
    assert _route(resp)["reasons"] == ["too_long_for_local"]
    assert set(env.providers.built) == {"claude"}


@pytest.mark.parametrize("stream", [True, False])
def test_real_gather_switches_to_local_for_a_filed_email(env, client, stream):
    env.docs = [_doc(EMAIL), _doc(LIB)]
    resp = _post(client, history=LONG, stream=stream)
    assert resp.status_code == 200
    route = _route(resp, stream)
    assert route["path"] == "local" and route["model"] == "gemma-standard"
    assert route["reasons"] == ["too_long_for_local", "kept_local:email"]
    assert "claude" not in env.providers.built
    (row,) = env.route_rows()
    assert row["switched"] is True and row["counts"]["email"] == 1


def test_real_gather_switches_for_a_mailbox_body(env, client):
    env.store.external.append(("default", MAILBOX, "email"))
    env.docs = [_doc(MAILBOX)]
    resp = _post(client, history=LONG)
    assert _route(resp)["reasons"] == ["too_long_for_local", "kept_local:email"]
    assert "claude" not in env.providers.built


def test_unmatched_paperless_row_is_kept_local(env, client):
    env.docs = [_doc(MAILBOX)]  # no external_documents row of this member
    resp = _post(client, history=LONG)
    assert _route(resp)["reasons"] == ["too_long_for_local", "kept_local:unlabelled"]


def test_kept_local_history_picks_local_before_gathering(env, client):
    env.history_class = DataClass.history_kept_local
    resp = _post(client, history=LONG)
    route = _route(resp)
    assert route["path"] == "local"
    assert route["reasons"] == ["local_first", "kept_local:history"]
    assert env.route_rows()[0]["switched"] is False


def test_non_stream_carries_the_route(env, client):
    resp = _post(client, stream=False)
    assert resp.status_code == 200
    assert resp.json()["lumogis"]["route"]["path"] == "local"


# ── a named model and "Ask online" ───────────────────────────────────────────────


def test_named_cloud_with_a_filed_email_sends_it_and_flags(env, client):
    env.docs = [_doc(EMAIL)]
    resp = _post(client, model="claude")
    route = _route(resp)
    assert route["path"] == "cloud" and route["auto"] is False
    assert route["kept_local_sent"] is True
    (row,) = env.route_rows()
    assert row["member_choice"] is True and row["kept_local_sent"] is True


def test_ask_online_goes_online_with_a_filed_email(env, client):
    env.docs = [_doc(EMAIL)]
    resp = _post(client, route_hint="cloud")
    route = _route(resp)
    assert route["path"] == "cloud" and route["reasons"] == ["ask_online"]
    assert route["kept_local_sent"] is True


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize(
    "extra", [{}, {"route_hint": "cloud"}, {"model": "claude"}], ids=["auto", "ask", "named"]
)
def test_answer_at_home_sends_nothing_online(env, client, monkeypatch, stream, extra):
    from routes.api_v1 import chat as v1_chat

    from services import chat_attachments as attachments_svc

    upload = attachments_svc.TurnAttachment(
        id="a1",
        filename="letter.txt",
        kind="text",
        stored_path="/data/chat/letter.txt",
        stored_suffix=".txt",
        mime_type="text/plain",
        text="UPLOADED-PIECE",
        text_truncated=False,
        current=False,
        created_at=datetime.now(timezone.utc),
    )
    monkeypatch.setattr(
        v1_chat,
        "_load_attachment_context",
        lambda **kw: ([], [upload], attachments_svc.ImageSelection([], 0, [])),
    )
    found = _doc(LIB)
    found.chunk_text = "LIBRARY-PIECE"
    env.docs = [found]
    resp = _post(client, history=LONG, stream=stream, stay_home=True, **extra)
    assert resp.status_code == 200, resp.text
    assert "claude" not in env.providers.built
    assert {model for model, _ in env.providers.sent} == {"gemma-standard"}
    sent = json.dumps(env.providers.sent)
    assert "LIBRARY-PIECE" in sent and "UPLOADED-PIECE" in sent
    assert _route(resp, stream)["path"] == "local"
    (row,) = env.route_rows()
    assert row["path"] == "local"


def test_photo_with_claude_is_sent_and_flagged(env, client, monkeypatch):
    from routes.api_v1 import chat as v1_chat

    from services import chat_attachments as attachments_svc

    # Only the fields the router and the route read from a context attachment.
    fields = {
        "kind": "image",
        "stored_path": "/data/chat/p.jpg",
        "index_path": "/data/chat/p.jpg",
        "source": "upload",
        "doc_file_path": None,
        "id": "a1",
    }
    photo = type("Att", (), fields)()
    monkeypatch.setattr(
        v1_chat,
        "_load_attachment_context",
        lambda **kw: ([], [photo], attachments_svc.ImageSelection([], 0, [])),
    )
    monkeypatch.setattr(
        v1_chat,
        "_resolve_scoped_injection",
        lambda body, request, **kw: ("q", [], set(), [], False, None),
    )
    resp = _post(client, model="claude")
    assert _route(resp)["kept_local_sent"] is True
    (row,) = env.route_rows()
    assert row["member_choice"] is True and row["counts"]["photo"] == 1


# ── tool results ─────────────────────────────────────────────────────────────────


def _tool_message(env) -> str:
    """The tool result the model was sent on its second call."""
    (_, second) = env.providers.sent[1]
    return next(m["content"] for m in second if m["role"] == "tool")


@pytest.mark.parametrize("stream", [True, False])
def test_online_auto_withholds_a_filed_email_from_a_tool(env, client, stream):
    env.search = [_hit(EMAIL), _hit(LIB)]
    env.providers.script = [LLMToolCall("1", "search_files", {"query": "balance"})]
    resp = _post(client, history=LONG, stream=stream)
    assert resp.status_code == 200
    assert _route(resp, stream)["path"] == "cloud"
    results = json.loads(_tool_message(env))["results"]
    assert results[0] == {"path": "", "withheld": "stays_on_this_computer"}
    assert results[1]["path"] == LIB


@pytest.mark.parametrize("kwargs", [{"model": "claude"}, {"route_hint": "cloud"}])
def test_member_choice_is_not_withheld(env, client, kwargs):
    env.search = [_hit(EMAIL)]
    env.providers.script = [LLMToolCall("1", "search_files", {"query": "balance"})]
    resp = _post(client, history=LONG, **kwargs)
    assert _route(resp)["path"] == "cloud"
    assert json.loads(_tool_message(env))["results"][0]["path"] == EMAIL


def test_local_auto_passes_a_filed_email_from_a_tool(env, client):
    env.search = [_hit(EMAIL)]
    env.providers.script = [LLMToolCall("1", "search_files", {"query": "balance"})]
    resp = _post(client)
    assert _route(resp)["path"] == "local"
    assert json.loads(_tool_message(env))["results"][0]["path"] == EMAIL


# ── refusals and failures ────────────────────────────────────────────────────────


def test_route_hint_with_a_named_model_is_422_before_any_read(env, client):
    resp = _post(client, model="claude", route_hint="cloud")
    assert resp.status_code == 422
    assert resp.json()["detail"] == {"error": "route_hint_requires_auto"}
    assert env.history_label_calls == 0 and env.providers.built == []


def test_unknown_route_hint_is_422(env, client):
    assert _post(client, route_hint="moon").status_code == 422


def test_local_only_member_with_ask_online_stays_local(env, client, monkeypatch):
    set_policy(monkeypatch, "allow_cloud", user="local_only")
    resp = _post(client, route_hint="cloud", history=LONG)
    route = _route(resp)
    assert route["path"] == "local" and route["reasons"] == ["local_only_policy"]
    assert env.providers.built and set(env.providers.built) == {"gemma-standard"}


def test_auto_with_a_standard_models_yaml_does_not_know_is_503(env, client, monkeypatch):
    install(monkeypatch, models={"claude": CLAUDE_T})
    monkeypatch.setattr(config, "_models_config", {"claude": CLAUDE_T})
    resp = _post(client)
    assert resp.status_code == 503
    assert resp.json()["detail"] == {"error": "local_ai_unreachable"}
    assert env.providers.built == [] and env.route_rows() == []


@pytest.mark.parametrize("stream", [True, False])
def test_a_local_failure_never_retries_online(env, client, stream):
    env.providers.fail_on = "gemma-standard"
    resp = _post(client, stream=stream)
    assert "claude" not in env.providers.built
    if not stream:
        assert resp.status_code == 503


def test_a_pre_flight_503_writes_no_route_row(env, client, monkeypatch):
    from services.connector_credentials import ConnectorNotConfigured

    def refuse(model, user_id=None):
        raise ConnectorNotConfigured("llm_ollama")

    monkeypatch.setattr(config, "get_llm_provider", refuse)
    assert _post(client).status_code == 503
    assert env.route_rows() == []


def test_one_route_row_per_request(env, client):
    _post(client)
    _post(client, stream=False)
    rows = env.route_rows()
    assert len(rows) == 2 and {r["surface"] for r in rows} == {"web"}
    for row in rows:
        assert "What is my balance" not in json.dumps(row)


def test_read_file_refuses_email_and_paperless_paths(env, monkeypatch):
    """Pinned: ``read_file`` resolves its argument as a path, so it never opens an
    ``email-attachment://`` or ``paperless://`` document (no tool-guard rule needed)."""
    from services import tools

    seen = []

    class Rows(Store):
        def fetch_one(self, query, params=None):
            seen.append(params[0])
            # Would answer for the literal path: the handler must never ask for it.
            return {"ok": 1} if params[0] in (EMAIL, MAILBOX) else None

    monkeypatch.setattr(config, "get_metadata_store", lambda: Rows())
    monkeypatch.setattr(config, "get_effective_ingest_paths", lambda: [])
    for path in (EMAIL, MAILBOX):
        out = json.loads(tools._read_file({"path": path}, user_id="u1"))
        assert "error" in out and "content" not in out
    assert EMAIL not in seen and MAILBOX not in seen


# ── the model list ───────────────────────────────────────────────────────────────


def test_models_list_auto_first(env, client):
    body = client.get("/api/v1/models").json()
    auto = body["models"][0]
    assert (auto["id"], auto["label"], auto["provider"], auto["is_local"], auto["enabled"]) == (
        "auto",
        "Auto",
        "lumogis",
        False,
        True,
    )
    assert auto["accepts_images"] is True  # the local model reads photos
    assert body["auto_can_go_online"] is True


def test_models_auto_images_follow_the_local_model(env, client, monkeypatch):
    install(monkeypatch, models={"gemma-standard": dict(GEMMA, vision=False), "claude": CLAUDE_T})
    body = client.get("/api/v1/models").json()
    assert body["models"][0]["accepts_images"] is False


def test_models_cannot_go_online_under_local_only_or_with_no_cloud_model(env, client, monkeypatch):
    set_policy(monkeypatch, "local_only")
    assert client.get("/api/v1/models").json()["auto_can_go_online"] is False
    set_policy(monkeypatch, "allow_cloud")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert client.get("/api/v1/models").json()["auto_can_go_online"] is False


# ── Auto as the household default ────────────────────────────────────────────────


def test_auto_as_household_default(env, client, monkeypatch):
    from services import default_model as dm
    from services import privacy_mode

    assert dm.validate_default_model("auto", admin_user_id="admin") == "auto"
    monkeypatch.setattr(dm, "get_setting", lambda key, store: "auto")
    assert dm.household_default_model() == "auto"
    assert dm.household_default_model(fallback=False) == "auto"
    assert client.get("/api/v1/models").json()["default_model_id"] == "auto"
    # The privacy fallback never picks "auto"; removing an Ollama model never clears it.
    monkeypatch.setattr(privacy_mode, "get_setting", lambda key, store: "auto")
    assert privacy_mode.resolve_local_fallback_model("u1") == "gemma-standard"
    assert dm.stored_default_names_ollama_model("llama3.2:3b") is None


def test_auto_accepted_by_the_admin_default_routes(env, client, monkeypatch):
    from services import default_model as dm

    stored = {}
    monkeypatch.setattr(dm, "put_settings", lambda store, values: stored.update(values))
    monkeypatch.setattr(dm, "_stored_default", lambda: None)
    resp = client.put("/api/v1/admin/models/default", json={"model_id": "auto"})
    assert resp.status_code == 200, resp.text
    assert stored == {"default_model": "auto"}


# ── the OpenAI-compatible route: the audit row only ──────────────────────────────


def test_openai_compat_writes_one_route_row(env, client):
    env.docs = [_doc(EMAIL)]
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "claude", "stream": False, "messages": [{"role": "user", "content": "q"}]},
    )
    assert resp.status_code == 200
    assert "lumogis" not in resp.json() or "route" not in (resp.json().get("lumogis") or {})
    (row,) = env.route_rows()
    assert row["surface"] == "openai_compat"
    assert row["kept_local_sent"] is True and row["member_choice"] is True


# ── the wire fixture Lumogis Web's tests replay ──────────────────────────────────

_FIRST_CHUNK_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "clients"
    / "lumogis-web"
    / "tests"
    / "fixtures"
    / "chat-route-first-chunk.json"
)


def test_first_chunk_matches_the_web_fixture(env, client, monkeypatch):
    """The web's stream parser and Playwright replay this first chunk: it must be what the
    route really sends (a switch to local for a filed email)."""
    # The web's fixture names the local model ``llama``: here an operator's own model.
    monkeypatch.setattr(config, "_models_config", {"llama": OWN, "claude": CLAUDE_T})
    env.docs = [_doc(EMAIL)]
    first = _sse(_post(client, history=LONG))[0]
    if os.environ.get("LUMOGIS_WRITE_FIXTURES") == "1":  # pragma: no cover - maintainer aid
        _FIRST_CHUNK_FIXTURE.write_text(json.dumps(first, indent=2, sort_keys=True) + "\n")
    fixture = json.loads(_FIRST_CHUNK_FIXTURE.read_text())
    for volatile in ("id", "created"):
        first.pop(volatile, None)
        fixture.pop(volatile, None)
    assert first == fixture


def test_models_auto_is_off_without_an_on_box_model(env, client, monkeypatch):
    monkeypatch.setattr(config, "_models_config", {"claude": CLAUDE_T})
    auto = client.get("/api/v1/models").json()["models"][0]
    assert auto["id"] == "auto" and auto["enabled"] is False


def test_local_model_gone_before_the_switch_is_503_not_500(env, client, monkeypatch):
    env.docs = [_doc(EMAIL)]
    real = routing.resolve_chat_local
    calls = {"n": 0}

    def flaky(user_id, *, cache):
        calls["n"] += 1
        return real(user_id, cache=cache) if calls["n"] == 1 else None

    monkeypatch.setattr(routing, "resolve_chat_local", flaky)
    resp = _post(client, history=LONG)
    assert resp.status_code == 503
    assert resp.json()["detail"] == {"error": "no_local_model"}
