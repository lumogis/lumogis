# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Saving how an answer was made: thinking, steps and model (LUM-1013, B8-B10, B16-B20, B24-B25).

Unit lane, no database. Everything that needs a real column, a real CHECK or a real
cascade is in ``tests/integration/test_chat_thinking_live.py`` (I1-I4).

What is NOT claimed here: that Postgres accepts the values (the fake store only shows
which SQL and parameters the writer sends, and fails the way a CHECK violation fails);
that the browser shows them (Vitest and Playwright); or that a model's thinking is any
good. What IS proved: the recorder's caps, that the display columns can never cost the
answer, that the readers parse what the writer saves, and that thinking stays out of
every path that feeds a summary, a seed, memory or the graph (B8, B9) and out of reach
of any other member (B10).
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from models.api_v1 import STEPS_MAX
from models.api_v1 import THINKING_MAX_CHARS
from models.api_v1 import ChatMessageDTO
from models.api_v1 import ConversationContinueRequest
from models.api_v1 import DocumentCitationDTO
from models.api_v1 import MessageStep
from models.memory import SessionSummary
from models.sessions import ChatSummaryPayload
from models.stream import StreamEvent
from pydantic import ValidationError
from routes.api_v1 import chat as v1_chat
from routes.api_v1.chat import _EMPTY_ANSWER_TEXT
from routes.api_v1.chat import _documents_steps
from routes.api_v1.chat import _TurnRecorder
from services.batch_handlers import chat_summary as handler_mod
from services.batch_handlers import session_end as session_end_mod
from services.conversations import SummaryNotReadyError
from tests.sessions_memory_store import SessionsMemoryMetadataStore

import config
from services import conversations as conv
from services import user_export

NOW = dt.datetime.now(dt.timezone.utc)

# ── the recorder (B16) ───────────────────────────────────────────────────────


def _ev(kind, content="", data=None):
    return StreamEvent(type=kind, content=content, data=data)


class _Finish:
    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, **kw):
        self.calls.append(kw)


def _record(*events):
    fin = _Finish()
    rec = _TurnRecorder(iter(events), fin)
    list(rec)
    rec.finalize()
    (call,) = fin.calls
    return call


STEP = {
    "kind": "tool",
    "label": "Searched your files",
    "tool": "search_files",
    "write": False,
    "ran": True,
}


def test_turn_recorder_saves_the_same_with_and_without_an_action_started_event():
    rest = (_ev("step", "", STEP), _ev("text", "Done."))
    assert _record(_ev("action_started"), *rest) == _record(*rest)


def test_turn_recorder_saves_thinking_steps_model():
    call = _record(
        _ev("model", "other-model"),
        _ev("thinking", "Let me "),
        _ev("step", "", STEP),
        _ev("thinking", "think."),
        _ev("text", "The answer"),
    )
    assert call == {
        "content": "The answer",  # text only: thinking never joins the answer
        "status": "complete",
        "cut_off": False,
        "thinking": "Let me think.",
        "steps": [STEP],
        "model": "other-model",
    }


def test_turn_recorder_plain_turn_calls_finish_as_before():
    assert _record(_ev("text", "Hi")) == {"content": "Hi", "status": "complete", "cut_off": False}


def test_recorder_caps_thinking_and_marks_the_cut():
    call = _record(_ev("thinking", "t" * 40_000), _ev("text", "a"))
    assert call["thinking"] == "t" * THINKING_MAX_CHARS + "…"
    assert len(call["thinking"]) == THINKING_MAX_CHARS + 1  # what migration 093 allows


def test_recorder_caps_thinking_across_many_deltas():
    call = _record(*[_ev("thinking", "t" * 1000) for _ in range(40)], _ev("text", "a"))
    assert call["thinking"] == "t" * THINKING_MAX_CHARS + "…"


def test_recorder_thinking_at_exactly_the_cap_has_no_ellipsis():
    call = _record(_ev("thinking", "t" * THINKING_MAX_CHARS), _ev("text", "a"))
    assert call["thinking"] == "t" * THINKING_MAX_CHARS


def test_recorder_caps_steps():
    steps = [{**STEP, "tool": f"t{i}"} for i in range(25)]
    call = _record(*[_ev("step", "", s) for s in steps], _ev("text", "a"))
    assert call["steps"] == steps[:STEPS_MAX]


def test_recorder_whitespace_only_thinking_is_not_saved():
    call = _record(_ev("thinking", " \n\t "), _ev("text", "a"))
    assert "thinking" not in call


def test_recorder_cuts_a_long_label_to_80_and_a_long_tool_to_128():
    call = _record(
        _ev("step", "", {**STEP, "label": "L" * 200, "tool": "T" * 300}), _ev("text", "a")
    )
    assert call["steps"][0]["label"] == "L" * 80
    assert call["steps"][0]["tool"] == "T" * 128
    MessageStep.model_validate(call["steps"][0])  # what was kept is a valid step


