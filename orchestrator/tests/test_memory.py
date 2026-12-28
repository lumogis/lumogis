# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for services/memory.py.

Tests cover summarize_session (with mock LLM), store_session (with mock
embedder/vector store), and retrieve_context (with mock vector store).
No Docker or network required.
"""

import json
from unittest.mock import MagicMock

import pytest
from services.memory import retrieve_context
from services.memory import store_session
from services.memory import summarize_session

import config as _config

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mock_llm(response_text: str, stop_reason: str = "stop"):
    mock_resp = MagicMock()
    mock_resp.text = response_text
    mock_resp.stop_reason = stop_reason
    mock_provider = MagicMock()
    mock_provider.chat.return_value = mock_resp
    return mock_provider


MESSAGES = [
    {"role": "user", "content": "What is the RBA cash rate?"},
    {"role": "assistant", "content": "The RBA holds the cash rate at 4.35%."},
]


# ---------------------------------------------------------------------------
# summarize_session
# ---------------------------------------------------------------------------


class TestSummarizeSession:
    def _patch_budget(self, monkeypatch):
        monkeypatch.setattr("services.context_budget.get_budget", lambda name: 4096)

    def test_parses_valid_json_response(self, monkeypatch):
        self._patch_budget(monkeypatch)
        payload = {
            "summary": "Discussion about RBA rates.",
            "topics": ["finance", "monetary policy"],
            "entities": ["RBA"],
        }
        llm = _mock_llm(json.dumps(payload))
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        result = summarize_session(MESSAGES, session_id="sess-001")

        assert result.session_id == "sess-001"
        assert result.summary == "Discussion about RBA rates."
        assert "finance" in result.topics
        assert "RBA" in result.entities

    def test_falls_back_to_raw_text_on_invalid_json(self, monkeypatch):
        self._patch_budget(monkeypatch)
        llm = _mock_llm("not valid json at all")
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        result = summarize_session(MESSAGES)

        assert result.summary == "not valid json at all"
        assert result.topics == []
        assert result.entities == []

    @pytest.mark.parametrize(
        ("reply", "summary"),
        [
            ('{"summary": "We fixed the boiler.", "topics": ["boi', "We fixed the boiler."),
            (
                '```json\n{"summary": "We fixed the boiler.", "topics": ["boi',
                "We fixed the boiler.",
            ),
            ('{"summary": "We fixed the bo', ""),
            ('{"summary": "Say \\"hi\\".", "top', 'Say "hi".'),
        ],
    )
    def test_cut_off_reply_keeps_a_complete_summary_never_raw_json(
        self, monkeypatch, reply, summary
    ):
        # LUM-974: a summary cut at max_tokens used to be stored as raw JSON (the History title).
        self._patch_budget(monkeypatch)
        llm = _mock_llm(reply, stop_reason="length")
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        result = summarize_session(MESSAGES, session_id="s")

        assert result.summary == summary
        assert result.topics == [] and result.entities == []

    def test_complete_reply_reporting_length_is_used_in_full(self, monkeypatch):
        self._patch_budget(monkeypatch)
        payload = {"summary": "All of it.", "topics": ["a"], "entities": ["B"]}
        llm = _mock_llm(json.dumps(payload), stop_reason="length")
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        result = summarize_session(MESSAGES, session_id="s")

        assert (result.summary, result.topics, result.entities) == ("All of it.", ["a"], ["B"])

    def test_generates_session_id_when_not_provided(self, monkeypatch):
        self._patch_budget(monkeypatch)
        payload = {"summary": "A summary.", "topics": [], "entities": []}
        llm = _mock_llm(json.dumps(payload))
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        result = summarize_session(MESSAGES)
        assert result.session_id  # non-empty UUID

    def test_strips_markdown_fences_gracefully(self, monkeypatch):
        self._patch_budget(monkeypatch)
        payload = {"summary": "Fenced.", "topics": [], "entities": []}
        raw = f"```json\n{json.dumps(payload)}\n```"
        llm = _mock_llm(raw)
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        # A fenced answer is parsed, not stored raw: History titles used to read
        # "``` { \"summary\": …" because this case fell back to the raw text.
        result = summarize_session(MESSAGES)
        assert result.summary == "Fenced."
        assert "```" not in result.summary

    def test_fenced_invalid_json_falls_back_without_fences(self, monkeypatch):
        self._patch_budget(monkeypatch)
        llm = _mock_llm("```json\nnot json at all\n```")
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        result = summarize_session(MESSAGES)
        assert result.summary == "not json at all"

    def test_non_object_json_stores_an_empty_summary_not_the_raw_json(self, monkeypatch):
        # LUM-975 (Q5, narrowed): a JSON-shaped reply that is not a usable summary used to be
        # stored as the summary (LUM-974's History-title bug class). Prose is still stored.
        self._patch_budget(monkeypatch)
        llm = _mock_llm('["a", "b"]')
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        result = summarize_session(MESSAGES)
        assert result.summary == ""
        assert result.topics == []

    def test_fenced_json_without_a_summary_stores_an_empty_summary(self, monkeypatch):
        self._patch_budget(monkeypatch)
        llm = _mock_llm('```json\n{"topics": ["a"]}\n```')
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        assert summarize_session(MESSAGES).summary == ""

    def test_invalid_json_makes_exactly_one_model_call(self, monkeypatch):
        # M10: _SUMMARY_RETRY is "none", so one job attempt is one call (the retry load bound
        # of the chat_summary job rests on it).
        self._patch_budget(monkeypatch)
        llm = _mock_llm('{"nope": 1}')
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        summarize_session(MESSAGES)
        assert llm.chat.call_count == 1

    @pytest.mark.parametrize(
        "exc",
        [TimeoutError("slow"), RuntimeError("model down")],
    )
    def test_a_failed_model_call_raises_instead_of_storing_nothing(self, monkeypatch, exc):
        from services.memory import SessionSummaryFailed

        self._patch_budget(monkeypatch)
        llm = MagicMock()
        llm.chat.side_effect = exc
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        with pytest.raises(SessionSummaryFailed):
            summarize_session(MESSAGES)

    def test_temperature_is_sent_only_when_configured(self, monkeypatch):
        from services import memory

        self._patch_budget(monkeypatch)
        llm = _mock_llm('{"summary": "s"}')
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        summarize_session(MESSAGES)
        assert "temperature" not in llm.chat.call_args.kwargs
        assert "response_schema" not in llm.chat.call_args.kwargs
        monkeypatch.setattr(memory, "_SUMMARY_TEMPERATURE", 0.2)
        summarize_session(MESSAGES)
        assert llm.chat.call_args.kwargs["temperature"] == 0.2

    def test_input_budget_is_todays_and_reserves_room_only_for_a_reask(self, monkeypatch):
        from services import memory

        seen: list[int] = []
        monkeypatch.setattr("services.context_budget.get_budget", lambda name: 4096)
        monkeypatch.setattr(
            memory, "truncate_text", lambda text, max_tokens: seen.append(max_tokens) or text
        )
        llm = _mock_llm('{"summary": "s"}')
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)

        summarize_session(MESSAGES)
        monkeypatch.setattr(memory, "_SUMMARY_RETRY", "reask")
        summarize_session(MESSAGES)
        assert seen == [4096 - 300, 4096 - 300 - 400]

    def test_rc_stub_skips_llm_and_uses_first_user_line(self, monkeypatch):
        monkeypatch.setenv("LUMOGIS_RC_SESSION_END_STUB", "true")

        def _fail_llm(*_args, **_kwargs):
            raise AssertionError("LLM must not be called when RC session-end stub is enabled")

        monkeypatch.setattr(_config, "get_llm_provider", _fail_llm)

        result = summarize_session(MESSAGES, session_id="sess-rc-stub")

        assert result.session_id == "sess-rc-stub"
        assert "RBA cash rate" in result.summary
        assert result.topics == []
        assert result.entities == []


# ---------------------------------------------------------------------------
# store_session
# ---------------------------------------------------------------------------


class TestStoreSession:
    def test_upserts_to_conversations_collection(
        self, mock_embedder, mock_vector_store, monkeypatch
    ):
        from models.memory import SessionSummary

        summary = SessionSummary(
            session_id="sess-store-1",
            summary="A great session.",
            topics=["tech"],
            entities=["OpenAI"],
        )
        store_session(summary, user_id="u1")

        items = mock_vector_store._collections.get("conversations", [])
        assert len(items) == 1
        assert items[0]["payload"]["session_id"] == "sess-store-1"
        assert items[0]["payload"]["user_id"] == "u1"
        assert items[0]["payload"]["topics"] == ["tech"]

    def test_embed_text_includes_topics(self, mock_embedder, mock_vector_store, monkeypatch):
        embedded_texts = []
        original_embed = mock_embedder.embed

        def capturing_embed(text):
            embedded_texts.append(text)
            return original_embed(text)

        mock_embedder.embed = capturing_embed

        from models.memory import SessionSummary

        summary = SessionSummary(
            session_id="sess-embed-1",
            summary="Rate decision.",
            topics=["finance"],
            entities=[],
        )
        store_session(summary)

        assert any("finance" in t for t in embedded_texts)

    def test_rc_stub_writes_postgres_only(self, mock_embedder, mock_vector_store, monkeypatch):
        monkeypatch.setenv("LUMOGIS_RC_SESSION_END_STUB", "true")

        def _fail_embed(_text):
            raise AssertionError("embedder must not run when RC session-end stub is enabled")

        mock_embedder.embed = _fail_embed

        from models.memory import SessionSummary

        summary = SessionSummary(
            session_id="sess-rc-store-1",
            summary="Stub ended chat.",
            topics=[],
            entities=[],
        )
        store_session(summary, user_id="alice")

        assert mock_vector_store._collections.get("conversations", []) == []


# ---------------------------------------------------------------------------
# retrieve_context
# ---------------------------------------------------------------------------


class TestRetrieveContext:
    def test_returns_matching_context_hits(self, mock_embedder, mock_vector_store):
        mock_vector_store.upsert(
            collection="conversations",
            id="pt-1",
            vector=[0.0] * 768,
            payload={
                "session_id": "old-session",
                "summary": "Previously discussed RBA rates.",
                "user_id": "default",
                # Scope is required by visibility.visible_qdrant_filter,
                # which defaults to the household union of personal-mine +
                # shared + system. Sessions stored without a scope are
                # invisible to retrieve_context — pin the default arm here.
                "scope": "personal",
            },
        )

        hits = retrieve_context("RBA interest rate", user_id="default")

        assert len(hits) == 1
        assert hits[0].session_id == "old-session"
        assert hits[0].score is not None

    def test_filters_by_user_id(self, mock_embedder, mock_vector_store):
        # Personal-scope payloads are visible only to their owner under the
        # default household-union filter (see visibility.visible_qdrant_filter):
        # the `personal` arm AND-merges scope==personal with user_id==me.
        mock_vector_store.upsert(
            collection="conversations",
            id="pt-user1",
            vector=[0.0] * 768,
            payload={
                "session_id": "s1",
                "summary": "User 1 stuff.",
                "user_id": "user1",
                "scope": "personal",
            },
        )
        mock_vector_store.upsert(
            collection="conversations",
            id="pt-user2",
            vector=[0.0] * 768,
            payload={
                "session_id": "s2",
                "summary": "User 2 stuff.",
                "user_id": "user2",
                "scope": "personal",
            },
        )

        hits = retrieve_context("anything", user_id="user1")
        assert all(h.session_id == "s1" for h in hits)

    def test_empty_store_returns_empty_list(self, mock_embedder, mock_vector_store):
        hits = retrieve_context("query", user_id="nobody")
        assert hits == []

    # -- LUM-954: points written before conversation_payload() existed ----------

    @staticmethod
    def _put(store, payload):
        store.upsert(collection="conversations", id="pt", vector=[0.0] * 768, payload=payload)

    def test_legacy_note_projection_payload_is_read(self, mock_embedder, mock_vector_store):
        self._put(
            mock_vector_store,
            {
                "note_id": "p1",
                "text": "old note",
                "user_id": "alice",
                "scope": "shared",
                "published_from": "s1",
            },
        )
        (hit,) = retrieve_context("old note", user_id="bob")
        assert hit.session_id == "p1"
        assert hit.summary == "old note"

    def test_legacy_audio_projection_payload_is_read(self, mock_embedder, mock_vector_store):
        self._put(
            mock_vector_store,
            {
                "audio_id": "a1",
                "transcript": "old memo",
                "user_id": "alice",
                "scope": "shared",
                "published_from": "s1",
            },
        )
        (hit,) = retrieve_context("old memo", user_id="bob")
        assert hit.session_id == "a1"
        assert hit.summary == "old memo"

    def test_canonical_keys_win_over_legacy_keys(self, mock_embedder, mock_vector_store):
        self._put(
            mock_vector_store,
            {
                "session_id": "new-id",
                "summary": "new",
                "note_id": "old-id",
                "text": "old",
                "user_id": "alice",
                "scope": "shared",
            },
        )
        (hit,) = retrieve_context("anything", user_id="bob")
        assert (hit.session_id, hit.summary) == ("new-id", "new")

    def test_legacy_fallback_does_not_bypass_visibility(self, mock_embedder, mock_vector_store):
        self._put(
            mock_vector_store,
            {"note_id": "p1", "text": "old note", "user_id": "alice", "scope": "personal"},
        )
        assert retrieve_context("old note", user_id="bob") == []
        assert len(retrieve_context("old note", user_id="alice")) == 1

    def test_payload_without_any_text_key_reads_empty(self, mock_embedder, mock_vector_store):
        self._put(mock_vector_store, {"user_id": "u", "scope": "personal"})
        (hit,) = retrieve_context("anything", user_id="u")
        assert (hit.session_id, hit.summary) == ("", "")


# ---------------------------------------------------------------------------
# LUM-975 (M7, M8): what the two summary jobs do with the narrowed summary rule
# ---------------------------------------------------------------------------


class TestSummaryJobsWithTheNarrowedRule:
    def _wire(self, monkeypatch, reply):
        from services.batch_handlers import session_end as job

        monkeypatch.setattr("services.context_budget.get_budget", lambda name: 4096)
        monkeypatch.setattr(
            _config, "get_llm_provider", lambda name, *, user_id=None: _mock_llm(reply)
        )
        stored = []
        monkeypatch.setattr(job, "store_session", lambda s, **kw: stored.append(s))
        monkeypatch.setattr(job, "extract_entities", lambda *a, **k: [])
        monkeypatch.setattr(job, "store_entities", lambda *a, **k: [])
        monkeypatch.setattr("hooks.fire_background", lambda *a, **k: None)
        return job, stored

    def test_chat_summary_with_a_json_shaped_unusable_reply_raises_and_stores_nothing(
        self, monkeypatch
    ):
        job, stored = self._wire(monkeypatch, '{"topics": ["x"]}')
        with pytest.raises(RuntimeError, match="empty"):
            job.summarise_and_store(
                user_id="u",
                session_id="s",
                summary_messages=MESSAGES,
                extraction_text="t",
                empty_summary_error=RuntimeError("empty summary"),
            )
        assert stored == []  # the stored summary is untouched

    def test_legacy_session_end_stores_a_prose_reply_as_before(self, monkeypatch):
        job, stored = self._wire(monkeypatch, "They agreed to pay the school fees on Friday.")
        job.summarise_and_store(
            user_id="u", session_id="s", summary_messages=MESSAGES, extraction_text="t"
        )
        assert [s.summary for s in stored] == ["They agreed to pay the school fees on Friday."]


class TestSummaryProseThatStartsWithABracket:
    def _summarize(self, monkeypatch, reply):
        monkeypatch.setattr("services.context_budget.get_budget", lambda name: 4096)
        llm = _mock_llm(reply)
        monkeypatch.setattr(_config, "get_llm_provider", lambda name, *, user_id=None: llm)
        return summarize_session(MESSAGES)

    def test_a_bracketed_prose_summary_is_stored(self, monkeypatch):
        text = "[Summary] They discussed the school fees."
        assert self._summarize(monkeypatch, text).summary == text

    def test_a_braced_prose_summary_is_stored(self, monkeypatch):
        text = "{Fees} were the main topic."
        assert self._summarize(monkeypatch, text).summary == text

    @pytest.mark.parametrize("reply", ['{"summary": "x", "topics": [', "[1, 2", '{"a": 1}', "[]"])
    def test_json_shaped_replies_still_store_nothing(self, monkeypatch, reply):
        assert self._summarize(monkeypatch, reply).summary == ""

    def test_null_topics_do_not_cost_a_good_summary(self, monkeypatch):
        r = self._summarize(
            monkeypatch, '{"summary": "Good text.", "topics": null, "entities": null}'
        )
        assert (r.summary, r.topics, r.entities) == ("Good text.", [], [])
