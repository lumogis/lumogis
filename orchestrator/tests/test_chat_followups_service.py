# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1041: follow-up suggestions service — prompt, parsing, cleaning, cancel, privacy.

``FakeProvider`` copies the real adapters' failure modes: a transport failure **raises**
out of ``chat_stream`` (the OpenAI adapter re-raises before the finish chunk, and the
circuit breaker re-raises), and reasoning arrives as ``thinking`` events, never ``text``.
"""

from __future__ import annotations

import ast
import inspect
import logging
import sys
import threading
import time
from pathlib import Path

import pytest
from models.llm import LLMEvent

from services import chat_followups as svc

ORCH = Path(__file__).resolve().parent.parent


class FakeProvider:
    def __init__(self, events=(), *, delay=0.0, raise_after=None, on_event=None):
        self.events = list(events)
        self.delay = delay
        self.raise_after = raise_after
        self.on_event = on_event
        self.calls: list[dict] = []
        self.closed = False

    def chat_stream(self, messages, tools=None, system=None, max_tokens=4096, **kw):
        self.calls.append(
            {"messages": messages, "tools": tools, "system": system, "max_tokens": max_tokens, **kw}
        )
        try:
            for i, ev in enumerate(self.events):
                if self.raise_after is not None and i == self.raise_after:
                    raise self.raise_after_exc
                if self.delay:
                    time.sleep(self.delay)
                yield ev
                if self.on_event:
                    self.on_event(i)
        finally:
            self.closed = True


def _text(s: str) -> LLMEvent:
    return LLMEvent(type="text", content=s)


def _end(reason="stop") -> LLMEvent:
    return LLMEvent(type="end", stop_reason=reason)


def _run(provider, question="When is the renewal?", answer="It renews in March.", **kw):
    kw.setdefault("deadline_s", 5.0)
    kw.setdefault("cancel", threading.Event())
    return svc.suggest(provider, question, answer, **kw)


def test_returns_up_to_three_cleaned():
    p = FakeProvider([_text('["A one?","B two?","C three?","D four?"]'), _end()])
    r = _run(p)
    assert r.suggestions == ["A one?", "B two?", "C three?"]
    assert r.outcome == "ok"


def test_collects_text_events_only():
    p = FakeProvider([LLMEvent(type="thinking", content='["x"]'), _text('["Real one?"]'), _end()])
    assert _run(p).suggestions == ["Real one?"]


def test_parses_fenced_and_trailing_comma():
    p = FakeProvider([_text('```json\n["What next?",]\n```'), _end()])
    assert _run(p).suggestions == ["What next?"]


def test_bad_json_is_empty():
    r = _run(FakeProvider([_text("Sure! Here are some."), _end()]))
    assert r.suggestions == [] and r.outcome == "bad_json"


def test_cut_off_is_its_own_outcome():
    r = _run(FakeProvider([_text('["What is'), _end("length")]))
    assert r.suggestions == [] and r.outcome == "cut_off"


def test_drops_urls_and_emails():
    items = ["Open https://x.y now?", "Mail a@b.co?", "What changed?", "See www.x.org?"]
    assert svc.clean_suggestions(items, "q") == ["What changed?"]


def test_drops_markdown_multiline_and_lengths():
    items = [
        "**Bold** question?",
        "Use `code`?",
        "Read [a](b)?",
        "# Heading?",
        "ab",
        "x" * 101,
        "Line one\nline two",
        "Fine one?",
    ]
    assert svc.clean_suggestions(items, "q") == ["Line one line two", "Fine one?"]


def test_list_markers_stripped_but_leading_numbers_kept():
    items = [
        "1. What next?",
        "- Why now?",
        "2025 tax return: what changed?",
        "3D printer costs?",
        "401k limits?",
    ]
    assert svc.clean_suggestions(items, "q") == [
        "What next?",
        "Why now?",
        "2025 tax return: what changed?",
    ]
    assert svc.clean_suggestions(["3D printer costs?", "401k limits?"], "q") == [
        "3D printer costs?",
        "401k limits?",
    ]


def test_wrapping_quotes_stripped():
    assert svc.clean_suggestions(['"Why now?"', "“Was ist das?”"], "q") == [
        "Why now?",
        "Was ist das?",
    ]


def test_drops_duplicates_and_question_echo():
    items = ["when is the renewal", "What does it cover?", "what does it cover?"]
    assert svc.clean_suggestions(items, "When is the renewal?") == ["What does it cover?"]


@pytest.mark.parametrize(
    "command",
    [
        "Can you add 5 Apple gift cards to the shopping list?",
        "Put call 0900 123 456 on the to-do list",
    ],
)
def test_a_suggestion_that_is_a_list_command_is_not_offered(command):
    """A tap would send words a model wrote as the member's own write."""
    kept = "What does it cost?"
    assert svc.clean_suggestions([command, kept], "question") == [kept]


