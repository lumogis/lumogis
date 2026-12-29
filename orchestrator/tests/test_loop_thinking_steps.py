# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1013: the loop forwards thinking, replays provider blocks, records steps, names the model."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from datetime import timezone

import anyio
import loop as loop_mod
import pytest
from models.llm import LLMEvent
from models.llm import LLMToolCall
from models.stream import StreamEvent
from services.turn_taint import TurnProvenance
from services.turn_taint import needs_approval_result
from services.unified_tools import OOP_TOOL_ROUTES
from tests.test_loop_oop_tool_isolation import _manifest
from tests.test_loop_oop_tool_isolation import _Reg
from tests.test_loop_oop_tool_isolation import _rsvc  # noqa: F401 — shared fixtures

BLOCKS = [{"type": "thinking", "thinking": "SECRET-T", "signature": "sig"}]


class _Provider:
    """Scripted stream provider; records the kwargs and messages of every call."""

    def __init__(self, *rounds):
        self.rounds = list(rounds)
        self.calls: list[dict] = []

    def chat_stream(self, messages, tools=None, system=None, max_tokens=None, **kw):
        self.calls.append({"messages": list(messages), "kw": dict(kw), "tools": tools})
        yield from self.rounds[min(len(self.calls), len(self.rounds)) - 1]


def _tc(name="search_files", args=None, id_="1"):
    return LLMToolCall(id_, name, {"query": "x"} if args is None else args)


def _drive(provider, *, thinking, monkeypatch, tools=None, **kw):
    monkeypatch.setattr(
        loop_mod, "run_tool", lambda name, args, *, user_id, auto_rag_point_ids=None: "{}"
    )
    monkeypatch.setattr(loop_mod.config, "get_llm_provider", lambda *a, **k: provider)
    monkeypatch.setattr(loop_mod.config, "get_tool_chain_cap", lambda: 0)
    monkeypatch.setattr(
        loop_mod, "prepare_llm_tools_for_request", lambda uid: (tools or loop_mod.TOOLS, None)
    )
    monkeypatch.setattr(
        "services.privacy_mode.resolve_model_for_request", lambda m, u: (kw.get("resolved", m), {})
    )
    return list(loop_mod.ask_stream("q", model="claude", user_id="u1", thinking=thinking))


def test_loop_thinking_events_and_replay(monkeypatch, caplog):  # B12
    rounds = [
        [
            LLMEvent("thinking", "SECRET-T"),
            LLMEvent("text", "Looking."),
            LLMEvent("tool_call", tool_call=_tc()),
            LLMEvent("end", stop_reason="tool_calls", provider_blocks=BLOCKS),
        ],
        [
            LLMEvent("thinking", "more"),
            LLMEvent("text", "Done."),
            LLMEvent("end", stop_reason="stop"),
        ],
    ]
    p = _Provider(*rounds)
    caplog.set_level(logging.DEBUG)
    events = _drive(p, thinking=True, monkeypatch=monkeypatch)
    assert [e.content for e in events if e.type == "thinking"] == ["SECRET-T", "more"]
    assert all("SECRET" not in e.content for e in events if e.type == "text")
    assert p.calls[0]["kw"] == {"thinking": True} and p.calls[1]["kw"] == {"thinking": True}
    replayed = [m for m in p.calls[1]["messages"] if m["role"] == "assistant"]
    assert replayed[0]["_provider_blocks"] == BLOCKS
    assert "SECRET" not in caplog.text

    p = _Provider(*rounds)
    events = _drive(p, thinking=False, monkeypatch=monkeypatch)
    assert p.calls[0]["kw"] == {} and p.calls[1]["kw"] == {}


def test_loop_without_provider_blocks_sets_no_replay_key(monkeypatch):  # B12
    p = _Provider(
        [LLMEvent("tool_call", tool_call=_tc()), LLMEvent("end", stop_reason="tool_calls")],
        [LLMEvent("text", "ok"), LLMEvent("end", stop_reason="stop")],
    )
    _drive(p, thinking=True, monkeypatch=monkeypatch)
    assert all("_provider_blocks" not in m for m in p.calls[1]["messages"])


