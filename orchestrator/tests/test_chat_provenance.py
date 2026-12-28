# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Whose things an answer used, and names that link to entries (LUM-1037): the unit lane.

The real ``POST /api/v1/chat/completions`` route runs; its edges (the model, the context
builder, the saved-turn store, the entry candidates) are faked at the module seams
``test_chat_saved_turns.py`` uses. The queries themselves, two members and the export
round trip run on real Postgres in ``tests/integration/test_chat_provenance_live.py``.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from datetime import datetime
from datetime import timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from auth import UserContext
from fastapi.testclient import TestClient
from models.context_injection import ContextInjectionResult
from models.context_injection import DocumentCitation
from models.stream import StreamEvent
from routes.api_v1 import chat as v1_chat
from routes.api_v1.chat import _TurnRecorder
from services.document_scope import VisibleDocument

import config
from services import conversations as conv
from services import entity_links

ANNA = "default"  # the synthetic user when AUTH_ENABLED=false
ENTRY_ID = "11111111-1111-4111-9111-111111111111"
ANSWER = "Dr. Meier will call."
REF = {"entity_id": ENTRY_ID, "text": "Dr. Meier"}

_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "clients/lumogis-web/tests/fixtures/chat-provenance-chunks.json"
)

# ── helpers ──────────────────────────────────────────────────────────────────


def _citation(path, scope, owner, snippet="text"):
    return DocumentCitation(
        chunk_index=0,
        file_path=path,
        score=0.5,
        score_kind="rerank",
        snippet=snippet,
        owner_user_id=owner,
        scope=scope,
    )


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def env(monkeypatch):
    """A chat route with a stub model; ``env.answer`` / ``env.events`` set the reply."""
    import services.privacy_mode as privacy_mode

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(privacy_mode, "blocks_remote_models", lambda user_id: False)
    monkeypatch.setattr(
        privacy_mode, "resolve_model_for_request", lambda model, user_id: (model, None)
    )
    monkeypatch.setattr(config, "get_model_config", lambda m: {"tools": False})
    monkeypatch.setattr(
        config, "is_model_enabled", lambda m, *, user_id=None, _privacy_blocks_remote=False: True
    )
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **kw: MagicMock())

    class Env:
        citations: list = []
        events: list = [StreamEvent(type="text", content=ANSWER)]
        answer = ANSWER
        finish: list = []
        match_calls: list = []
        matches: list = [dict(REF)]
        resolved: dict = {}

    e = Env()
    e.finish, e.match_calls = [], []

    def injection(question, history, model, user_id, *, auto_rag_point_ids=None, **kw):
        return ContextInjectionResult(
            messages=history,
            citations=list(e.citations),
            auto_rag_point_ids=auto_rag_point_ids or set(),
        )

    def begin(**kw):
        return conv.TurnIds(
            user_message_id=kw["user_message_id"], assistant_message_id=str(uuid.uuid4())
        )

    def find(user, text):
        e.match_calls.append(text)
        return list(e.matches)

    monkeypatch.setattr(v1_chat, "build_injected_context", injection)
    monkeypatch.setattr(v1_chat, "begin_turn", begin)
    monkeypatch.setattr(v1_chat, "finish_turn", lambda **kw: e.finish.append(kw))
    monkeypatch.setattr(v1_chat, "ask_stream", lambda q, **kw: iter(list(e.events)))
    monkeypatch.setattr(v1_chat, "ask", lambda *a, **kw: e.answer)
    monkeypatch.setattr(v1_chat, "resolve_citation_documents", lambda user, keys: dict(e.resolved))
    monkeypatch.setattr(entity_links, "find_entry_refs", find)
    return e


def _body(saved=True, **extra):
    body = {
        "model": "claude",
        "stream": True,
        "messages": [{"role": "user", "content": "hi"}],
        **extra,
    }
    if saved:
        body["conversation_id"] = str(uuid.uuid4())
        body["user_message_id"] = str(uuid.uuid4())
    return body


def _chunks(resp):
    return [
        json.loads(line.removeprefix("data: "))
        for line in resp.text.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]


