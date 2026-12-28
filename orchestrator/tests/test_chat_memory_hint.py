# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-124 Slice 1 / LUM-1006 — memory hint in the per-request chat system note."""

from __future__ import annotations

from services.context_budget import allocate
from services.context_budget import get_budget
from services.context_budget import truncate_messages


def _expected_trimmed(history: list[dict]) -> list[dict]:
    budget = get_budget("claude")
    budget_plan = allocate(
        budget,
        {
            "system": 0.10,
            "session_context": 0.075,
            "entities": 0.05,
            "plugin_context": 0.02,
            "history": 0.58,
            "documents": 0.05,
            "response": 0.125,
        },
    )
    return truncate_messages(history, max_tokens=budget_plan.get("history"))


def _setup(monkeypatch, *, hint: bool, sanitiser: bool, hits: bool = True) -> None:
    import config as cfg

    class _Hit:
        summary = "session memory line"
        scope = "personal"
        session_id = "sid-1"

    monkeypatch.setattr(
        "services.memory.retrieve_context", lambda *a, **k: [_Hit()] if hits else []
    )
    monkeypatch.setattr("services.auto_rag.retrieve_document_context", lambda *a, **k: [])
    monkeypatch.setattr(cfg, "get_graph_mode", lambda: "disabled")
    monkeypatch.setattr(cfg, "get_memory_hint_enabled", lambda: hint)
    monkeypatch.setattr(cfg, "is_injection_sanitiser_enabled", lambda: sanitiser)


def test_memory_hint_in_note_when_enabled(monkeypatch) -> None:
    from routes.chat import build_injected_context

    _setup(monkeypatch, hint=True, sanitiser=False)
    hist_in = [{"role": "assistant", "content": "prior"}]
    result = build_injected_context("hello there", hist_in, "claude", "default")
    assert result.system_note is not None
    assert "may be out of date or wrong" in result.system_note
    # LUM-1054: the block sits above the (short) history.
    assert result.messages[1:] == _expected_trimmed(hist_in)
    assert result.messages[0]["role"] == "user"
    assert "session memory line" in result.messages[0]["content"]


def test_memory_hint_in_note_when_enabled_sanitiser_path(monkeypatch) -> None:
    from routes.chat import build_injected_context

    _setup(monkeypatch, hint=True, sanitiser=True)
    result = build_injected_context("hello there", [], "claude", "default")
    assert "may be out of date or wrong" in result.system_note
    assert all(m["role"] != "assistant" for m in result.messages)
    assert "<lumogis_injected_context" in result.messages[-1]["content"]


def test_memory_hint_disabled(monkeypatch) -> None:
    from routes.chat import build_injected_context

    _setup(monkeypatch, hint=False, sanitiser=False)
    result = build_injected_context("hello", [], "claude", "default")
    assert result.system_note
    assert "out of date" not in result.system_note
    assert all(m["role"] != "assistant" for m in result.messages)


def test_memory_hint_skipped_when_no_fragments(monkeypatch) -> None:
    from routes.chat import build_injected_context

    import config as cfg

    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **k: [])
    monkeypatch.setattr("services.auto_rag.retrieve_document_context", lambda *a, **k: [])
    monkeypatch.setattr(cfg, "get_graph_mode", lambda: "disabled")

    hist = [{"role": "assistant", "content": "x" * 200}]
    result = build_injected_context("zzz", hist, "claude", "default")
    assert result.messages == _expected_trimmed(hist)
    assert result.system_note is None