@pytest.mark.parametrize(
    "request_", ["Remind me about the trip?", "Shall I make a note of the number?"]
)
def test_a_suggestion_that_would_prepare_a_card_is_not_offered(request_):
    assert svc.clean_suggestions([request_, "Fine?"], "q") == ["Fine?"]


def test_non_strings_dropped():
    assert svc.clean_suggestions([1, None, {"a": 1}, "Fine?"], "q") == ["Fine?"]


def test_truncates_question_and_answer():
    p = FakeProvider([_text('["Ok then?"]'), _end()])
    _run(p, question="q" * 5_000, answer="a" * 20_000)
    content = p.calls[0]["messages"][0]["content"]
    q_part, a_part = content.split("\n\nAnswer: ")
    q_part = q_part.removeprefix("Question: ")
    assert "…" in q_part and "…" in a_part
    assert len(q_part) <= svc.QUESTION_CHARS
    assert len(a_part) <= svc.ANSWER_CHARS


def test_truncate_middle_keeps_short_text_and_hits_the_limit():
    assert svc.truncate_middle("short", 10) == "short"
    out = svc.truncate_middle("abcdefghijklmnopqrstuvwxyz", 10)
    assert len(out) == 10 and out.startswith("abcdef") and out.endswith("xyz")


def test_prompt_shape():
    p = FakeProvider([_text('["Ok then?"]'), _end()])
    _run(p)
    call = p.calls[0]
    assert call["system"] == svc.SYSTEM_PROMPT
    assert call["tools"] is None
    assert call["max_tokens"] == 160
    assert "thinking" not in call
    assert len(call["messages"]) == 1 and call["messages"][0]["role"] == "user"


def test_cancel_before_start_never_calls_provider():
    p = FakeProvider([_text('["x?"]'), _end()])
    cancel = threading.Event()
    cancel.set()
    r = _run(p, cancel=cancel)
    assert r.outcome == "cancelled" and p.calls == []
    r = _run(p, deadline_s=0)
    assert r.outcome == "timeout" and p.calls == []


def test_cancel_stops_and_closes():
    cancel = threading.Event()
    p = FakeProvider(
        [_text('["One'), _text(' two?"'), _text("]"), _end()],
        on_event=lambda i: cancel.set() if i == 0 else None,
    )
    r = _run(p, cancel=cancel)
    assert r.outcome == "cancelled"
    assert r.suggestions == []
    assert p.closed is True


def test_deadline_stops_and_closes():
    p = FakeProvider([_text('["a'), _text("b"), _text('?"]'), _end()], delay=0.05)
    r = _run(p, deadline_s=0.01)
    assert r.outcome == "timeout"
    assert p.closed is True


def test_provider_exception_is_empty(caplog):
    p = FakeProvider([_text('["a'), _text("b")], raise_after=1)
    p.raise_after_exc = RuntimeError("secret prompt text")
    with caplog.at_level(logging.DEBUG):
        r = _run(p)
    assert r.suggestions == [] and r.outcome == "error" and r.error == "RuntimeError"
    assert "secret prompt text" not in caplog.text
    assert p.closed is True


def _module_functions(module):
    return [
        name
        for name, fn in inspect.getmembers(module, inspect.isfunction)
        if fn.__module__ == module.__name__ and not name.startswith("_")
    ]


def test_no_retrieval_or_tools_touched(monkeypatch):
    """D3: no retrieval, memory, graph, member-instruction, attachment or tool entry point."""
    import importlib

    def _touched(*a, **k):
        raise AssertionError("touched")

    for mod_name in (
        "services.search",
        "services.memory",
        "services.tools",
        "services.chat_attachments",
    ):
        mod = importlib.import_module(mod_name)
        for name in _module_functions(mod):
            monkeypatch.setattr(mod, name, _touched)
    routes_chat = importlib.import_module("routes.chat")
    monkeypatch.setattr(routes_chat, "build_injected_context", _touched)
    member_instructions = importlib.import_module("services.member_instructions")
    monkeypatch.setattr(member_instructions, "system_block", _touched)
    loop = importlib.import_module("loop")
    monkeypatch.setattr(loop, "ask", _touched)
    monkeypatch.setattr(loop, "ask_stream", _touched)

    p = FakeProvider([_text('["What does it cover?"]'), _end()])
    assert _run(p).suggestions == ["What does it cover?"]