def _two_docs(env):
    env.citations = [
        _citation("/mine.pdf", "personal", ANNA),
        _citation("/house.pdf", "shared", "ben"),
    ]
    env.resolved = {
        ("/mine.pdf", "personal", ANNA): 5,
        ("/house.pdf", "shared", "ben"): 6,
    }


# ── B1 ───────────────────────────────────────────────────────────────────────


def test_whose_when_scope_and_owner_then_label_for_the_reader():
    assert v1_chat._whose("personal", "anna", "anna", 1) == "yours"
    assert v1_chat._whose("shared", "ben", "anna", 1) == "household"
    assert v1_chat._whose("system", "x", "anna", 1) == "household"
    assert v1_chat._whose("personal", "ben", "anna", 1) is None
    for scope in ("personal", "shared", "system"):
        assert v1_chat._whose(scope, "anna", "anna", None) is None


# ── B2 / B3 / B17 ────────────────────────────────────────────────────────────


def test_stream_when_two_documents_then_whose_on_first_chunk_and_no_owner_ids(client, env):
    _two_docs(env)
    resp = client.post("/api/v1/chat/completions", json=_body())
    assert resp.status_code == 200
    cits = _chunks(resp)[0]["lumogis"]["context_citations"]
    assert [c["whose"] for c in cits] == ["yours", "household"]
    allowed = set(v1_chat.DocumentCitationDTO.model_fields)
    assert all(set(c) <= allowed for c in cits)
    assert "owner_user_id" not in resp.text and '"ben"' not in resp.text


def test_saved_refs_when_answer_cites_documents_then_whose_is_never_stored(client, env):
    _two_docs(env)
    client.post("/api/v1/chat/completions", json=_body())
    (fin,) = env.finish
    assert fin["source_refs"] and all("whose" not in r for r in fin["source_refs"])


def test_stream_when_chunk_scope_is_stale_then_no_document_and_no_whose(client, env):
    env.citations = [_citation("/house.pdf", "shared", "ben")]
    env.resolved = {}  # unshared since the vector payload was written: no visible shared row
    cits = _chunks(client.post("/api/v1/chat/completions", json=_body()))[0]["lumogis"][
        "context_citations"
    ]
    assert "whose" not in cits[0] and "document_id" not in cits[0]


# ── B4 / B4b / B4c / B5 / B6 / B8 ────────────────────────────────────────────


def test_stream_when_saved_answer_names_an_entry_then_entities_chunk_before_finish(client, env):
    chunks = _chunks(client.post("/api/v1/chat/completions", json=_body()))
    idx = [i for i, c in enumerate(chunks) if "entities" in (c.get("lumogis") or {})]
    assert len(idx) == 1
    assert chunks[idx[0]]["lumogis"]["entities"] == [REF]
    assert chunks[idx[0]]["choices"][0]["finish_reason"] is None
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop" and idx[0] == len(chunks) - 2
    assert env.match_calls == [ANSWER]
    (fin,) = env.finish
    assert fin["entity_refs"] == [REF] and fin["status"] == "complete"


def test_stream_when_answer_is_cut_off_then_entities_still_sent_and_saved(client, env):
    env.events = [StreamEvent(type="text", content=ANSWER), StreamEvent(type="cut_off", content="")]
    chunks = _chunks(client.post("/api/v1/chat/completions", json=_body()))
    assert any((c.get("lumogis") or {}).get("entities") == [REF] for c in chunks)
    assert chunks[-1]["choices"][0]["finish_reason"] == "length"
    (fin,) = env.finish
    assert fin["entity_refs"] == [REF] and fin["cut_off"] is True and fin["status"] == "complete"