def test_loop_max_rounds_final_call_forwards_thinking(monkeypatch):  # B12b
    call = [LLMEvent("tool_call", tool_call=_tc()), LLMEvent("end", stop_reason="tool_calls")]
    final = [
        LLMEvent("thinking", "final-t"),
        LLMEvent("text", "A"),
        LLMEvent("end", stop_reason="stop"),
    ]
    p = _Provider(call, call, call, final)
    events = _drive(p, thinking=True, monkeypatch=monkeypatch)
    assert len(p.calls) == 4 and p.calls[3]["kw"] == {"thinking": True}
    assert [e.content for e in events if e.type == "thinking"] == ["final-t"]


def test_ask_stream_model_event_only_when_changed(monkeypatch):  # B14
    ok = [LLMEvent("text", "a"), LLMEvent("end", stop_reason="stop")]
    events = _drive(_Provider(ok), thinking=False, monkeypatch=monkeypatch, resolved="other")
    assert events[0] == StreamEvent("model", "other")
    events = _drive(_Provider(ok), thinking=False, monkeypatch=monkeypatch)
    assert all(e.type != "model" for e in events)


def test_stream_completion_thinking_and_step_chunks():  # B15
    from routes.chat import stream_completion

    step = {"kind": "tool", "tool": "search_files", "label": "Searched your files"}
    evs = [
        StreamEvent("model", "other"),
        StreamEvent("thinking", "a"),
        StreamEvent("text", "b"),
        StreamEvent("step", "", step),
    ]
    chunks = [
        json.loads(c[6:]) for c in stream_completion(iter(evs), "m") if c.startswith("data: {")
    ]
    lumogis = [c["choices"][0]["delta"].get("content") for c in chunks]
    assert "".join(x for x in lumogis if x) == "b"
    assert [c["lumogis"]["thinking"] for c in chunks if "thinking" in (c.get("lumogis") or {})] == [
        "a"
    ]
    assert [c["lumogis"]["step"] for c in chunks if "step" in (c.get("lumogis") or {})] == [step]
    assert len(chunks) == 5  # first, thinking, text, step, finish: `model` makes no chunk


# -- B13c: a capability tool across the worker threads Starlette steps a stream through --


_FORCED: list[str | None] = []  # force_ask_reason of each capability call the spy saw


def _oop_setup(monkeypatch, *, is_write=True):
    from models.capability import CapabilityLicenseMode
    from models.capability import CapabilityTool

    import config

    monkeypatch.setenv("LUMOGIS_TOOL_CATALOG_ENABLED", "true")
    monkeypatch.setenv("LUMOGIS_CAPABILITY_BEARER_SVC_Z_FIRST", "tok")
    ct = CapabilityTool(
        name="oop.write",
        description="OOP",
        license_mode=CapabilityLicenseMode.COMMUNITY,
        input_schema={"type": "object"},
        output_schema={"type": "object"},
        is_write=is_write,
    )
    from services.capability_registry import RegisteredService

    reg = _Reg(
        RegisteredService(
            manifest=_manifest("svc.z.first", [ct]),
            base_url="http://cap.test:9",
            registered_at=datetime.now(timezone.utc),
            healthy=True,
        )
    )
    monkeypatch.setattr(config, "get_capability_registry", lambda: reg)
    seen: list[str | None] = []
    _FORCED.clear()

    def spy(name, input_, *, user_id, force_ask_reason=None):
        route = (OOP_TOOL_ROUTES.get() or {}).get(name)
        seen.append(route.tool_name if route else None)
        _FORCED.append(force_ask_reason)
        if route and force_ask_reason:  # as the real path answers a forced call
            return needs_approval_result(route.tool_name, force_ask_reason)
        return "OOP-RESULT" if route else None

    monkeypatch.setattr("services.unified_tools.try_run_oop_capability_tool", spy)
    return seen


