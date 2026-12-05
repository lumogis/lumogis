# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-974: the three silent-loss records, the shortfall rule and require_complete."""

from __future__ import annotations

import logging

import pytest
from models.llm import LLMResponse

from services import llm_truncation as lt


@pytest.mark.parametrize(
    ("estimate", "real", "expected"),
    [
        (7458, 26, True),  # the live finding: 26 tokens read of 7,458 sent
        (7458, 7458, False),
        (1000, 499, True),
        (1000, 500, False),  # strictly below the ratio
        (511, 10, False),  # under the floor
        (5000, None, False),  # the provider reported no usage
    ],
)
def test_prompt_shortfall_rule(estimate, real, expected) -> None:
    assert lt.prompt_shortfall(estimate, real) is expected


def test_record_lines(monkeypatch, caplog) -> None:
    monkeypatch.delenv("OLLAMA_CONTEXT_LENGTH", raising=False)
    with caplog.at_level(logging.WARNING, logger=lt.__name__):
        lt.record_prompt_truncated(model="m", sent_estimate=7000, prompt_tokens=20)
        lt.record_output_truncated(model="m", max_tokens=512)
        lt.record_tool_arguments_invalid(model="m", tool="t", length=9, error="not valid JSON (x)")
    msgs = [r.getMessage() for r in caplog.records]
    assert len(msgs) == 3
    assert msgs[0].startswith("llm_prompt_truncated") and "OLLAMA_CONTEXT_LENGTH=8192" in msgs[0]
    assert msgs[1].startswith("llm_output_truncated")
    assert "max_tokens" in msgs[1] and "context filled" in msgs[1]
    assert msgs[2].startswith("llm_tool_arguments_invalid")


def test_require_complete() -> None:
    for reason in ("stop", "tool_calls"):
        resp = LLMResponse(text="x", stop_reason=reason)
        assert lt.require_complete(resp, task="t") is resp
    with pytest.raises(lt.LLMOutputTruncated) as exc:
        lt.require_complete(
            LLMResponse(text="SECRET half answer", stop_reason="length"), task="entity_extraction"
        )
    assert "entity_extraction" in str(exc.value)
    assert "SECRET" not in str(exc.value)


def test_is_cut_off() -> None:
    # VERIFY-PLAN: one helper for the three "length" checks (require_complete, the session
    # summary salvage, the bounded composer completion).
    assert lt.is_cut_off(LLMResponse(text="x", stop_reason="length"))
    assert not lt.is_cut_off(LLMResponse(text="x", stop_reason="stop"))
    assert not lt.is_cut_off(LLMResponse(text="x", stop_reason="tool_calls"))
    assert not lt.is_cut_off(object())  # a bare test fake without stop_reason


def test_record_lines_carry_no_content(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger=lt.__name__):
        lt.record_tool_arguments_invalid(
            model="llama",
            tool="search_files",
            length=42,
            error="not valid JSON (Expecting value at char 0)",
        )
    (msg,) = [r.getMessage() for r in caplog.records]
    for part in (
        "llm_tool_arguments_invalid",
        "search_files",
        "length=42",
        "Expecting value at char 0",
    ):
        assert part in msg


def test_tool_name_logged_safely(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger=lt.__name__):
        lt.record_tool_arguments_invalid(
            model="m", tool="x\nINJECTED " + "a" * 200, length=1, error="e"
        )
    (msg,) = [r.getMessage() for r in caplog.records]
    assert "\n" not in msg
    assert msg.count("a") <= 64