def test_legacy_route_when_same_answer_then_no_entities_and_no_whose(env):
    from unittest.mock import patch

    import main

    alice = UserContext(user_id="alice", is_authenticated=True, role="user")
    cit = _citation("/a.pdf", "personal", "alice")

    def fake_stream(*a, **k):
        yield StreamEvent(type="text", content=ANSWER)

    def fake_injection(*a, **k):
        return ContextInjectionResult(messages=[], citations=[cit])

    with patch("routes.chat.get_user", return_value=alice):
        with patch("routes.chat.ask_stream", side_effect=fake_stream):
            with patch("routes.chat.build_injected_context", side_effect=fake_injection):
                with TestClient(main.app) as c:
                    resp = c.post(
                        "/v1/chat/completions",
                        json={
                            "model": "claude",
                            "stream": True,
                            "messages": [{"role": "user", "content": "hello"}],
                        },
                    )
    assert resp.status_code == 200
    assert "Meier" in resp.text  # the answer streamed; the new keys are simply absent
    assert "entities" not in resp.text and "whose" not in resp.text
    # The shared citation dict adds ``whose`` only when the api_v1 route set it.
    from routes.chat import _citation_dict

    assert "whose" not in _citation_dict(cit)
    assert (
        _citation_dict(DocumentCitation(**{**cit.__dict__, "whose": "yours"}))["whose"] == "yours"
    )


def test_stream_when_turn_is_not_saved_then_no_entities_and_matcher_not_called(client, env):
    chunks = _chunks(client.post("/api/v1/chat/completions", json=_body(saved=False)))
    assert not any("entities" in (c.get("lumogis") or {}) for c in chunks)
    assert env.match_calls == []


def test_stream_when_answer_errors_then_no_entities_and_none_saved(client, env):
    env.events = [
        StreamEvent(type="text", content="Dr. Meier"),
        StreamEvent(type="error", content=" boom"),
    ]
    chunks = _chunks(client.post("/api/v1/chat/completions", json=_body()))
    assert not any("entities" in (c.get("lumogis") or {}) for c in chunks)
    (fin,) = env.finish
    assert fin["status"] == "error" and "entity_refs" not in fin
    assert env.match_calls == []


def test_non_stream_when_saved_answer_then_entities_and_whose_present(client, env):
    _two_docs(env)
    resp = client.post("/api/v1/chat/completions", json=_body(stream=False))
    assert resp.status_code == 200
    lumogis = resp.json()["lumogis"]
    assert lumogis["entities"] == [REF]
    assert [c["whose"] for c in lumogis["context_citations"]] == ["yours", "household"]
    (fin,) = env.finish
    assert fin["entity_refs"] == [REF]


def test_non_stream_when_answer_is_empty_then_error_saved_and_matcher_not_called(client, env):
    env.answer = ""
    resp = client.post("/api/v1/chat/completions", json=_body(stream=False))
    assert resp.status_code == 200 and resp.json()["lumogis"]["entities"] is None
    assert env.match_calls == [] and env.finish[0]["status"] == "error"


# ── B9 / B10 / B10b / B11 ────────────────────────────────────────────────────


def test_append_when_body_carries_entity_refs_then_422(client, env):
    resp = client.post(
        f"/api/v1/conversations/{uuid.uuid4()}/messages",
        json={"role": "assistant", "content": "x", "entity_refs": [REF]},
    )
    assert resp.status_code == 422


def _row(**kw):
    base = {
        "message_id": str(uuid.uuid4()),
        "seq": 2,
        "status": "complete",
        "role": "assistant",
        "content": "a",
        "created_at": datetime.now(timezone.utc),
    }
    return {**base, **kw}


def _doc(doc_id, scope, owner):
    return VisibleDocument(
        id=doc_id,
        file_path=f"/{doc_id}.pdf",
        scope=scope,
        owner_user_id=owner,
        chunk_count=1,
        display_name=None,
        file_type="pdf",
    )


def test_read_when_stored_whose_disagrees_then_recomputed_for_the_reader(monkeypatch):
    refs = [
        {"file_path": "/a.pdf", "document_id": 5, "whose": "household"},  # client-written
        {"file_path": "/b.pdf", "whose": "yours"},  # no document id
    ]
    msg = conv._message_from_row(_row(source_refs=refs))
    assert all("whose" not in r for r in msg.source_refs)  # no read path echoes it
    monkeypatch.setattr(
        "services.document_scope.visible_documents",
        lambda user, ids: {5: _doc(5, "personal", "anna")},
    )
    conv._recheck_source_documents(UserContext(user_id="anna"), [msg])
    assert msg.source_refs[0]["whose"] == "yours"
    assert "whose" not in msg.source_refs[1]