def test_recorder_ignores_a_step_without_a_dict():
    call = _record(_ev("step", "oops", None), _ev("text", "a"))
    assert "steps" not in call


def test_recorder_stop_mid_stream_keeps_thinking_and_steps_so_far():
    fin = _Finish()
    rec = _TurnRecorder(
        iter(
            [
                _ev("thinking", "so far"),
                _ev("step", "", STEP),
                _ev("text", "par"),
                _ev("text", "tial"),
            ]
        ),
        fin,
    )
    it = iter(rec)
    for _ in range(3):
        next(it)
    rec.finalize()  # Stop before the end
    (call,) = fin.calls
    assert (call["status"], call["content"]) == ("stopped", "par")
    assert call["thinking"] == "so far" and call["steps"] == [STEP]


def test_recorder_stop_while_still_thinking_saves_thinking_with_no_answer():
    fin = _Finish()
    rec = _TurnRecorder(iter([_ev("thinking", "hmm"), _ev("text", "never read")]), fin)
    next(iter(rec))
    rec.finalize()
    (call,) = fin.calls
    assert call["status"] == "stopped" and call["content"] == "" and call["thinking"] == "hmm"


def test_recorder_thinking_then_empty_answer_is_a_saved_error_with_the_thinking():
    call = _record(_ev("thinking", "I thought a lot"))
    assert (call["status"], call["content"]) == ("error", _EMPTY_ANSWER_TEXT)
    assert call["thinking"] == "I thought a lot"


def test_recorder_late_display_events_after_finalize_are_dropped():
    fin = _Finish()
    rec = _TurnRecorder(
        iter([_ev("text", "Hi"), _ev("thinking", "late"), _ev("step", "", STEP)]), fin
    )
    it = iter(rec)
    next(it)
    rec.finalize()
    list(it)
    assert fin.calls == [{"content": "Hi", "status": "stopped", "cut_off": False}]


# ── finish_turn against a fake store (B16b, B18) ─────────────────────────────


class _FakeStore:
    """The ``metadata_store`` surface ``_finish_turn`` uses.

    ``reject_display`` fails the way Postgres does when a display column is refused (a
    ``CheckViolation`` raised by the UPDATE, after which the transaction rolls back), so
    the writer's second attempt is tested against a store that really refuses the first.
    """

    def __init__(self, *, reject_display: bool = False):
        self.reject_display = reject_display
        self.updates: list[tuple[str, tuple]] = []
        self.rollbacks = 0
        self.commits = 0
        self.other: list[tuple[str, tuple]] = []

    @contextmanager
    def transaction(self):
        try:
            yield
        except Exception:
            self.rollbacks += 1
            raise
        else:
            self.commits += 1

    def fetch_one(self, sql, params=None):
        from psycopg2 import errors as pg_errors

        self.updates.append((sql, params))
        thinking, steps = params[3], params[4]
        if self.reject_display and (thinking is not None or steps is not None):
            raise pg_errors.CheckViolation("web_messages_thinking_len")
        return {"message_id": params[7]}

    def execute(self, sql, params=None):
        self.other.append((sql, params))


@pytest.fixture
def store(monkeypatch):
    s = _FakeStore()
    monkeypatch.setitem(config._instances, "metadata_store", s)
    monkeypatch.setattr(conv, "_FINISH_RETRY_DELAY_S", 0)
    return s


def _finish(**kw):
    conv.finish_turn(
        user_id="u",
        conversation_id=str(uuid.uuid4()),
        assistant_message_id=str(uuid.uuid4()),
        content=kw.pop("content", "the answer"),
        status=kw.pop("status", "complete"),
        **kw,
    )


def test_finish_turn_writes_thinking_steps_model(store):
    _finish(thinking="my reasoning", steps=[STEP], model="other")
    (sql, params) = store.updates[0]
    assert "thinking = %s" in sql and "steps = %s::jsonb" in sql
    assert "model = COALESCE(%s, model)" in sql
    # parameterised: no value is formatted into the statement
    for value in ("my reasoning", "other", "the answer", "search_files"):
        assert value not in sql
    content, status, cut_off, thinking, steps, model = params[:6]
    assert (content, status, cut_off) == ("the answer", "complete", False)
    assert thinking == "my reasoning" and model == "other"
    assert json.loads(steps) == [MessageStep.model_validate(STEP).model_dump()]
    assert store.commits == 1


def test_finish_turn_without_display_data_writes_nulls_and_keeps_the_model(store):
    _finish()
    (sql, params) = store.updates[0]
    assert params[3] is None and params[4] is None and params[5] is None
    assert "COALESCE(%s, model)" in sql  # None keeps the saved model


