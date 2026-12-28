# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-975: each JSON call site reads its reply through the structured-output helper.

The levers (grammar, new temperatures, reask) ship off; these tests pin both positions of
every switch, the strict-entity contract of ADR 329 §5 and the per-site backstops.
"""

from __future__ import annotations

import json
import logging
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from models.entities import ExtractedEntity
from models.llm import LLMResponse
from services.entities import EntityExtractionFailed
from services.entities import extract_entities

from services import entities
from services import mcp_write
from services import signal_processor as sp
from services import structured_output as so

GOOD_ENTITY = {"name": "Bob", "entity_type": "PERSON", "aliases": [], "context_tags": ["x"]}


@pytest.fixture(autouse=True)
def _reset():
    so.reset_counts()
    yield
    so.reset_counts()


def _resp(text, stop="stop"):
    return LLMResponse(text=text, tool_calls=[], stop_reason=stop)


# -- entity extraction (E1-E12) --------------------------------------------------------------


@pytest.fixture
def llm():
    with patch("services.entities.config.get_llm_provider") as get:
        yield get.return_value.chat


def test_an_envelope_reply_gives_entities(llm):
    llm.return_value = _resp(json.dumps({"entities": [GOOD_ENTITY]}))
    assert [e.name for e in extract_entities("Bob led.")] == ["Bob"]


def test_a_bare_array_reply_gives_entities(llm):
    llm.return_value = _resp(json.dumps([GOOD_ENTITY]))
    assert [e.name for e in extract_entities("Bob led.")] == ["Bob"]


def test_a_broken_array_is_salvaged_item_by_item_even_with_alias_lists(llm):
    # The 0.16.1 release-smoke shape: one slipped item among items that carry alias lists.
    llm.return_value = _resp(
        '[{"name": "Ada", "entity_type": "PERSON", "aliases": ["A"], "context_tags": []}, '
        '{"name": \'Bob", "aliases": ["B"]}, '
        '{"name": "Cy", "entity_type": "ORG", "aliases": [], "context_tags": ["t"]}]'
    )
    assert [e.name for e in extract_entities("text")] == ["Ada", "Cy"]
    assert llm.call_count == 1


def test_strict_empty_entities_list_is_a_real_empty_answer(llm):
    llm.return_value = _resp('{"entities": []}')
    assert extract_entities("text", strict=True) == []


def test_strict_unusable_twice_raises_reply_not_usable(llm):
    llm.return_value = _resp("sorry, nothing")
    with pytest.raises(EntityExtractionFailed, match="reply was not usable"):
        extract_entities("text", strict=True)
    assert llm.call_count == 2


def test_strict_timeout_raises_model_call_failed(llm):
    llm.side_effect = TimeoutError("slow")
    with pytest.raises(EntityExtractionFailed, match="model call failed"):
        extract_entities("text", strict=True)


def test_strict_cut_off_reply_raises_and_is_not_retried(llm):
    llm.return_value = _resp('{"entities": [{"name": "Bo', stop="length")
    with pytest.raises(EntityExtractionFailed, match="reply was not usable"):
        extract_entities("text", strict=True)
    assert llm.call_count == 1


@pytest.mark.parametrize(
    "reply",
    ['{"entities": ["Ada", "Bob"]}', '["Ada", "Bob"]'],
    ids=["envelope-of-strings", "bare-strings"],
)
def test_strict_items_none_usable_raises_never_empty(llm, reply):
    llm.return_value = _resp(reply)
    with pytest.raises(EntityExtractionFailed, match="reply was not usable"):
        extract_entities("text", strict=True)
    assert extract_entities("text") == []  # non-strict still just finds nothing


def test_an_object_without_the_entities_key_never_reads_as_nothing_found(llm):
    llm.return_value = _resp('{"result": []}')
    with pytest.raises(EntityExtractionFailed):
        extract_entities("text", strict=True)


def test_strict_is_lenient_about_null_aliases_and_bad_tags_without_a_retry(llm):
    llm.return_value = _resp(
        '{"entities": [{"name": "Ada", "aliases": null, "context_tags": "x"}]}'
    )
    assert [e.name for e in extract_entities("text", strict=True)] == ["Ada"]
    assert llm.call_count == 1


def test_temperature_is_sent_on_both_attempts_and_the_grammar_is_off_by_default(llm):
    llm.side_effect = [_resp("sorry"), _resp(json.dumps([GOOD_ENTITY]))]
    assert [e.name for e in extract_entities("text")] == ["Bob"]
    for call in llm.call_args_list:
        assert call.kwargs["temperature"] == 0.2
        assert "response_schema" not in call.kwargs


def test_the_default_prompt_is_todays_bare_array_prompt(llm):
    llm.return_value = _resp("[]")
    extract_entities("THE TEXT")
    sent = llm.call_args.kwargs
    assert sent["messages"][0]["content"] == entities._EXTRACT_PROMPT + "THE TEXT"
    assert "valid JSON array" in sent["system"]


def test_when_constrained_the_schema_and_the_envelope_prompt_are_sent(llm, monkeypatch):
    monkeypatch.setattr(entities, "_EXTRACT_CONSTRAIN", True)
    llm.return_value = _resp('{"entities": []}')
    extract_entities("THE TEXT")
    sent = llm.call_args.kwargs
    assert sent["response_schema"]["title"] == "EntityReply"
    assert sent["messages"][0]["content"] == entities._EXTRACT_PROMPT_ENVELOPE + "THE TEXT"
    assert "valid JSON object" in sent["system"]


# -- relation extraction (R1-R7) ----------------------------------------------------------------


@pytest.fixture
def rel_llm(monkeypatch):
    monkeypatch.setattr(mcp_write.task_models, "resolve_task_model", lambda *a, **k: "llama")
    monkeypatch.setattr("services.privacy_mode.resolve_job_model", lambda m, u: m)
    provider = MagicMock()
    monkeypatch.setattr(mcp_write.config, "get_llm_provider", lambda *a, **k: provider)
    return provider.chat


def _ents(*names):
    return [ExtractedEntity(name=n, entity_type="CONCEPT") for n in names]


REL = {"src_name": "Ada", "dst_name": "Acme", "relation_type": "PART_OF"}


def test_an_envelope_reply_gives_relations(rel_llm):
    rel_llm.return_value = _resp(json.dumps({"relations": [REL]}))
    out = mcp_write.extract_relations("Ada is in Acme.", _ents("Ada", "Acme"), user_id="u")
    assert [(r.src_name, r.relation_type) for r in out] == [("Ada", "PART_OF")]


def test_a_bare_array_reply_gives_relations(rel_llm):
    rel_llm.return_value = _resp(json.dumps([REL]))
    assert len(mcp_write.extract_relations("t", _ents("Ada", "Acme"), user_id="u")) == 1


def test_off_allowlist_and_malformed_items_are_dropped_per_item(rel_llm):
    rel_llm.return_value = _resp(
        json.dumps(
            [
                {**REL, "relation_type": "DROP TABLE x"},
                {"src_name": "Ada", "relation_type": "PART_OF"},  # no dst_name
                "not an object",
                REL,
            ]
        )
    )
    out = mcp_write.extract_relations("t", _ents("Ada", "Acme"), user_id="u")
    assert [r.dst_name for r in out] == ["Acme"]
    assert rel_llm.call_count == 1  # one bad item never costs a retry


def test_a_failed_call_or_reply_gives_nothing(rel_llm):
    rel_llm.side_effect = RuntimeError("down")
    assert mcp_write.extract_relations("t", _ents("Ada", "Acme"), user_id="u") == []
    rel_llm.side_effect = None
    rel_llm.return_value = _resp("no json")
    assert mcp_write.extract_relations("t", _ents("Ada", "Acme"), user_id="u") == []


def test_no_temperature_and_no_grammar_by_default_and_todays_prompt(rel_llm):
    rel_llm.return_value = _resp("[]")
    mcp_write.extract_relations("TEXT", _ents("Ada", "Acme"), user_id="u")
    sent = rel_llm.call_args.kwargs
    assert "temperature" not in sent and "response_schema" not in sent
    assert sent["messages"][0]["content"].startswith(mcp_write._EXTRACT_RELATIONS_PROMPT)


def test_constrained_sends_the_names_enum_without_a_max_length(rel_llm, monkeypatch):
    monkeypatch.setattr(mcp_write, "_RELATIONS_CONSTRAIN", True)
    long_name = "L" * 150
    rel_llm.return_value = _resp('{"relations": []}')
    mcp_write.extract_relations("TEXT", _ents(long_name, "Acme"), user_id="u")
    props = rel_llm.call_args.kwargs["response_schema"]["properties"]["relations"]["items"][
        "properties"
    ]
    assert props["src_name"]["enum"] == sorted([long_name, "Acme"])
    assert "maxLength" not in props["src_name"]
    prompt = rel_llm.call_args.kwargs["messages"][0]["content"]
    assert prompt.startswith(mcp_write._EXTRACT_RELATIONS_PROMPT_ENVELOPE)


# -- signal enrichment and email (G1-G7) ----------------------------------------------------------


@pytest.fixture
def sig_llm(monkeypatch):
    monkeypatch.setattr(sp.config, "get_model_config", lambda name: {})
    monkeypatch.setattr("services.privacy_mode.resolve_job_model", lambda m, u: m)
    provider = MagicMock()
    monkeypatch.setattr(sp.config, "get_llm_provider", lambda *a, **k: provider)
    return provider.chat


def _signal_call(**kw):
    return sp._call_llm("T", "body", user_id="u", model_override="llama", **kw)


def test_the_feed_path_counts_as_signal_enrichment_with_no_temperature(sig_llm):
    sig_llm.return_value = _resp(
        '{"content_summary": "s", "topics": ["a"], "importance_score": 0.4}'
    )
    data = _signal_call()
    assert data["content_summary"] == "s" and data["importance_score"] == 0.4
    assert "temperature" not in sig_llm.call_args.kwargs
    assert ("signal_enrichment", "llama", "ok") in so.snapshot()


def test_the_email_path_counts_as_email_classify_with_its_temperature_constant(
    sig_llm, monkeypatch
):
    sig_llm.return_value = _resp('{"content_summary": "s"}')
    assert _signal_call(task="email_classify")["content_summary"] == "s"
    assert "temperature" not in sig_llm.call_args.kwargs  # default None
    assert ("email_classify", "llama", "ok") in so.snapshot()
    monkeypatch.setattr(sp, "_EMAIL_TEMPERATURE", 0.2)
    _signal_call(task="email_classify")
    assert sig_llm.call_args.kwargs["temperature"] == 0.2


def test_an_email_call_asks_for_no_category(sig_llm, monkeypatch):
    monkeypatch.setattr(sp, "_EMAIL_CONSTRAIN", True)
    sig_llm.return_value = _resp("{}")
    _signal_call(task="email_classify")
    schema = sig_llm.call_args.kwargs["response_schema"]
    assert "category" not in schema["properties"] and "category" not in schema["required"]


def test_a_null_importance_score_is_dropped_so_downstream_reads_zero(sig_llm):
    sig_llm.return_value = _resp('{"content_summary": "s", "importance_score": null}')
    data = _signal_call()
    assert "importance_score" not in data
    assert float(data.get("importance_score") or 0.0) == 0.0


def test_a_failed_call_or_a_bare_list_gives_an_empty_dict(sig_llm):
    sig_llm.return_value = _resp("[1, 2]")
    assert _signal_call() == {}
    sig_llm.side_effect = RuntimeError("down")
    assert _signal_call() == {}


def test_wrong_typed_fields_are_dropped_not_fatal(sig_llm):
    sig_llm.return_value = _resp(
        '{"content_summary": "kept", "importance_score": "high", "topics": [7, "t"], '
        '"entities": ["Ada", {"name": "Bo", "type": "PERSON"}]}'
    )
    data = _signal_call()
    assert data["content_summary"] == "kept" and "importance_score" not in data
    assert data["topics"] == ["t"] and data["entities"] == [{"name": "Bo", "type": "PERSON"}]
    assert sig_llm.call_count == 1


def test_score_importance_email_path_passes_the_email_task_and_survives_a_missing_score(
    monkeypatch,
):
    from models.signals import Signal

    seen = {}

    def fake(title, content, **kw):
        seen.update(kw)
        return {"content_summary": "s"}  # no importance_score

    monkeypatch.setattr(sp, "_call_llm", fake)
    monkeypatch.setattr("services.email_classifier.require_local_model", lambda uid, task: "llama")
    signal = Signal(
        signal_id="s1",
        source_id="src",
        title="T",
        url="http://x/unique-975",
        published_at=None,
        content_summary="c",
        raw_content="b",
        entities=[],
        topics=[],
        importance_score=0.5,
        relevance_score=0.0,
        notified=False,
        created_at=None,
        user_id="u",
        source_type="imap",
    )
    assert sp.score_importance(signal) == 0.0
    assert seen["task"] == "email_classify"


def test_input_budget_is_todays_unless_the_task_reasks(monkeypatch):
    monkeypatch.setattr(sp, "get_budget", lambda m: 4096)
    assert sp._input_budget("m", "signal_enrichment") == 4096 - 500
    monkeypatch.setattr(sp, "_EMAIL_RETRY", "reask")
    assert sp._input_budget("m", "email_classify") == 4096 - 500 - so.REASK_RESERVE_TOKENS
    assert sp._input_budget("m", "signal_enrichment") == 4096 - 500


# -- logs of the migrated sites carry no reply text (S19 at the call sites) -----------------------


def test_a_failed_entity_reply_logs_no_reply_text(llm, caplog):
    llm.return_value = _resp("SENTINEL-REPLY-TEXT but no json at all")
    with caplog.at_level(logging.DEBUG):
        extract_entities("text")
    assert "SENTINEL-REPLY-TEXT" not in caplog.text


def test_the_relation_system_prompt_follows_the_flag(rel_llm, monkeypatch):
    rel_llm.return_value = _resp("[]")
    mcp_write.extract_relations("t", _ents("Ada", "Acme"), user_id="u")
    assert rel_llm.call_args.kwargs["system"].endswith("valid JSON array.")
    monkeypatch.setattr(mcp_write, "_RELATIONS_CONSTRAIN", True)
    rel_llm.return_value = _resp('{"relations": []}')
    mcp_write.extract_relations("t", _ents("Ada", "Acme"), user_id="u")
    assert rel_llm.call_args.kwargs["system"].endswith("valid JSON object.")