def test_append_echo_when_client_wrote_whose_then_response_has_none(monkeypatch):
    row = _row(
        role="assistant",
        source_refs=json.dumps([{"file_path": "/a.pdf", "whose": "household"}]),
    )
    assert "whose" not in conv._message_from_row(row).source_refs[0]


def test_read_when_document_is_no_longer_visible_then_uncounted_and_unlinked(monkeypatch):
    msg = conv._message_from_row(
        _row(source_refs=[{"file_path": "/a.pdf", "document_id": 6, "snippet": "s"}])
    )
    monkeypatch.setattr("services.document_scope.visible_documents", lambda user, ids: {})
    conv._recheck_source_documents(UserContext(user_id="anna"), [msg])
    ref = msg.source_refs[0]
    assert ref["document_id"] is None and "snippet" not in ref and "whose" not in ref


def test_read_when_someone_elses_personal_document_resolves_then_never_counted(monkeypatch):
    msg = conv._message_from_row(_row(source_refs=[{"file_path": "/a.pdf", "document_id": 7}]))
    monkeypatch.setattr(
        "services.document_scope.visible_documents",
        lambda user, ids: {7: _doc(7, "personal", "ben")},
    )
    conv._recheck_source_documents(UserContext(user_id="anna"), [msg])
    assert msg.source_refs[0]["document_id"] is None and "whose" not in msg.source_refs[0]


# ── N3 / N4: saved name hints on read ────────────────────────────────────────


def test_read_when_stored_entity_id_is_not_a_uuid_then_dropped_before_sql(monkeypatch):
    msg = conv._message_from_row(
        _row(entity_refs=[{"entity_id": "x'; DROP", "text": "x"}, dict(REF)])
    )
    assert [r.entity_id for r in msg.entity_refs] == [ENTRY_ID]
    seen = []
    monkeypatch.setattr(
        entity_links, "visible_entity_ids", lambda user, ids: seen.append(list(ids)) or set()
    )
    conv._recheck_entry_refs(UserContext(user_id="anna"), [msg])
    assert seen == [[ENTRY_ID]] and msg.entity_refs is None


def test_read_when_entry_check_raises_then_every_message_reads_none_and_chat_loads(
    monkeypatch, caplog
):
    msgs = [conv._message_from_row(_row(entity_refs=[dict(REF)])) for _ in range(2)]

    def boom(user, ids):
        raise RuntimeError("db down")

    monkeypatch.setattr(entity_links, "visible_entity_ids", boom)
    with caplog.at_level(logging.WARNING):
        conv._recheck_entry_refs(UserContext(user_id="anna"), msgs)
    assert all(m.entity_refs is None for m in msgs) and "RuntimeError" in caplog.text
    assert all(m.content == "a" for m in msgs)


def test_read_when_some_entries_are_hidden_then_only_visible_refs_stay(monkeypatch):
    other = "22222222-2222-4222-9222-222222222222"
    m1 = conv._message_from_row(_row(entity_refs=[dict(REF), {"entity_id": other, "text": "Bo"}]))
    m2 = conv._message_from_row(_row(entity_refs=[{"entity_id": other, "text": "Bo"}]))
    user_msg = conv._message_from_row(_row(role="user", entity_refs=[dict(REF)]))
    calls = []
    monkeypatch.setattr(
        entity_links,
        "visible_entity_ids",
        lambda user, ids: calls.append(sorted(ids)) or {ENTRY_ID},
    )
    conv._recheck_entry_refs(UserContext(user_id="anna"), [m1, m2, user_msg])
    assert len(calls) == 1 and calls[0] == sorted({ENTRY_ID, other})
    assert [r.entity_id for r in m1.entity_refs] == [ENTRY_ID]
    assert m2.entity_refs is None and user_msg.entity_refs is None


# ── B12: the wire fixture Lumogis Web replays ────────────────────────────────