def test_finish_turn_saves_answer_when_display_columns_fail(store):
    store.reject_display = True
    _finish(thinking="reasoning", steps=[STEP], model="other")
    assert len(store.updates) == 2
    first, second = store.updates[0][1], store.updates[1][1]
    assert first[3] == "reasoning" and first[4] is not None
    # the retry saves the same answer without the display columns
    assert second[3] is None and second[4] is None
    assert second[:3] == first[:3] == ("the answer", "complete", False)
    assert store.rollbacks == 1 and store.commits == 1
    assert second[5] == "other"  # the model is not a display column: it is still saved


@pytest.mark.parametrize(("steps", "kept_local"), [([STEP], True), (None, False)])
def test_finish_turn_when_steps_are_lost_then_the_answer_stays_home(store, steps, kept_local):
    store.reject_display = True
    _finish(thinking="reasoning", steps=steps)
    assert len(store.updates) == 2
    saved = store.updates[1][1]
    assert saved[4] is None
    assert saved[7] is kept_local  # route_kept_local_seen


def test_finish_turn_strips_nul_from_thinking_and_steps(store):
    _finish(thinking="a\x00b", steps=[{**STEP, "label": "x\x00y"}])
    params = store.updates[0][1]
    assert params[3] == "ab"
    assert "\x00" not in params[4] and json.loads(params[4])[0]["label"] == "xy"


def test_finish_turn_drops_a_non_serialisable_step_and_keeps_the_rest(store):
    good = {**STEP, "tool": "keep_me"}
    bad = {**STEP, "count": object()}  # fails MessageStep validation and json encoding
    _finish(steps=[bad, good, "not a dict"])  # type: ignore[list-item]
    saved = json.loads(store.updates[0][1][4])
    assert [s["tool"] for s in saved] == ["keep_me"]


def test_finish_turn_all_steps_bad_saves_no_steps(store):
    _finish(steps=[{"kind": "x", "label": "bad kind"}])
    assert store.updates[0][1][4] is None


def test_finish_turn_whitespace_thinking_saves_null_and_caps_steps(store):
    _finish(thinking="  \n ", steps=[dict(STEP) for _ in range(25)])
    params = store.updates[0][1]
    assert params[3] is None
    assert len(json.loads(params[4])) == STEPS_MAX


def test_finish_turn_never_raises_when_both_attempts_fail(store, monkeypatch):
    def boom(sql, params=None):
        raise RuntimeError("db down")

    monkeypatch.setattr(store, "fetch_one", boom)
    _finish(thinking="t")  # logs ids only and gives up


# ── readers (B19) ────────────────────────────────────────────────────────────


def _row(**extra):
    return {
        "message_id": uuid.uuid4(),
        "seq": 2,
        "status": "complete",
        "role": "assistant",
        "content": "answer",
        "created_at": NOW,
        "model": "m",
        "source_refs": None,
        "action_proposal_id": None,
        **extra,
    }


def test_message_from_row_parses_steps():
    row = _row(
        thinking="why",
        steps=[STEP, {"kind": "x", "label": "invalid kind"}, {"kind": "tool", "label": "L" * 81}],
    )
    msg = conv._message_from_row(row)
    assert msg.thinking == "why"
    assert [s.tool for s in msg.steps] == ["search_files"]  # invalid entries dropped


def test_message_from_row_parses_steps_from_a_json_string():
    msg = conv._message_from_row(_row(steps=json.dumps([STEP])))
    assert msg.steps is not None and msg.steps[0].label == "Searched your files"
    assert conv._message_from_row(_row(steps="{not json")).steps is None
    assert conv._message_from_row(_row(steps='{"kind": "tool"}')).steps is None  # not a list


def test_message_from_row_null_and_empty_display_columns():
    msg = conv._message_from_row(_row(thinking=None, steps=None))
    assert msg.thinking is None and msg.steps is None
    assert conv._message_from_row(_row(thinking="")).thinking is None
    assert conv._message_from_row(_row(steps=[])).steps is None
    assert conv._message_from_row(_row(steps=[{"kind": "x"}])).steps is None  # all invalid
    assert conv._message_from_row(_row()).thinking is None  # an old row with no such key


def test_parse_steps_caps_at_the_limit():
    parsed = conv._parse_steps([dict(STEP) for _ in range(30)])
    assert parsed is not None and len(parsed) == STEPS_MAX


def test_what_the_writer_saves_the_reader_returns(store):
    steps_in = [STEP, {"kind": "documents", "label": "Searched your documents", "count": 2}]
    _finish(thinking="t", steps=steps_in)
    saved = store.updates[0][1][4]
    out = conv._parse_steps(saved)
    assert out is not None and [s.kind for s in out] == ["tool", "documents"]
    assert out[1].count == 2


# ── documents steps (B17, B17b) ──────────────────────────────────────────────


