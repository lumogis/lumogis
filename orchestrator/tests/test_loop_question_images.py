# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017: ``loop.ask`` / ``ask_stream`` take ``question_images``.

The provider is a fake at the ``LLMProvider`` port and records what it is sent. The model
re-resolve (privacy mode) is the only patched Core seam: it is the thing under test.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import loop as loop_mod
import pytest
from models.llm import LLMEvent
from models.llm import LLMResponse
from models.llm import LLMToolCall
from services.turn_taint import TurnProvenance
from tests.test_loop_oop_tool_isolation import _Reg
from tests.test_loop_oop_tool_isolation import _rsvc

import config


@dataclass
class _Img:  # shaped like chat_attachments.ModelImage
    mime_type: str
    data_b64: str


IMG = _Img("image/jpeg", "QUJD")
IMG_PART = {"mime_type": "image/jpeg", "data_b64": "QUJD"}


class _Provider:
    """Records every request; replies with ``replies`` (one per round), then plain text."""

    def __init__(self, replies=()):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def _record(self, messages, tools, system):
        self.calls.append(
            {
                "messages": [dict(m) for m in messages],
                "tools": [t["name"] for t in (tools or [])],
                "system": system,
            }
        )

    def _next(self) -> LLMResponse:
        return self.replies.pop(0) if self.replies else LLMResponse(text="done")

    def chat(self, messages, tools=None, system=None, max_tokens=4096):
        self._record(messages, tools, system)
        return self._next()

    def chat_stream(self, messages, tools=None, system=None, max_tokens=4096, thinking=False):
        self._record(messages, tools, system)
        resp = self._next()
        if resp.text:
            yield LLMEvent(type="text", content=resp.text)
        for tc in resp.tool_calls:
            yield LLMEvent(type="tool_call", tool_call=tc)
        yield LLMEvent(type="end", stop_reason="tool_calls" if resp.tool_calls else "stop")


@pytest.fixture
def provider(monkeypatch):
    import services.privacy_mode as privacy_mode

    p = _Provider()
    monkeypatch.setattr(config, "get_llm_provider", lambda model, user_id=None: p)
    monkeypatch.setattr(
        privacy_mode, "resolve_model_for_request", lambda model, user_id: (model, None)
    )
    return p


def _run(stream: bool, **kw):
    kw.setdefault("user_id", "u1")
    if stream:
        return list(loop_mod.ask_stream("what is this?", **kw))
    return loop_mod.ask("what is this?", **kw)


def _last_user(call: dict) -> dict:
    return [m for m in call["messages"] if m["role"] == "user"][-1]


def _read_only_names() -> list[str]:
    from services.tools import offered_tool_specs

    # What a turn with images is offered: read-only tools that are available now (the
    # house tools are not while Home Assistant is not connected, LUM-908).
    return [s.name for s in offered_tool_specs("u1") if not (s.is_write or s.egress)]


# -- the question message -----------------------------------------------------------------


def test_build_session_params_when_images_then_only_the_question_message_carries_them():
    history = [
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "ok"},
    ]
    params, state = loop_mod._build_session_params_and_state(
        question="q",
        history=history,
        model="claude",
        use_tools=False,
        user_id="u1",
        tools=None,
        system="s",
        chain_budget=None,
        auto_rag_point_ids=None,
        question_images=[IMG],
    )
    assert state.messages[-1] == {"role": "user", "content": "q", "images": [IMG_PART]}
    assert all("images" not in m for m in state.messages[:-1])
    assert history == [
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "ok"},
    ]


@pytest.mark.parametrize("images", [None, []])
def test_build_session_params_when_no_images_then_no_images_key(images):
    _params, state = loop_mod._build_session_params_and_state(
        question="q",
        history=None,
        model="claude",
        use_tools=False,
        user_id="u1",
        tools=None,
        system="s",
        chain_budget=None,
        auto_rag_point_ids=None,
        question_images=images,
    )
    assert state.messages[-1] == {"role": "user", "content": "q"}


@pytest.mark.parametrize("stream", [False, True])
def test_ask_when_images_given_then_provider_gets_them_on_the_question(provider, stream):
    _run(stream, use_tools=False, question_images=[IMG])
    assert _last_user(provider.calls[0])["images"] == [IMG_PART]


@pytest.mark.parametrize("stream", [False, True])
def test_ask_when_no_images_then_provider_message_has_no_images_key(provider, stream):
    _run(stream, use_tools=False)
    assert "images" not in _last_user(provider.calls[0])