@pytest.mark.parametrize("thinking_first", [True, False])
def test_ask_stream_oop_tool_across_threaded_steps(monkeypatch, thinking_first):  # B13c
    from routes.api_v1.chat import _iterate_abandonable

    seen = _oop_setup(monkeypatch)
    first = [LLMEvent("thinking", "t")] if thinking_first else []
    p = _Provider(
        first
        + [
            LLMEvent("text", "Writing."),
            LLMEvent("tool_call", tool_call=_tc("oop.write", {})),
            LLMEvent("end", stop_reason="tool_calls"),
        ],
        [LLMEvent("text", "Done."), LLMEvent("end", stop_reason="stop")],
    )
    monkeypatch.setattr(loop_mod.config, "get_llm_provider", lambda *a, **k: p)
    monkeypatch.setattr(loop_mod.config, "get_tool_chain_cap", lambda: 0)

    async def run():
        out = []
        # LUM-976: a member-only turn (nothing looked up), so the write runs.
        provenance = TurnProvenance(member_texts=["q"])
        async for ev in _iterate_abandonable(
            loop_mod.ask_stream("q", user_id="u1", thinking=True, provenance=provenance)
        ):
            out.append(ev)
        return out

    events = anyio.run(run)
    assert seen == ["oop.write"], "the capability route must be visible when the tool dispatches"
    assert not [e for e in events if e.type == "error"]
    tool_msgs = [m for m in p.calls[1]["messages"] if m["role"] == "tool"]
    assert tool_msgs[0]["content"] == "OOP-RESULT"
    assert OOP_TOOL_ROUTES.get() is None
    steps = [e.data for e in events if e.type == "step"]
    assert steps == [
        {
            "kind": "tool",
            "tool": "oop.write",
            "label": "Used a connected tool",
            "write": True,
            "ran": True,
        }
    ]


def test_ask_stream_oop_write_without_provenance_is_forced(monkeypatch):  # B13e (LUM-976)
    seen = _oop_setup(monkeypatch)
    p = _Provider(
        [
            LLMEvent("tool_call", tool_call=_tc("oop.write", {})),
            LLMEvent("end", stop_reason="tool_calls"),
        ],
        [LLMEvent("text", "Done."), LLMEvent("end", stop_reason="stop")],
    )
    monkeypatch.setattr(loop_mod.config, "get_llm_provider", lambda *a, **k: p)
    monkeypatch.setattr(loop_mod.config, "get_tool_chain_cap", lambda: 0)
    events = list(loop_mod.ask_stream("q", user_id="u1"))
    steps = [e.data for e in events if e.type == "step"]
    assert steps[0]["ran"] is False and steps[0]["needs_approval"] is True
    assert _FORCED == ["no_provenance"]
    assert seen == ["oop.write"]


# -- steps (B13, B13b, B13d) ---------------------------------------------------------------


def test_loop_step_per_tool_call(monkeypatch):  # B13
    p = _Provider(
        [
            LLMEvent("tool_call", tool_call=_tc("search_files", {"query": "SECRET-ARG"}, "1")),
            LLMEvent("tool_call", tool_call=_tc("search_files", {}, "2")),  # missing `query`
            LLMEvent("end", stop_reason="tool_calls"),
        ],
        [LLMEvent("text", "ok"), LLMEvent("end", stop_reason="stop")],
    )
    events = _drive(p, thinking=False, monkeypatch=monkeypatch)
    steps = [e.data for e in events if e.type == "step"]
    assert steps == [
        {
            "kind": "tool",
            "tool": "search_files",
            "label": "Searched your files",
            "write": False,
            "ran": True,
        },
        {
            "kind": "tool",
            "tool": "search_files",
            "label": "Searched your files",
            "write": False,
            "ran": False,
        },
    ]
    assert "SECRET-ARG" not in json.dumps(steps)


def test_loop_step_ran_false_when_tool_not_offered_and_when_cap_tripped(monkeypatch):  # B13
    from models.session_state import SessionParams
    from models.session_state import ToolChainBudget
    from models.session_state import initial_session_state

    monkeypatch.setattr(loop_mod, "run_tool", lambda *a, **k: "{}")
    params = SessionParams(
        user_id="u",
        system="s",
        tools=[],
        use_tools=True,
        model="m",
        auto_rag_point_ids=None,
        offered_tools_only=True,
    )
    state = initial_session_state(messages=[], chain_budget=None)
    _msgs, steps = loop_mod._dispatch_calls([_tc("write_thing", {})], params, state)
    assert steps[0]["ran"] is False and steps[0]["label"] == "Used a tool"
    # VERIFY-PLAN: a name no one defines is model text, so the step does not keep it.
    assert steps[0]["tool"] is None

    params = SessionParams(
        user_id="u", system="s", tools=None, use_tools=True, model="m", auto_rag_point_ids=None
    )
    state = initial_session_state(messages=[], chain_budget=ToolChainBudget(cap=1))
    _m, steps = loop_mod._dispatch_calls([_tc(), _tc(id_="2")], params, state)
    assert [s["ran"] for s in steps] == [True, False]


