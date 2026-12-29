# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""One typed question to the model at home: who is asked, and how a failure reads."""

from __future__ import annotations

import pytest
from models.structured_tasks import ActionNoteReply
from tests._agent_fakes import ScriptedModel
from tests._agent_fakes import says

import config
from services import home_reader

_AT_HOME = {"base_url": "http://ollama:11434/v1", "adapter": "openai", "model": "m"}


@pytest.fixture
def model(monkeypatch):
    scripted = ScriptedModel(writing=[says('{"title": "T", "lines": ["a"]}')])

    def provider(name, **kwargs):
        scripted.built.append({"name": name, **kwargs})
        return scripted

    entries = {"house": _AT_HOME, "claude": {"adapter": "anthropic", "model": "c"}}

    def entry(name):
        if name not in entries:
            raise config.UnknownModelError(name)
        return entries[name]

    scripted.name = "house"
    monkeypatch.setattr(config, "get_model_config", entry)
    monkeypatch.setattr(config, "get_llm_provider", provider)
    monkeypatch.setattr(home_reader, "resolve_task_model", lambda task, *, user_id: scripted.name)
    return scripted


def _ask():
    return home_reader.read(
        "chat_actions",
        ActionNoteReply,
        user_id="anna",
        system="s",
        content="c",
        max_tokens=50,
        breaker_scope="chat_actions",
        schema_name="chat_action_note",
    )


def test_a_reply_comes_from_a_provider_that_stays_home(model):
    reply, name = _ask()

    assert (reply.title, reply.lines, name) == ("T", ["a"], "house")
    assert model.built == [
        {"name": "house", "user_id": "anna", "breaker_scope": "chat_actions", "local_only": True}
    ]


@pytest.mark.parametrize("name, code", [("claude", "no_home_model"), ("gone", "model_unavailable")])
def test_a_model_that_may_not_be_asked_is_never_built(model, name, code):
    model.name = name
    with pytest.raises(home_reader.HomeReadError) as caught:
        _ask()
    assert (caught.value.code, caught.value.model, model.built) == (code, None, [])


def test_a_reply_that_is_not_the_fields_is_a_model_error(model):
    model.writing = [says("no idea")]
    with pytest.raises(home_reader.HomeReadError) as caught:
        _ask()
    assert (caught.value.code, caught.value.model) == ("model_error", "house")
    assert len(model.requests) == 2  # one re-ask


def test_a_number_heavy_long_text_is_cut_until_it_fits(monkeypatch):
    monkeypatch.delenv("OLLAMA_CONTEXT_LENGTH", raising=False)
    content = home_reader.fit("system", "head\n", "1234567 " * 20_000, 400, "x", tail="\ntail")

    ceiling = config.get_ollama_planning_ceiling() - home_reader.REASK_RESERVE_TOKENS
    used = home_reader.agent_tokens("system") + home_reader.agent_tokens(content) + 400
    assert used <= ceiling
    assert content.startswith("head\n") and content.endswith("\ntail")
    assert "1234567" in content