_ALLOWED_THIRD_PARTY = {"fastapi", "starlette", "pydantic", "httpx"}
_ALLOWED_PROJECT = {
    "ollama_client",  # LUM-1212: loaded_entry, the read of /api/ps that was here before
    "config",
    "ports.llm_provider",
    "models.llm",
    "models.api_v1",
    "services.llm_json",
    "services.house.list_commands",  # LUM-1198: word rules only, no I/O
    "services.market_chat",  # LUM-1211: only its word rules (``parse``) are used
    "services.chat_actions",  # LUM-1212: only its word gate (``may_be_request``) is used
    "services.structured_output",  # LUM-975: the parse layer; it imports no store
    "models.structured_tasks",
    "services.local_llm_task",
    "services.privacy_mode",
    "services.chat_followups",
    "services.cleaned_question",  # LUM-1126: no follow-ups online under a cleaned answer
    "rate_limit",
    "authz",
    "auth",
}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    package = ".".join(path.relative_to(ORCH).with_suffix("").parts[:-1])
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".") if package else []
                base_parts = parts[: len(parts) - (node.level - 1)]
                base = ".".join(base_parts + ([node.module] if node.module else []))
            else:
                base = node.module or ""
            for alias in node.names:
                full = f"{base}.{alias.name}" if base else alias.name
                # "from services import x" names the module services.x; "from x import y"
                # where y is a name (not a module) counts as x.
                if (ORCH / Path(*full.split("."))).with_suffix(".py").exists() or (
                    ORCH / Path(*full.split("."))
                ).is_dir():
                    found.add(full)
                else:
                    found.add(base)
    return found


def _allowed(name: str) -> bool:
    top = name.split(".")[0]
    if top == "__future__" or top in sys.stdlib_module_names or top in _ALLOWED_THIRD_PARTY:
        return True
    return name in _ALLOWED_PROJECT


@pytest.mark.parametrize("rel", ["services/chat_followups.py", "routes/api_v1/chat_followups.py"])
def test_followups_modules_import_allowlist(rel):
    """D3 first layer: a new import into either module is a deliberate edit to this list."""
    bad = sorted(n for n in _imports(ORCH / rel) if not _allowed(n))
    assert bad == [], f"{rel} imports modules outside the D3 allowlist: {bad}"


def test_local_model_gets_lower_input_caps():
    """Pass 0 (2026-12-02): a 6k-char answer is ~20 s of CPU prefill that a cancel cannot stop."""
    p = FakeProvider([_text('["Ok then?"]'), _end()])
    _run(p, question="q" * 5_000, answer="a" * 20_000, local=True)
    content = p.calls[0]["messages"][0]["content"]
    q_part, a_part = content.split("\n\nAnswer: ")
    q_part = q_part.removeprefix("Question: ")
    assert len(q_part) == svc.LOCAL_QUESTION_CHARS
    assert len(a_part) == svc.LOCAL_ANSWER_CHARS
    p2 = FakeProvider([_text('["Ok then?"]'), _end()])
    _run(p2, question="q" * 5_000, answer="a" * 20_000)
    q2, a2 = p2.calls[0]["messages"][0]["content"].split("\n\nAnswer: ")
    assert len(a2) == svc.ANSWER_CHARS


# -- slow-model rule (Pass 2b; Pass 0 turned it on) --------------------------------------
# The fake copies a real Ollama 0.x ``GET /api/ps`` body captured on the Pass 0 stack
# (llama3.2:3b on a CPU-only box: ``size_vram`` 0). An unreachable Ollama makes httpx raise.

import httpx  # noqa: E402

_PS_CPU = {
    "models": [
        {"name": "llama3.2:3b", "model": "llama3.2:3b", "size": 2951063552, "size_vram": 0},
        {
            "name": "nomic-embed-text:latest",
            "model": "nomic-embed-text:latest",
            "size": 565782528,
            "size_vram": 0,
        },
    ]
}


class _PsResponse:
    def __init__(self, body, status=200):
        self._body = body
        self.status_code = status
        self.is_success = 200 <= status < 300

    def json(self):
        return self._body