def test_provenance_chunks_match_the_web_fixture(client, env):
    _two_docs(env)
    chunks = _chunks(client.post("/api/v1/chat/completions", json=_body()))
    first = chunks[0]
    ents = next(c for c in chunks if "entities" in (c.get("lumogis") or {}))
    got = {"first": first, "entities": ents}
    for part in got.values():
        for volatile in ("id", "created"):
            part.pop(volatile, None)
    conv_ids = got["first"]["lumogis"]["conversation"]
    for k in conv_ids:
        conv_ids[k] = f"<{k}>"
    if os.environ.get("LUMOGIS_WRITE_FIXTURES") == "1":  # pragma: no cover - maintainer aid
        _FIXTURE.write_text(json.dumps(got, indent=2, sort_keys=True) + "\n")
    assert json.loads(_FIXTURE.read_text()) == got


# ── B14 ──────────────────────────────────────────────────────────────────────


def test_member_export_import_set_lists_entity_refs():
    from services import user_export

    assert "entity_refs" in user_export._JSONB_IMPORT_COLUMNS["web_messages"]


# ── B15: the recorder's end of answer ────────────────────────────────────────


class _Finish:
    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, **kw):
        self.calls.append(kw)


def _source(*items):
    for kind, content in items:
        yield StreamEvent(type=kind, content=content)


def test_recorder_when_client_closes_on_the_entries_chunk_then_complete_with_links():
    fin = _Finish()
    rec = _TurnRecorder(_source(("text", ANSWER)), fin, lambda text: [dict(REF)])
    it = iter(rec)
    seen = []
    for ev in it:
        seen.append(ev.type)
        if ev.type == "entries":
            break  # the browser left on the last chunk
    rec.finalize()
    assert seen == ["text", "entries"]
    assert fin.calls == [
        {"content": ANSWER, "status": "complete", "cut_off": False, "entity_refs": [REF]}
    ]


def test_recorder_when_source_raises_then_no_match_and_no_entries():
    def source():
        yield StreamEvent(type="text", content="Hi")
        raise RuntimeError("provider fell over")

    calls = []
    fin = _Finish()
    rec = _TurnRecorder(source(), fin, lambda t: calls.append(t) or [dict(REF)])
    with pytest.raises(RuntimeError):
        list(rec)
    rec.finalize()
    assert calls == [] and fin.calls[0]["status"] == "error" and "entity_refs" not in fin.calls[0]


def test_recorder_when_finalized_before_the_end_then_matcher_not_called():
    calls = []
    fin = _Finish()
    rec = _TurnRecorder(
        _source(("text", "Hi"), ("text", " there")), fin, lambda t: calls.append(t) or []
    )
    it = iter(rec)
    next(it)
    rec.finalize()
    list(it)
    assert calls == [] and fin.calls[0]["status"] == "stopped"


def test_recorder_when_client_leaves_during_the_match_then_complete_without_links():
    entered, release = threading.Event(), threading.Event()

    def slow_match(text):
        entered.set()
        release.wait(5)
        return [dict(REF)]

    fin = _Finish()
    rec = _TurnRecorder(_source(("text", ANSWER)), fin, slow_match)
    out: list = []
    t = threading.Thread(target=lambda: out.extend(rec))
    t.start()
    assert entered.wait(5)
    rec.finalize()  # the response's close, from another worker thread
    release.set()
    t.join(5)
    assert [e.type for e in out] == ["text"]  # no entries event after the answer was saved
    assert fin.calls == [{"content": ANSWER, "status": "complete", "cut_off": False}]


def test_recorder_when_match_raises_then_answer_saved_complete_and_logged(caplog):
    def boom(text):
        raise RuntimeError("matcher bug")

    fin = _Finish()
    rec = _TurnRecorder(_source(("text", ANSWER)), fin, boom)
    with caplog.at_level(logging.WARNING):
        events = list(rec)
    rec.finalize()
    assert [e.type for e in events] == ["text"]
    assert fin.calls == [{"content": ANSWER, "status": "complete", "cut_off": False}]
    assert "RuntimeError" in caplog.text and "Meier" not in caplog.text


# ── B18: attempt 2 without the column ────────────────────────────────────────


class _FlakyStore:
    def __init__(self):
        self.updates: list[tuple[str, tuple]] = []

    def transaction(self):
        import contextlib

        return contextlib.nullcontext()

    def fetch_one(self, sql, params=None):
        if sql.startswith("UPDATE web_messages"):
            self.updates.append((sql, params))
            if len(self.updates) == 1:
                raise RuntimeError("UndefinedColumn")
            return {"message_id": params[-3]}
        raise AssertionError(sql)

    def execute(self, sql, params=None):
        pass


