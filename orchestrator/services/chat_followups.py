# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Suggested follow-up questions under a chat answer (LUM-1041).

One short call on the model that wrote the answer turns the question and the answer
into at most three short follow-up questions. The call sees only those two strings: no
retrieval, no tools, no memory, no history, no stored data. Nothing is stored.

The reply is read by the structured-output helper's parse layer (LUM-975), which counts the
outcome per model. The call itself stays streamed and unconstrained: a ``response_schema`` on
``chat_stream`` is Later work in LUM-975.

LUM-1046: the sensitivity router must clean this call too; it passes
resolve_model_for_request in routes/api_v1/chat_followups.py.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass

import httpx
from models.llm import LLMEvent
from models.structured_tasks import FollowUpsReply
from ports.llm_provider import LLMProvider
from services.llm_json import parse_json_list

import config
from services import structured_output

_log = logging.getLogger(__name__)

MAX_SUGGESTIONS = 3
QUESTION_CHARS = 2_000
ANSWER_CHARS = 6_000
# Local models get less (Pass 0, 2026-12-02, llama3.2:3b on a 6-CPU box): a 6,000-char answer
# was ~1,300 tokens and ~20 s of prefill on every core, and a cancel cannot stop a prefill
# (it lands at the first token). These caps halve that.
LOCAL_QUESTION_CHARS = 1_000
LOCAL_ANSWER_CHARS = 3_000
MAX_TOKENS = 160
LOCAL_DEADLINE_S = 45.0
CLOUD_DEADLINE_S = 15.0
MIN_LEN = 3
MAX_LEN = 100

SYSTEM_PROMPT = (
    "Suggest up to three short questions the person might ask next about this answer. "
    "Use the same language as the question. Keep each under 12 words. "
    "Reply with a JSON array of strings only."
)

_WS = re.compile(r"\s+")
# A marker must be followed by whitespace, so "2025 tax return: …", "3D printer …" and
# "401k limits?" stay whole.
_LIST_MARKER = re.compile(r"^(?:[-*•]|\d{1,2}[.)])\s+")
_URL = re.compile(r"https?://|www\.", re.IGNORECASE)
_EMAIL = re.compile(r"\S+@\S+\.\S+")
_QUOTE_PAIRS = {'"': '"', "'": "'", "“": "”", "‘": "’", "«": "»", "„": "“"}
_MARKDOWN_TOKENS = ("`", "**", "__", "[", "](")


@dataclass(frozen=True)
class FollowUpResult:
    """``outcome`` (and ``error``, an exception class name) are for the log line only."""

    suggestions: list[str]
    skipped: str | None = None
    outcome: str = "ok"  # ok | empty | bad_json | cut_off | timeout | cancelled | error
    error: str | None = None


def truncate_middle(text: str, limit: int) -> str:
    """Keep the start and the end of ``text``, joined by "…", in at most ``limit`` chars."""
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head - 1
    return text[:head] + "…" + (text[-tail:] if tail > 0 else "")


def build_messages(question: str, answer: str, *, local: bool = False) -> list[dict]:
    q = truncate_middle(question, LOCAL_QUESTION_CHARS if local else QUESTION_CHARS)
    a = truncate_middle(answer, LOCAL_ANSWER_CHARS if local else ANSWER_CHARS)
    return [{"role": "user", "content": f"Question: {q}\n\nAnswer: {a}"}]


def _key(text: str) -> str:
    return text.casefold().rstrip("?？ ").strip()


def _unquote(text: str) -> str:
    if len(text) >= 2 and _QUOTE_PAIRS.get(text[0]) == text[-1]:
        return text[1:-1].strip()
    return text


def clean_suggestions(items: list, question: str) -> list[str]:
    """Keep at most three short, plain, distinct questions; drop anything link-like."""
    out: list[str] = []
    seen = {_key(question)}
    for item in items:
        if not isinstance(item, str):
            continue
        text = _WS.sub(" ", item).strip()
        text = _unquote(text)
        text = _LIST_MARKER.sub("", text, count=1).strip()
        if any(tok in text for tok in _MARKDOWN_TOKENS) or text.startswith("#"):
            continue
        if _URL.search(text) or _EMAIL.search(text):
            continue
        if not (MIN_LEN <= len(text) <= MAX_LEN):
            continue
        key = _key(text)
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) == MAX_SUGGESTIONS:
            break
    return out