@pytest.mark.parametrize("stream", [False, True])
def test_ask_when_tool_round_runs_then_images_stay_on_the_question_in_every_round(
    provider, monkeypatch, stream
):
    monkeypatch.setattr(
        loop_mod, "run_tool", lambda name, args, *, user_id, auto_rag_point_ids=None: "{}"
    )
    provider.replies = [
        LLMResponse(
            text="",
            tool_calls=[LLMToolCall(id="c1", name="search_files", arguments={"query": "x"})],
            stop_reason="tool_calls",
        ),
    ]
    _run(stream, use_tools=True, question_images=[IMG])
    assert len(provider.calls) == 2
    for call in provider.calls:
        questions = [m for m in call["messages"] if m["role"] == "user"]
        assert questions[-1]["images"] == [IMG_PART]


# -- the model the images were chosen for -------------------------------------------------


@pytest.fixture
def privacy_swaps_model(monkeypatch, caplog):
    """The route chose images for "claude"; the loop's re-resolve now answers "llama"."""
    import services.privacy_mode as privacy_mode

    monkeypatch.setattr(
        privacy_mode, "resolve_model_for_request", lambda model, user_id: ("llama", None)
    )
    caplog.set_level(logging.INFO, logger="loop")


@pytest.mark.parametrize("stream", [False, True])
def test_ask_when_model_changes_after_images_chosen_then_images_are_not_sent(
    provider, privacy_swaps_model, caplog, stream
):
    _run(stream, model="claude", use_tools=False, question_images=[IMG])
    assert provider.calls, "the turn still answers on the replacement model"
    assert "images" not in _last_user(provider.calls[0])
    assert any(
        r.getMessage().startswith("chat_images_dropped_model_changed") and r.levelno == logging.INFO
        for r in caplog.records
    )
    assert "QUJD" not in caplog.text


@pytest.mark.parametrize("stream", [False, True])
def test_ask_when_model_changes_then_tools_are_the_normal_list_not_the_image_restricted_one(
    provider, privacy_swaps_model, monkeypatch, stream
):
    monkeypatch.setenv("LUMOGIS_TOOL_CATALOG_ENABLED", "true")
    monkeypatch.setenv("LUMOGIS_CAPABILITY_BEARER_SVC_ONE", "tok")
    reg = _Reg(_rsvc("svc.one", "oop.one"))
    monkeypatch.setattr(config, "get_capability_registry", lambda: reg)
    _run(stream, model="claude", use_tools=True, question_images=[IMG])
    assert "oop.one" in provider.calls[0]["tools"]


# -- tools when images are sent -----------------------------------------------------------


@pytest.fixture
def capability_tool(monkeypatch):
    monkeypatch.setenv("LUMOGIS_TOOL_CATALOG_ENABLED", "true")
    monkeypatch.setenv("LUMOGIS_CAPABILITY_BEARER_SVC_ONE", "tok")
    reg = _Reg(_rsvc("svc.one", "oop.one"))
    monkeypatch.setattr(config, "get_capability_registry", lambda: reg)


@pytest.fixture
def write_tool(monkeypatch):
    """A plugin write tool in the base registry, as ``TOOL_REGISTERED`` would add it."""
    from models.tool_spec import ToolSpec

    from services import tools as tools_mod

    spec = ToolSpec(
        name="plugin_write",
        connector="plugin",
        action_type="write_thing",
        is_write=True,
        definition={"name": "plugin_write", "description": "w", "parameters": {"type": "object"}},
        handler=lambda input_, *, user_id: "{}",
    )
    monkeypatch.setattr(tools_mod, "TOOL_SPECS", [*tools_mod.TOOL_SPECS, spec])
    monkeypatch.setattr(loop_mod, "TOOL_SPECS", tools_mod.TOOL_SPECS)
    monkeypatch.setattr(tools_mod, "TOOLS", [*tools_mod.TOOLS, spec.definition])
    monkeypatch.setattr(loop_mod, "TOOLS", tools_mod.TOOLS)


@pytest.mark.parametrize("stream", [False, True])
def test_ask_when_images_sent_then_only_read_only_base_tools_are_offered(
    provider, capability_tool, write_tool, stream
):
    _run(stream, use_tools=True, question_images=[IMG])
    offered = provider.calls[0]["tools"]
    assert offered == _read_only_names()
    assert "oop.one" not in offered
    assert "plugin_write" not in offered


