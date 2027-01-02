# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A scripted model and model entries for the agent tests (LUM-1201).

The model's failures are the real SDK classes, as ``adapters.openai_llm`` lets them through.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime
from datetime import timezone
from types import SimpleNamespace

from models.llm import LLMResponse
from models.llm import LLMToolCall
from services.context_budget import estimate_tokens

import config
from services import agent_tools

_OLLAMA = {"adapter": "openai", "base_url": "http://ollama:11434/v1", "model": "m", "tools": True}

MODELS = {
    "house": dict(_OLLAMA),
    "online": {"adapter": "anthropic", "model": "c", "api_key_env": "ANTHROPIC_API_KEY"},
    "far": {**_OLLAMA, "base_url": "http://ollama.example.net:11434/v1"},
    "proxied": {**_OLLAMA, "proxy_url": "http://litellm:4000"},
}


def calls(*named: tuple[str, dict]) -> LLMResponse:
    return LLMResponse(
        text="",
        tool_calls=[LLMToolCall(f"c{i}-{n}", n, a) for i, (n, a) in enumerate(named)],
        stop_reason="tool_calls",
    )


def says(text: str) -> LLMResponse:
    return LLMResponse(text=text, stop_reason="stop")


class ScriptedModel:
    """``reading`` answers the calls of the tool loop, ``writing`` the structured call.

    An item is a response, an exception to raise, or a function of the call.
    """

    def __init__(self, reading=(), writing=()):
        self.reading = list(reading)
        self.writing = list(writing)
        self.requests: list[dict] = []
        self.built: list[dict] = []

    def chat(self, messages, tools=None, system=None, max_tokens=4096, **kwargs):
        request = {
            "messages": copy.deepcopy(messages),
            "tools": tools,
            "system": system,
            "max_tokens": max_tokens,
            **kwargs,
        }
        self.requests.append(request)
        queue = self.writing if "response_schema" in kwargs else self.reading
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if callable(item):
            item = item(request)
        if isinstance(item, BaseException):
            raise item
        return item

    @property
    def written(self) -> list[dict]:
        return [r for r in self.requests if "response_schema" in r]

    @property
    def read(self) -> list[dict]:
        return [r for r in self.requests if "response_schema" not in r]

    def install(self, monkeypatch) -> "ScriptedModel":
        def get_llm_provider(
            model, *, user_id=None, approval=None, breaker_scope=None, local_only=False
        ):
            self.built.append(
                {"model": model, "user_id": user_id, "scope": breaker_scope, "local": local_only}
            )
            return self

        monkeypatch.setattr(config, "_models_config", copy.deepcopy(MODELS))
        monkeypatch.setattr(config, "get_llm_provider", get_llm_provider)
        return self


def tool_messages(request: dict) -> list[str]:
    return [m["content"] for m in request["messages"] if m["role"] == "tool"]


def request_tokens(request: dict) -> int:
    """The estimate of one recorded request and its reply, as Core plans it."""
    total = estimate_tokens(request["system"]) + request["max_tokens"]
    if request["tools"]:
        total += estimate_tokens(json.dumps(request["tools"]))
    for message in request["messages"]:
        total += estimate_tokens(message.get("content") or "")
        for call in message.get("tool_calls") or []:
            total += estimate_tokens(json.dumps(call))
    return total


def fake_notes(monkeypatch, title: str, text: str) -> None:
    """``find_notes`` returns five new notes with this title and text every time."""
    count = [0]
    when = datetime(2026, 12, 25, tzinfo=timezone.utc)

    def listed(ms, **kwargs):
        count[0] += 1
        return [SimpleNamespace(id=f"m{count[0]}-{i}", updated_at=when) for i in range(5)], 5

    def note(ms, *, capture_id, **kwargs):
        return SimpleNamespace(id=capture_id, title=title, in_chat=True, updated_at=when)

    monkeypatch.setattr(agent_tools, "list_captures", listed)
    monkeypatch.setattr(agent_tools, "get_capture", note)
    monkeypatch.setattr(agent_tools, "note_body", lambda detail: text)