def _dto(path, doc_id=None, idx=0):
    return DocumentCitationDTO(
        chunk_index=idx, file_path=path, score=0.5, score_kind="rerank", document_id=doc_id
    )


def test_documents_step_distinct_count():
    cites = [_dto("a.pdf", 1, 0), _dto("a.pdf", 1, 1), _dto("b.pdf", 2, 0)]
    assert _documents_steps(cites, set()) == [
        {"kind": "documents", "label": "Searched your documents", "count": 2}
    ]


def test_documents_step_counts_unlinked_citations_by_path():
    cites = [_dto("a.pdf", None, 0), _dto("a.pdf", None, 1), _dto("b.pdf", None, 0)]
    assert _documents_steps(cites, set())[0]["count"] == 2


def test_no_citations_means_no_documents_step():
    assert _documents_steps([], set()) == []
    assert _documents_steps(None, {"x"}) == []  # type: ignore[arg-type]


def test_documents_steps_split_attachments():
    cites = [_dto("/store/att1.pdf"), _dto("a.pdf", 1, 0), _dto("b.pdf", 2, 0), _dto("a.pdf", 1, 1)]
    assert _documents_steps(cites, {"/store/att1.pdf"}) == [
        {"kind": "documents", "label": "Searched your documents", "count": 2},
        {"kind": "documents", "label": "Read your attached files", "count": 1},
    ]


def test_a_file_looked_up_by_its_name_has_its_own_step():
    named = _dto("cv.pdf", 7).model_copy(update={"chunk_index": None, "score_kind": "name"})
    assert _documents_steps([named, _dto("a.pdf", 1)], set()) == [
        {"kind": "documents", "label": "Looked up files by name", "count": 1},
        {"kind": "documents", "label": "Searched your documents", "count": 1},
    ]


def test_C7_a_split_library_attachment_counts_as_attached():
    """LUM-1030: a Library row has no ``stored_path``; its scoped citations carry the document's
    path, so ``attachment_paths`` is built from ``index_path`` and they read "Read your
    attached files", not "Searched your documents"."""
    from datetime import datetime
    from datetime import timezone

    from services.chat_attachments import TurnAttachment

    def _att(**kw):
        base = dict(
            id="a1",
            filename="x.pdf",
            kind="document",
            stored_path=None,
            stored_suffix=".pdf",
            mime_type="application/pdf",
            text="t",
            text_truncated=False,
            current=True,
            created_at=datetime.now(timezone.utc),
        )
        return TurnAttachment(**{**base, **kw})

    library = _att(source="library", document_id=3, doc_file_path="/u/b/x.pdf")
    upload = _att(id="a2", stored_path="/u/a/up.pdf")
    assert library.index_path == "/u/b/x.pdf" and upload.index_path == "/u/a/up.pdf"
    assert _att(source="library", document_id=3).index_path is None

    paths = {a.index_path for a in [library, upload] if a.index_path}
    steps = _documents_steps([_dto("/u/b/x.pdf", 3, 0), _dto("/u/b/x.pdf", 3, 1)], paths, 1)
    assert [(s["label"], s["count"]) for s in steps] == [("Read your attached files", 1)]


def test_documents_steps_attachments_only():
    cites = [_dto("/s/1.pdf", None, 0), _dto("/s/1.pdf", None, 1), _dto("/s/2.pdf")]
    assert _documents_steps(cites, {"/s/1.pdf", "/s/2.pdf"}) == [
        {"kind": "documents", "label": "Read your attached files", "count": 2}
    ]


def test_every_documents_step_label_fits_a_message_step():
    for step in _documents_steps([_dto("/s/1"), _dto("a", 1)], {"/s/1"}):
        MessageStep.model_validate(step)


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def chat_env(monkeypatch):
    import services.privacy_mode as privacy_mode
    from models.context_injection import ContextInjectionResult
    from models.context_injection import DocumentCitation

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(privacy_mode, "blocks_remote_models", lambda user_id: False)
    monkeypatch.setattr(
        privacy_mode, "resolve_model_for_request", lambda model, user_id: (model, None)
    )
    monkeypatch.setattr(config, "get_model_config", lambda m: {"tools": False})
    monkeypatch.setattr(
        config, "is_model_enabled", lambda m, *, user_id=None, _privacy_blocks_remote=False: True
    )
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **kw: SimpleNamespace())

    def cite(path, idx):
        return DocumentCitation(
            chunk_index=idx,
            file_path=path,
            score=0.5,
            score_kind="rerank",
            snippet="s",
            owner_user_id="default",
            scope="personal",
        )

    def inject(question, history, model, user_id, *, auto_rag_point_ids=None, **kw):
        return ContextInjectionResult(
            messages=history,
            citations=[cite("a.pdf", 0), cite("a.pdf", 1), cite("b.pdf", 0)],
            auto_rag_point_ids=auto_rag_point_ids or set(),
        )

    monkeypatch.setattr(v1_chat, "build_injected_context", inject)
    monkeypatch.setattr(
        v1_chat,
        "resolve_citation_documents",
        lambda user, keys: {
            ("a.pdf", "personal", "default"): 1,
            ("b.pdf", "personal", "default"): 2,
        },
    )
    calls: dict = {"finish": []}

    def begin(**kw):
        return conv.TurnIds(
            user_message_id=kw["user_message_id"], assistant_message_id=str(uuid.uuid4())
        )

    def ask_stream(question, **kw):
        calls["ask_kw"] = kw
        yield StreamEvent(type="step", content="", data=STEP)
        yield StreamEvent(type="text", content="Hello")

    monkeypatch.setattr(v1_chat, "begin_turn", begin)
    monkeypatch.setattr(v1_chat, "finish_turn", lambda **kw: calls["finish"].append(kw))
    monkeypatch.setattr(v1_chat, "ask_stream", ask_stream)
    return calls