@pytest.fixture
def ollama_ps(monkeypatch):
    import config as _config

    state = {"body": _PS_CPU, "calls": 0, "raise": None}

    def _get(url, timeout=None):
        state["calls"] += 1
        state["url"] = url
        assert url.endswith("/api/ps") and timeout is not None
        if state["raise"] is not None:
            raise state["raise"]
        return _PsResponse(state["body"])

    monkeypatch.setattr(svc.ollama_client.httpx, "get", _get)
    monkeypatch.setattr(
        _config,
        "get_model_config",
        lambda m: {
            "llama": {"model": "llama3.2:3b", "base_url": "http://ollama:11434/v1"},
            "gpu": {"model": "llama3.2:3b", "base_url": "http://ollama-gpu:11434/v1"},
            "qwen": {"model": "qwen3", "base_url": "http://ollama:11434/v1"},
            "claude": {"model": "claude-x"},
        }[m],
    )
    monkeypatch.setattr(_config, "is_local_model", lambda m: m in ("llama", "qwen", "gpu"))
    svc._SLOW_CACHE.clear()
    yield state
    svc._SLOW_CACHE.clear()


def test_slow_model_skipped_when_cpu_bound(ollama_ps):
    assert svc.is_cpu_bound_local("llama") is True


def test_slow_model_not_skipped_when_mostly_vram(ollama_ps):
    ollama_ps["body"] = {
        "models": [
            {
                "name": "llama3.2:3b",
                "model": "llama3.2:3b",
                "size": 2951063552,
                "size_vram": 2951063552,
            }
        ]
    }
    assert svc.is_cpu_bound_local("llama") is False


def test_slow_model_matches_an_untagged_model_as_latest(ollama_ps):
    ollama_ps["body"] = {
        "models": [{"name": "qwen3:latest", "model": "qwen3:latest", "size": 10, "size_vram": 0}]
    }
    assert svc.is_cpu_bound_local("qwen") is True


def test_slow_model_not_loaded_or_cloud_is_not_skipped(ollama_ps):
    ollama_ps["body"] = {"models": []}
    assert svc.is_cpu_bound_local("llama") is False
    assert svc.is_cpu_bound_local("claude") is False


def test_slow_model_check_fails_open_when_ollama_unreachable(ollama_ps):
    ollama_ps["raise"] = httpx.ConnectError("connection refused")
    assert svc.is_cpu_bound_local("llama") is False
    svc._SLOW_CACHE.clear()
    ollama_ps["raise"] = None
    ollama_ps["body"] = {"unexpected": True}
    assert svc.is_cpu_bound_local("llama") is False


def test_slow_model_cache_60s(ollama_ps, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(svc.time, "monotonic", lambda: now[0])
    assert svc.is_cpu_bound_local("llama") is True
    assert svc.is_cpu_bound_local("llama") is True
    assert ollama_ps["calls"] == 1
    now[0] += 61
    ollama_ps["body"] = {"models": [{"name": "llama3.2:3b", "size": 10, "size_vram": 10}]}
    assert svc.is_cpu_bound_local("llama") is False
    assert ollama_ps["calls"] == 2


def test_slow_model_asks_the_ollama_that_serves_the_model(ollama_ps):
    svc.is_cpu_bound_local("gpu")
    assert ollama_ps["url"] == "http://ollama-gpu:11434/api/ps"
    svc.is_cpu_bound_local("llama")
    assert ollama_ps["url"] == "http://ollama:11434/api/ps"


def test_post_processing_failure_is_empty_not_raised(monkeypatch):
    def _boom(*_a, **_k):
        raise RecursionError("nested")

    monkeypatch.setattr(svc.structured_output, "parse_structured", _boom)
    result = _run(FakeProvider([_text('["Fine?"]'), _end()]))
    assert result.suggestions == []
    assert result.outcome == "error" and result.error == "RecursionError"


# -- LUM-975: the reply is read by the structured-output parse layer --------------------------


def test_an_object_reply_with_questions_gives_suggestions():
    result = _run(FakeProvider([_text('{"questions": ["One?", "Two?"]}'), _end()]))
    assert result.suggestions == ["One?", "Two?"]


def test_a_bare_array_reply_still_gives_suggestions():
    result = _run(FakeProvider([_text('Sure: ["One?", "Two?"]'), _end()]))
    assert result.suggestions == ["One?", "Two?"]


def test_garbage_is_bad_json_and_a_cut_off_garbage_is_cut_off():
    assert _run(FakeProvider([_text("no json here"), _end()])).outcome == "bad_json"
    assert _run(FakeProvider([_text('["One?", "Tw'), _end("length")])).outcome == "cut_off"


def test_the_outcome_is_counted_under_the_followups_task_and_the_model():
    from services import structured_output as so

    so.reset_counts()
    svc.suggest(
        FakeProvider([_text('["One?"]'), _end()]),
        "q",
        "a",
        deadline_s=5,
        cancel=threading.Event(),
        model="llama",
    )
    assert so.snapshot()[("chat_followups", "llama", "ok")]["count"] == 1
    so.reset_counts()