def suggest(
    provider: LLMProvider,
    question: str,
    answer: str,
    *,
    deadline_s: float,
    cancel: threading.Event,
    local: bool = False,
    model: str = "unknown",
) -> FollowUpResult:
    """One short, cancellable model call → at most three cleaned follow-up questions.

    Runs in a worker thread. Never raises. Cancel and the deadline are checked before
    the provider is called and before each event; during an Ollama prefill there is no
    event, so a cancel lands at the first token; a hung cloud call likewise holds its slot
    and permits until the SDK gives up (120 s timeout, 2 retries). A per-call timeout on the
    LLM port (with no retries for this call) is Later in LUM-1041. Closing the generator
    closes the HTTP stream (adapter refactor).
    """
    start = time.monotonic()

    def _stopped() -> str | None:
        if cancel.is_set():
            return "cancelled"
        if time.monotonic() >= start + deadline_s:
            return "timeout"
        return None

    stop = _stopped()
    if stop:
        # A worker that starts after its caller left never starts a prefill.
        return FollowUpResult([], outcome=stop)

    gen = None
    parts: list[str] = []
    end: LLMEvent | None = None
    try:
        gen = provider.chat_stream(
            build_messages(question, answer, local=local),
            tools=None,
            system=SYSTEM_PROMPT,
            max_tokens=MAX_TOKENS,
        )
        stop = _stopped()
        if stop:
            return FollowUpResult([], outcome=stop)
        for ev in gen:
            stop = _stopped()
            if stop:
                return FollowUpResult([], outcome=stop)
            if ev.type == "text":
                parts.append(ev.content or "")
            elif ev.type == "end":
                end = ev
                break
            # "thinking" and "tool_call" are ignored: reasoning is never a suggestion.
    except Exception as exc:  # noqa: BLE001 — never raises; the class name is logged, not the text
        return FollowUpResult([], outcome="error", error=type(exc).__name__)
    finally:
        if gen is not None:
            try:
                gen.close()
            except Exception:  # noqa: BLE001
                pass

    try:
        parsed = structured_output.parse_structured(
            "".join(parts),
            FollowUpsReply,
            task="chat_followups",
            model=model,
            # A wrapper under any other key ({"suggestions": [...]}) was read before: the span
            # from the first "[" to the last "]".
            salvage=parse_json_list,
        )
        if not parsed.ok:
            cut = end is not None and end.stop_reason == "length"
            if parsed.reason == "invalid_json" and cut:
                return FollowUpResult([], outcome="cut_off")
            return FollowUpResult([], outcome="bad_json")
        cleaned = clean_suggestions(parsed.value.questions, question)
    except Exception as exc:  # noqa: BLE001 — e.g. RecursionError on deeply nested output
        return FollowUpResult([], outcome="error", error=type(exc).__name__)
    if not cleaned:
        return FollowUpResult([], outcome="empty")
    return FollowUpResult(cleaned)


# -- slow-model rule (LUM-1041 Pass 2b) ---------------------------------------------------
# Pass 0 (2026-12-02, llama3.2:3b, 6 CPUs, no GPU) turned this on: a follow-up evicted the
# chat's prompt cache on the one-slot Ollama, so the NEXT answer's first token came after a
# median 48 s instead of 0.8 s (also when the follow-up was aborted by typing), and a
# compose-refine behind a follow-up missed its 15 s budget 3 times in 10. On a model that
# Ollama runs mostly on the CPU, follow-ups are skipped.

_SLOW_TTL_S = 60.0
_SLOW_CACHE: dict[str, tuple[float, bool]] = {}
_SLOW_LOCK = threading.Lock()


def _ollama_tag(name: str) -> str:
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def _cpu_bound_now(model: str) -> bool:
    try:
        cfg = config.get_model_config(model)
    except Exception:  # noqa: BLE001 — unknown model: do not skip
        return False
    ollama_id = str(cfg.get("model") or "")
    if not ollama_id:
        return False
    # Ask the Ollama that serves this model (its base_url without /v1), else OLLAMA_URL.
    base = str(cfg.get("base_url") or "").rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    url = base or os.environ.get("OLLAMA_URL", "http://ollama:11434").rstrip("/")
    try:
        r = httpx.get(f"{url}/api/ps", timeout=2.0)
        if not r.is_success:
            return False
        entries = r.json().get("models") or []
    except Exception:  # noqa: BLE001 — Ollama unreachable or odd body: do not skip
        return False
    want = _ollama_tag(ollama_id)
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        names = {_ollama_tag(str(entry.get(k) or "")) for k in ("name", "model")}
        if want not in names:
            continue
        size = entry.get("size")
        vram = entry.get("size_vram")
        if not isinstance(size, int) or not isinstance(vram, int) or size <= 0:
            return False
        return vram < 0.5 * size
    return False  # not loaded: do not skip


def is_cpu_bound_local(model: str) -> bool:
    """True when ``model`` is a local model that Ollama holds mostly in system memory.

    Reads Ollama ``GET /api/ps`` (2 s timeout), cached per model for 60 s. A cloud model, a
    model that is not loaded and an unreachable Ollama all give ``False`` (do not skip).
    """
    if not config.is_local_model(model):
        return False
    now = time.monotonic()
    with _SLOW_LOCK:
        hit = _SLOW_CACHE.get(model)
        if hit is not None and now - hit[0] < _SLOW_TTL_S:
            return hit[1]
    value = _cpu_bound_now(model)
    with _SLOW_LOCK:
        _SLOW_CACHE[model] = (now, value)
    return value