def _sse(resp):
    return [
        json.loads(line.removeprefix("data: "))
        for line in resp.text.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]


def _body(**extra):
    return {
        "model": "claude",
        "stream": True,
        "messages": [{"role": "user", "content": "hi"}],
        **extra,
    }


def test_documents_step_comes_before_any_text_and_is_saved(client, chat_env):
    ids = {
        "conversation_id": str(uuid.uuid4()),
        "user_message_id": str(uuid.uuid4()),
        "after_message_id": str(uuid.uuid4()),
    }
    resp = client.post("/api/v1/chat/completions", json=_body(**ids))
    assert resp.status_code == 200
    chunks = _sse(resp)
    kinds = []
    for c in chunks[1:]:
        if (c.get("lumogis") or {}).get("step"):
            kinds.append(("step", c["lumogis"]["step"]["label"]))
        elif c["choices"][0]["delta"].get("content"):
            kinds.append(("text", c["choices"][0]["delta"]["content"]))
    assert kinds == [
        ("step", "Searched your documents"),  # first: before any text chunk
        ("step", "Searched your files"),  # the loop's own step
        ("text", "Hello"),
    ]
    assert chunks[1]["lumogis"]["step"]["count"] == 2  # a.pdf twice + b.pdf: two documents
    (fin,) = chat_env["finish"]
    assert fin["steps"] == [
        {"kind": "documents", "label": "Searched your documents", "count": 2},
        STEP,
    ]
    assert fin["content"] == "Hello"  # steps never join the answer
    assert chat_env["ask_kw"]["thinking"] is True  # Lumogis Web asks the model to think


def test_unsaved_turn_streams_the_documents_step_too(client, chat_env):
    resp = client.post("/api/v1/chat/completions", json=_body())
    assert (_sse(resp)[1]["lumogis"]["step"]["label"]) == "Searched your documents"
    assert chat_env["finish"] == []


# ── B20: import wraps the jsonb columns ──────────────────────────────────────


class _SpyMeta:
    def __init__(self):
        self.calls: list[tuple[str, tuple]] = []

    def execute(self, sql, params=None):
        self.calls.append((sql, params))