@pytest.fixture
def egress_tool(monkeypatch):
    """A read tool that sends data out, in the base registry."""
    from models.tool_spec import ToolSpec

    from services import tools as tools_mod

    spec = ToolSpec(
        name="plugin_lookup",
        connector="plugin",
        action_type="lookup_thing",
        is_write=False,
        egress=True,
        definition={"name": "plugin_lookup", "description": "l", "parameters": {"type": "object"}},
        handler=lambda input_, *, user_id: "{}",
    )
    monkeypatch.setattr(tools_mod, "TOOL_SPECS", [*tools_mod.TOOL_SPECS, spec])
    monkeypatch.setattr(loop_mod, "TOOL_SPECS", tools_mod.TOOL_SPECS)
    monkeypatch.setattr(tools_mod, "TOOLS", [*tools_mod.TOOLS, spec.definition])
    monkeypatch.setattr(loop_mod, "TOOLS", tools_mod.TOOLS)


@pytest.mark.parametrize("stream", [False, True])
def test_ask_when_images_sent_then_a_read_tool_that_sends_data_out_is_not_offered(
    provider, egress_tool, stream
):
    _run(stream, use_tools=True)
    _run(stream, use_tools=True, question_images=[IMG])
    assert "plugin_lookup" in provider.calls[0]["tools"]
    assert "plugin_lookup" not in provider.calls[1]["tools"]


@pytest.mark.parametrize("stream", [False, True])
def test_ask_when_no_images_then_the_full_tool_list_is_unchanged(
    provider, capability_tool, write_tool, stream
):
    _run(stream, use_tools=True)
    offered = provider.calls[0]["tools"]
    assert "oop.one" in offered
    assert "plugin_write" in offered


def test_ask_when_images_sent_then_oop_routes_are_not_left_set(provider, capability_tool):
    from services.unified_tools import OOP_TOOL_ROUTES

    _run(False, use_tools=True, question_images=[IMG])
    assert OOP_TOOL_ROUTES.get() is None


@pytest.mark.parametrize("stream", [False, True])
def test_ask_when_images_sent_and_model_calls_a_tool_not_offered_then_it_is_not_run(
    provider, write_tool, monkeypatch, stream
):
    # VERIFY-PLAN (LUM-1017): ``run_tool`` dispatches any registered name, so offering only
    # the read-only tools was not enough; a call naming ``plugin_write`` must not run.
    ran: list[str] = []
    monkeypatch.setattr(
        loop_mod,
        "run_tool",
        lambda name, args, *, user_id, auto_rag_point_ids=None: ran.append(name) or "{}",
    )
    provider.replies = [
        LLMResponse(
            text="",
            tool_calls=[
                LLMToolCall(id="c1", name="plugin_write", arguments={}),
                LLMToolCall(id="c2", name="search_files", arguments={"query": "x"}),
            ],
            stop_reason="tool_calls",
        ),
    ]
    _run(stream, use_tools=True, question_images=[IMG])
    assert ran == ["search_files"]
    tool_results = [
        m for m in provider.calls[1]["messages"] if m["role"] in ("tool", "user") and m is not None
    ]
    assert any("not available for this answer" in str(m) for m in tool_results)


@pytest.mark.parametrize("stream", [False, True])
def test_ask_when_no_images_then_a_tool_call_by_name_is_dispatched_as_before(
    provider, write_tool, monkeypatch, stream
):
    ran: list[str] = []
    monkeypatch.setattr(
        loop_mod,
        "run_tool",
        lambda name, args, *, user_id, auto_rag_point_ids=None, **_kw: ran.append(name) or "{}",
    )
    provider.replies = [
        LLMResponse(
            text="",
            tool_calls=[LLMToolCall(id="c1", name="plugin_write", arguments={})],
            stop_reason="tool_calls",
        ),
    ]
    # LUM-976: a write runs only with provenance showing nothing from outside the member.
    _run(stream, use_tools=True, provenance=TurnProvenance(member_texts=["what is this?"]))
    assert ran == ["plugin_write"]


# -- the steps of a turn that does not stream ----------------------------------------------


@pytest.mark.parametrize("with_callback", [True, False])
def test_ask_when_a_tool_runs_then_on_step_gets_its_step(provider, monkeypatch, with_callback):
    monkeypatch.setattr(
        loop_mod, "run_tool", lambda name, args, *, user_id, auto_rag_point_ids=None: "{}"
    )
    provider.replies = [
        LLMResponse(
            text="",
            tool_calls=[LLMToolCall(id="c1", name="search_files", arguments={"query": "x"})],
            stop_reason="tool_calls",
        ),
        LLMResponse(text="found it", stop_reason="stop"),
    ]
    steps: list[dict] = []
    kw = {"on_step": steps.append} if with_callback else {}
    assert _run(False, use_tools=True, **kw) == "found it"
    assert [s["tool"] for s in steps] == (["search_files"] if with_callback else [])