def test_finish_turn_when_first_attempt_fails_then_second_runs_without_entity_refs(monkeypatch):
    store = _FlakyStore()
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    monkeypatch.setattr(conv, "_FINISH_RETRY_DELAY_S", 0)
    conv.finish_turn(
        user_id="u",
        conversation_id=str(uuid.uuid4()),
        assistant_message_id=str(uuid.uuid4()),
        content=ANSWER,
        status="complete",
        entity_refs=[dict(REF)],
    )
    (sql1, p1), (sql2, p2) = store.updates
    assert "entity_refs" in sql1 and "entity_refs" not in sql2
    assert len(p2) == len(p1) - 1
    assert json.loads(p1[7]) == [REF]  # after source_refs: the saved hints


def test_finish_turn_when_no_hints_then_sql_never_names_the_column(monkeypatch):
    store = _FlakyStore()
    store.updates.append(("seed", ()))  # the first (failing) call is the seed: succeed at once
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    conv.finish_turn(
        user_id="u",
        conversation_id=str(uuid.uuid4()),
        assistant_message_id=str(uuid.uuid4()),
        content="x",
        status="complete",
    )
    assert "entity_refs" not in store.updates[1][0]


# ── the steps of an answer that did not stream ───────────────────────────────

_TOOL_STEP = {"kind": "tool", "tool": "search_files", "label": "Searched your files", "ran": True}


def _ask_with_step(monkeypatch, step):
    def ask(*a, on_step, **kw):
        on_step(dict(step))
        return ANSWER

    monkeypatch.setattr(v1_chat, "ask", ask)


def _everything_read(monkeypatch, env):
    """A web search, saved pages, a searched document and an attached file in one turn."""
    _two_docs(env)
    real = v1_chat._gather

    def gather(*a, **kw):
        return real(*a, **kw)._replace(
            piece_counts={"web": 2},
            web_search_kept=1,
            ctx_attachments=[
                MagicMock(index_path="/house.pdf", source="upload", doc_file_path=None)
            ],
            attachment_report={"a1": "whole"},
        )

    monkeypatch.setattr(v1_chat, "_gather", gather)
    monkeypatch.setattr(
        v1_chat,
        "_finish_web_step",
        lambda web, kept: {"kind": "web", "label": "Searched the web", "ran": True, "count": kept},
    )


def test_non_stream_when_a_tool_ran_then_its_step_is_saved(client, env, monkeypatch):
    _ask_with_step(monkeypatch, _TOOL_STEP)
    assert client.post("/api/v1/chat/completions", json=_body(stream=False)).status_code == 200
    (fin,) = env.finish
    assert fin["steps"] == [_TOOL_STEP]


def test_non_stream_when_things_were_read_then_the_same_steps_as_streamed(client, env, monkeypatch):
    _everything_read(monkeypatch, env)
    assert client.post("/api/v1/chat/completions", json=_body()).status_code == 200
    assert client.post("/api/v1/chat/completions", json=_body(stream=False)).status_code == 200
    streamed, plain = env.finish
    assert [s["label"] for s in streamed["steps"]] == [
        "Searched the web",
        v1_chat.note_links_svc.LABEL_PAGES_USED,
        "Searched your documents",
        "Read your attached files",
    ]
    assert plain["steps"] == streamed["steps"]


def test_non_stream_when_nothing_was_used_then_finish_gets_no_steps(client, env):
    client.post("/api/v1/chat/completions", json=_body(stream=False))
    (fin,) = env.finish
    assert "steps" not in fin


def test_non_stream_when_a_tool_label_is_long_then_it_is_cut(client, env, monkeypatch):
    _ask_with_step(monkeypatch, {**_TOOL_STEP, "label": "x" * 200, "tool": "t" * 200})
    client.post("/api/v1/chat/completions", json=_body(stream=False))
    (fin,) = env.finish
    assert fin["steps"][0]["label"] == "x" * 80
    assert fin["steps"][0]["tool"] == "t" * 128