def test_import_wraps_jsonb_columns():
    from psycopg2.extras import Json

    meta = _SpyMeta()
    row = {
        "message_id": str(uuid.uuid4()),
        "conversation_id": str(uuid.uuid4()),
        "user_id": "new",
        "role": "assistant",
        "content": "a",
        "thinking": "plain text",
        "source_refs": [{"a": 1}],
        "steps": [STEP],
    }
    inserted, skipped = user_export._insert_rows_for_table(meta, "web_messages", [row])
    assert (inserted, skipped) == (1, 0)
    (sql, values) = meta.calls[0]
    cols = [c.strip() for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")]
    got = dict(zip(cols, values))
    assert isinstance(got["source_refs"], Json) and got["source_refs"].adapted == [{"a": 1}]
    assert isinstance(got["steps"], Json) and got["steps"].adapted == [STEP]
    assert got["thinking"] == "plain text"  # TEXT: untouched
    assert got["content"] == "a"


def test_import_leaves_null_jsonb_alone_and_other_tables_untouched():
    from psycopg2.extras import Json

    meta = _SpyMeta()
    user_export._insert_rows_for_table(
        meta,
        "web_messages",
        [{"message_id": "m", "user_id": "n", "source_refs": None, "steps": None}],
    )
    assert all(v is None or not isinstance(v, Json) for v in meta.calls[0][1])

    meta = _SpyMeta()
    user_export._insert_rows_for_table(
        meta,
        "sessions",
        [{"session_id": "s", "user_id": "n", "topics": ["a", "b"], "source_refs": [{"a": 1}]}],
    )
    values = meta.calls[0][1]
    assert not any(isinstance(v, Json) for v in values)
    assert ["a", "b"] in values  # a list on another table is passed as it always was


# ── B8: the summary transcript never reads thinking ──────────────────────────


class _TranscriptStore:
    """Returns every column a row has, thinking included: it is the SQL that must refuse it."""

    def __init__(self, rows):
        self.rows = rows
        self.sql: list[str] = []

    def fetch_one(self, sql, params=None):
        self.sql.append(sql)
        return {"current_leaf_id": None, "summarised_through_seq": 0}

    def fetch_all(self, sql, params=None):
        self.sql.append(sql)
        if "parent_message_id" in sql:  # the narrow tree read (LUM-1014): no content
            prev = None
            out = []
            for r in self.rows:
                out.append(
                    {
                        "message_id": r["message_id"],
                        "parent_message_id": prev,
                        "seq": r["seq"],
                        "role": r["role"],
                        "status": r["status"],
                        "created_at": r["created_at"],
                    }
                )
                prev = r["message_id"]
            return out
        # The content read for the path ids. Like the real query it selects only the columns
        # the SQL names; the rows here carry thinking too, so the SQL text is what is checked.
        return self.rows

    def execute(self, sql, params=None):
        self.sql.append(sql)


def _transcript_rows():
    old = NOW - dt.timedelta(hours=1)
    return [
        {
            "message_id": "00000000-0000-0000-0000-000000000001",
            "seq": 1,
            "role": "user",
            "content": "What is 17*23?",
            "status": "complete",
            "created_at": old,
        },
        {
            "message_id": "00000000-0000-0000-0000-000000000002",
            "seq": 2,
            "role": "assistant",
            "content": "391",
            "status": "complete",
            "created_at": old,
            "thinking": "SECRET reasoning",
            "steps": [STEP],
        },
    ]


def test_summary_transcript_sql_selects_no_thinking(monkeypatch):
    s = _TranscriptStore(_transcript_rows())
    monkeypatch.setitem(config._instances, "metadata_store", s)
    t = conv.load_transcript_for_summary("u", str(uuid.uuid4()))
    assert t.messages == [
        {"role": "user", "content": "What is 17*23?"},
        {"role": "assistant", "content": "391"},
    ]
    selects = [q for q in s.sql if "web_messages" in q]
    assert selects, "the transcript read must be a web_messages SELECT"
    for q in selects:
        assert "thinking" not in q.lower() and "SELECT *" not in q
    # Steps are read to know an answer about the house (LUM-908); none reaches the transcript.
    assert "steps" not in repr(t)
    assert "SECRET" not in repr(t)


def test_summary_transcript_never_reads_thinking_into_the_prompt(monkeypatch):
    """B8: the real ``chat_summary`` handler with the real transcript reader; the fake
    summariser records what it is given, and the row's thinking is nowhere in it."""
    s = _TranscriptStore(_transcript_rows())
    monkeypatch.setitem(config._instances, "metadata_store", s)
    seen: dict = {"summarise": [], "extract": []}

    monkeypatch.setattr(handler_mod, "session_summary_model", lambda uid: "llama")
    monkeypatch.setattr(handler_mod, "_stored_entity_ids", lambda u, sid: [])
    monkeypatch.setattr("services.memory_purge.is_conversation_purged", lambda **kw: False)
    # This store answers every ``fetch_one`` with a leaf row, which the owner rule (LUM-1139)
    # would read as someone else's row; the owner rule is not what this test is about.
    monkeypatch.setattr("services.conversations.assert_writable_conversation_id", lambda u, c: None)

    def summarise(messages, session_id=None, *, user_id=None):
        seen["summarise"].append(messages)
        return SessionSummary(
            session_id=session_id, summary="391 is the product.", topics=["maths"]
        )

    def extract(text, *, user_id=None):
        seen["extract"].append(text)
        return []

    monkeypatch.setattr(session_end_mod, "summarize_session", summarise)
    monkeypatch.setattr(session_end_mod, "extract_entities", extract)
    monkeypatch.setattr(session_end_mod, "store_entities", lambda *a, **k: [])
    monkeypatch.setattr(session_end_mod, "store_session", lambda *a, **k: None)
    import hooks

    monkeypatch.setattr(hooks, "fire_background", lambda *a, **k: None)

    handler_mod.handle(
        user_id="u", payload=ChatSummaryPayload(session_id=str(uuid.uuid4())), job_id=1
    )

    assert seen["summarise"], "the summariser must have run"
    assert "SECRET" not in repr(seen)
    assert seen["summarise"][0][1] == {"role": "assistant", "content": "391"}


# ── B9: a continue seed never carries thinking ───────────────────────────────


def _detail(summary: str = "The chat summary.") -> conv.ConversationDetail:
    msgs = [
        conv._message_from_row(_row(role="user", seq=1, content="What is 17*23?", model=None)),
        conv._message_from_row(
            _row(content="391", thinking="SECRET reasoning", steps=[STEP], seq=2)
        ),
    ]
    return conv.ConversationDetail(
        conversation_id=str(uuid.uuid4()),
        title="t",
        summary=summary,
        topics=["maths"],
        entities=[],
        ended_at=NOW,
        scope="personal",
        messages=msgs,
    )


def test_continue_seed_never_contains_thinking():
    detail = _detail()
    verbatim = conv.build_continue_seed(detail)
    assert [m.content for m in verbatim] == ["What is 17*23?", "391"]
    summary = conv.build_continue_seed(detail, summary_only=True)
    for seed in (verbatim, summary):
        blob = json.dumps([m.model_dump() for m in seed])
        assert "SECRET" not in blob and "Searched your files" not in blob
        assert all(set(m.model_dump()) == {"role", "content"} for m in seed)


def test_summary_only_seed_text():
    (m,) = conv.build_continue_seed(_detail(), summary_only=True)
    assert m.role == "user"
    assert m.content.startswith("[Prior conversation context]\nSummary: The chat summary.")
    assert "Topics: maths" in m.content


def test_summary_only_with_no_summary_is_not_ready():
    for empty in ("", "  \n "):
        with pytest.raises(SummaryNotReadyError):
            conv.build_continue_seed(_detail(empty), summary_only=True)
    # the default path still falls back to what it always did
    assert conv.build_continue_seed(_detail("")) != []


# ── B24 / B25 / B10: the routes, on the in-memory store ──────────────────────


@pytest.fixture
def sessions_ms():
    st = SessionsMemoryMetadataStore()
    config._instances["metadata_store"] = st
    return st


@pytest.fixture
def api(sessions_ms):
    import main

    with TestClient(main.app) as c:
        yield c


def _session(st, *, user_id="default", scope="personal", summary="First line title\nMore text"):
    sid = str(uuid.uuid4())
    st.sessions[sid] = {
        "session_id": uuid.UUID(sid),
        "summary": summary,
        "topics": ["a"],
        "entities": [],
        "entity_ids": [],
        "user_id": user_id,
        "scope": scope,
        "updated_at": NOW,
    }
    return sid


def _saved_chat(st, sid, *, user_id="default", thinking="SECRET reasoning"):
    st.web_conversations[f"{sid}:{user_id}"] = {
        "conversation_id": uuid.UUID(sid),
        "user_id": user_id,
        "title": "Chat",
        "model": "m",
        "message_count": 2,
        "updated_at": NOW,
    }
    for seq, (role, content) in enumerate((("user", "What is 17*23?"), ("assistant", "391")), 1):
        mid = str(uuid.uuid4())
        st.web_messages[mid] = {
            "message_id": uuid.UUID(mid),
            "conversation_id": uuid.UUID(sid),
            "user_id": user_id,
            "role": role,
            "content": content,
            "model": "m",
            "seq": seq,
            "status": "complete",
            "created_at": NOW,
            **({"thinking": thinking, "steps": [STEP]} if role == "assistant" else {}),
        }


def test_continue_summary_only(api, sessions_ms):
    sid = _session(sessions_ms)
    _saved_chat(sessions_ms, sid)

    resp = api.post(f"/api/v1/conversations/{sid}/continue", json={"summary_only": True})
    assert resp.status_code == 200
    seeds = resp.json()["seed_messages"]
    assert len(seeds) == 1 and seeds[0]["role"] == "user"
    assert seeds[0]["content"].startswith("[Prior conversation context]\nSummary: ")
    assert "SECRET" not in resp.text

    # false, no body and an empty body: the verbatim transcript, as before
    for kwargs in ({"json": {"summary_only": False}}, {}, {"json": {}}):
        resp = api.post(f"/api/v1/conversations/{sid}/continue", **kwargs)
        assert resp.status_code == 200
        assert [m["content"] for m in resp.json()["seed_messages"]] == ["What is 17*23?", "391"]
        assert "SECRET" not in resp.text


def test_continue_summary_only_with_no_summary_is_409(api, sessions_ms):
    sid = str(uuid.uuid4())  # a web-only chat: saved messages, no summary yet
    _saved_chat(sessions_ms, sid)
    resp = api.post(f"/api/v1/conversations/{sid}/continue", json={"summary_only": True})
    assert resp.status_code == 409
    assert resp.json()["detail"] == {"error": "summary_not_ready"}
    # without summary_only the same chat still continues verbatim
    assert api.post(f"/api/v1/conversations/{sid}/continue").status_code == 200


def test_continue_summary_only_other_members_chat_is_404(api, sessions_ms):
    sid = _session(sessions_ms, user_id="alice")
    _saved_chat(sessions_ms, sid, user_id="alice")
    for body in ({"summary_only": True}, {"summary_only": False}):
        resp = api.post(f"/api/v1/conversations/{sid}/continue", json=body)
        assert resp.status_code == 404
        assert resp.json()["detail"]["error"] == "conversation_not_found"


def test_continue_request_rejects_unknown_field(api, sessions_ms):
    with pytest.raises(ValidationError):
        ConversationContinueRequest.model_validate({"summary_only": True, "thinking": True})
    assert ConversationContinueRequest().summary_only is False
    sid = _session(sessions_ms)
    resp = api.post(
        f"/api/v1/conversations/{sid}/continue", json={"summary_only": True, "bogus": 1}
    )
    assert resp.status_code == 422


def test_thinking_reaches_only_its_owner(api, sessions_ms):
    """B10: the owner reads thinking and steps back; no other member can."""
    sid = _session(sessions_ms)  # the caller's own
    _saved_chat(sessions_ms, sid)
    own = api.get(f"/api/v1/conversations/{sid}")
    assert own.status_code == 200
    assistant = own.json()["messages"][-1]
    assert assistant["thinking"] == "SECRET reasoning"
    assert assistant["steps"][0]["label"] == "Searched your files"

    other = _session(sessions_ms, user_id="alice")
    _saved_chat(sessions_ms, other, user_id="alice")
    resp = api.get(f"/api/v1/conversations/{other}")
    assert resp.status_code == 404
    assert "SECRET" not in resp.text


def test_a_household_shared_projection_returns_no_messages(api, sessions_ms):
    sid = _session(sessions_ms, user_id="alice", scope="shared", summary="Shared summary")
    _saved_chat(sessions_ms, sid, user_id="alice")  # alice's own thinking, same id
    resp = api.get(f"/api/v1/conversations/{sid}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["messages"] == []
    assert body["is_owner"] is False and body["read_only"] is True
    assert "SECRET" not in resp.text


# ── characters Postgres refuses (LUM-1188) ───────────────────────────────────


def test_finish_turn_sends_only_storable_values_on_the_first_attempt(store):
    eid = str(uuid.uuid4())
    _finish(
        content="hel\x00lo \ud83d",
        model="lla\x00ma",
        source_refs=[{"snippet": "a\x00b\ud83d"}],
        thinking="th\x00ink\ud83d",
        steps=[{**STEP, "label": "La\x00b\ud83d"}],
        entity_refs=[{"entity_id": eid, "text": "An\x00na\ud83d"}],
    )
    assert len(store.updates) == 1
    params = store.updates[0][1]
    content, _status, _cut, thinking, steps, model, refs, entities = params[:8]
    assert (content, model, thinking) == ("hello \ufffd", "llama", "think\ufffd")
    assert json.loads(refs) == [{"snippet": "ab\ufffd"}]
    assert json.loads(steps)[0]["label"] == "Lab\ufffd"
    # The hint is kept: hints are matched by their text.
    assert json.loads(entities) == [{"entity_id": eid, "text": "Anna\ufffd"}]


class _BeginStore:
    """What ``begin_turn`` asks of the store for a new chat; keeps every written parameter."""

    def __init__(self):
        self.written: list[tuple[str, tuple]] = []

    @contextmanager
    def transaction(self):
        yield

    def fetch_one(self, sql, params=None):
        if "FOR UPDATE" in sql:
            return {
                "user_id": "u",
                "message_count": 0,
                "title": "",
                "title_set_by_user": False,
                "current_leaf_id": None,
            }
        return None

    def execute(self, sql, params=None):
        self.written.append((sql, params))


def test_begin_turn_writes_a_clean_question_title_seed_and_label_list(monkeypatch):
    s = _BeginStore()
    monkeypatch.setitem(config._instances, "metadata_store", s)
    monkeypatch.setattr(conv, "_LIVE_ANSWERS", set())
    conv.begin_turn(
        user_id="u",
        conversation_id=str(uuid.uuid4()),
        user_message_id=str(uuid.uuid4()),
        after_message_id=None,
        question="Wh\x00at\ud83d?",
        seed=[ChatMessageDTO(role="user", content="se\x00ed")],
        model="llama",
        cleaned={"text": "cl\x00ean", "hidden": ["x\ud83d"]},
    )
    inserted = [p[4] for q, p in s.written if q.startswith("INSERT INTO web_messages")]
    assert inserted == ["seed", "What\ufffd?", ""]
    (saved,) = [p[0] for q, p in s.written if "SET cleaned" in q]
    assert json.loads(saved) == {"text": "clean", "hidden": ["x\ufffd"]}
    (title,) = [p[2] for q, p in s.written if "title = COALESCE" in q]
    assert title == "What\ufffd?"