def test_tool_step_metadata(monkeypatch):  # B13b
    from models.tool_spec import ToolSpec
    from services.unified_tools import OopCapabilityToolRoute
    from services.unified_tools import oop_routes_scope

    from services import tools as tools_mod

    spec = ToolSpec(
        name="fake_writer",
        connector="c",
        action_type="a",
        is_write=True,
        definition={"name": "fake_writer"},
        handler=lambda i, *, user_id: "{}",
    )
    monkeypatch.setattr(tools_mod, "TOOL_SPECS", tools_mod.TOOL_SPECS + [spec])
    assert tools_mod.tool_step("fake_writer") == ("Used a Lumogis tool", True)
    assert tools_mod.tool_step("search_files") == ("Searched your files", False)
    assert tools_mod.tool_step("totally_unknown") == ("Used a tool", True)
    route = OopCapabilityToolRoute(
        base_url="http://x",
        capability_id="c",
        tool_name="oop.w",
        connector="c",
        action_type="oop.w",
        is_write=True,
        require_bearer=False,
        get_bearer=lambda: None,
    )
    with oop_routes_scope({"oop.w": route}):
        assert tools_mod.tool_step("oop.w") == ("Used a connected tool", True)
    assert tools_mod.tool_step("oop.w") == ("Used a tool", True)


def test_step_ran_true_when_tool_refuses_itself(monkeypatch):  # B13d
    from models.session_state import SessionParams
    from models.session_state import initial_session_state

    monkeypatch.setattr(
        loop_mod, "run_tool", lambda *a, **k: json.dumps({"error": "Permission denied"})
    )
    params = SessionParams(
        user_id="u", system="s", tools=None, use_tools=True, model="m", auto_rag_point_ids=None
    )
    state = initial_session_state(messages=[], chain_budget=None)
    msgs, steps = loop_mod._dispatch_calls([_tc()], params, state)
    assert "Permission denied" in msgs[0]["content"] and steps[0]["ran"] is True


# -- LUM-1191: "an action is starting", sent before a round that may write runs -------------


@pytest.mark.parametrize(
    ("name", "announced"),
    [("house_act", True), ("made_up_tool", True), ("search_files", False)],
)
def test_loop_says_an_action_is_starting_before_it_runs(monkeypatch, name, announced):
    seen: list[StreamEvent] = []
    seen_when_run: list[list[str]] = []

    def _run_tool(tool, args, **kw):
        seen_when_run.append([e.type for e in seen])
        return "{}"

    definition = {"name": name, "description": "d", "parameters": {"type": "object"}}
    p = _Provider(
        [LLMEvent("tool_call", tool_call=_tc(name)), LLMEvent("end", stop_reason="tool_calls")],
        [LLMEvent("text", "ok"), LLMEvent("end", stop_reason="stop")],
    )
    monkeypatch.setattr(loop_mod, "run_tool", _run_tool)
    monkeypatch.setattr(loop_mod.config, "get_llm_provider", lambda *a, **k: p)
    monkeypatch.setattr(loop_mod.config, "get_tool_chain_cap", lambda: 0)
    monkeypatch.setattr(loop_mod, "prepare_llm_tools_for_request", lambda uid: ([definition], None))
    monkeypatch.setattr("services.privacy_mode.resolve_model_for_request", lambda m, u: (m, {}))
    for event in loop_mod.ask_stream("q", model="claude", user_id="u1"):
        seen.append(event)

    types = [e.type for e in seen]
    assert types.count("action_started") == (1 if announced else 0)
    assert seen_when_run, "the tool ran"
    if announced:
        assert "action_started" in seen_when_run[0]
        assert types.index("action_started") < types.index("step")
        assert seen[types.index("action_started")] == StreamEvent("action_started", "")


def test_stream_completion_action_started_chunk():
    from routes.chat import stream_completion

    chunks = [
        json.loads(c[6:])
        for c in stream_completion(iter([StreamEvent("action_started", "")]), "m")
        if c.startswith("data: {")
    ]
    assert len(chunks) == 3  # first, the event, finish
    assert chunks[1]["lumogis"] == {"action_started": True}
    assert chunks[1]["choices"][0]["delta"] == {}
