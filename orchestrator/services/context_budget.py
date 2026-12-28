# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Context window budget management.

Provides model-aware token budgets so LLM calls never exceed the
model's practical context limit. Each model in config/models.yaml
has a context_budget field; models without it fall back to 2048, except Ollama
models, which use the Ollama planning ceiling (``OLLAMA_CONTEXT_LENGTH`` times a
planning factor, LUM-974). Every Ollama budget is capped at that ceiling.

Named fractional slots (``allocate`` reserves) include ``entities`` for
CONTEXT_BUILDING / ``[Graph]`` corpus lines — distinct from ``plugin_context``
for other hook subscribers — and ``documents`` for LUM-308 auto-RAG chat
injection (session → documents → graph assembly order).
"""

import logging
from dataclasses import dataclass
from dataclasses import field

import config

_log = logging.getLogger(__name__)

_DEFAULT_BUDGET = 2048

# A plain chat turn's history share of the model's budget (unused attachment room goes
# back to history). The chat context builder and the chat router (Auto's "too long for
# the local model") both read it through :func:`history_budget`, so they cannot drift.
HISTORY_SHARE_PLAIN = 0.58


def get_budget(model_alias: str) -> int:
    """Read context_budget from models.yaml; Ollama models are capped at the ceiling.

    A model without ``context_budget`` falls back to 2048 (with a warning), except an
    Ollama model, which gets ``config.get_ollama_planning_ceiling()`` (LUM-974).
    """
    try:
        cfg = config.get_model_config(model_alias)
        budget = cfg.get("context_budget")
        if config.is_ollama_config(cfg):
            ceiling = config.get_ollama_planning_ceiling()
            if budget is None:
                return ceiling
            capped = min(int(budget), ceiling)
            if capped < int(budget):
                _log.debug(
                    "context_budget for '%s' capped at %d (OLLAMA_CONTEXT_LENGTH)",
                    model_alias,
                    capped,
                )
            return capped
        if budget is not None:
            return int(budget)
    except (ValueError, KeyError):
        pass
    _log.warning(
        "No context_budget for model '%s', using default %d. "
        "Set context_budget in config/models.yaml for better results.",
        model_alias,
        _DEFAULT_BUDGET,
    )
    return _DEFAULT_BUDGET


def history_budget(model: str, *, member_tokens: int) -> int:
    """Tokens a plain chat turn on ``model`` keeps for its history.

    The member's personal-instructions block (``member_tokens``) comes off this share.
    """
    return max(0, int(HISTORY_SHARE_PLAIN * get_budget(model)) - member_tokens)


@dataclass
class ContentBudget:
    """Token budget split into named slots with priorities."""

    slots: dict[str, int] = field(default_factory=dict)
    total: int = 0

    def get(self, name: str) -> int:
        return self.slots.get(name, 0)


def allocate(budget: int, reserves: dict[str, float]) -> ContentBudget:
    """Split total budget into named slots by fractional priority.

    reserves maps slot names to fractions of the budget (should sum to <= 1.0).
    Example: allocate(8000, {"system": 0.1, "context": 0.15, "history": 0.65, "response": 0.1})
    """
    slots = {}
    for name, fraction in reserves.items():
        slots[name] = int(budget * fraction)
    return ContentBudget(slots=slots, total=budget)


def estimate_tokens(text: str) -> int:
    """Fast token approximation without tokenizer dependency.

    English averages ~4 chars/token; CJK averages ~3 chars/token.
    Checks first 200 chars to estimate CJK ratio.
    """
    if not text:
        return 0
    sample = text[:200]
    cjk_count = sum(
        1
        for c in sample
        if "\u4e00" <= c <= "\u9fff" or "\u3040" <= c <= "\u30ff" or "\uac00" <= c <= "\ud7af"
    )
    cjk_ratio = cjk_count / max(len(sample), 1)
    divisor = 3 if cjk_ratio > 0.3 else 4
    return max(1, len(text) // divisor)


def truncate_messages(messages: list[dict], max_tokens: int) -> list[dict]:
    """Trim conversation history from the middle to fit within max_tokens.

    Keeps the first message (system prompt) and last N turns.
    Drops middle turns until the total fits, and never keeps an answer whose question
    was dropped.

    NOTE (LUM-1188): a history the caller already cut (the Web sends at most 200
    messages) may start with an answer; that first message is kept as it is.
    """
    if not messages:
        return messages

    total = sum(estimate_tokens(m.get("content", "")) for m in messages)
    if total <= max_tokens:
        return messages

    result = list(messages)
    first = result[0] if result else None
    if not first:
        return result

    keep_first = result[:1]
    rest = result[1:]

    while (
        rest and sum(estimate_tokens(m.get("content", "")) for m in keep_first + rest) > max_tokens
    ):
        if len(rest) <= 2:
            break
        rest.pop(0)

    # An answer behind a dropped question reads as the answer to the one before it.
    if len(rest) + 1 < len(messages):
        while len(rest) > 1 and rest[0].get("role") == "assistant":
            rest.pop(0)

    truncated = keep_first + rest
    if len(truncated) < len(messages):
        dropped = len(messages) - len(truncated)
        _log.warning("Truncated %d messages from conversation history to fit budget", dropped)
    return truncated


@dataclass(frozen=True)
class HistoryFit:
    """How a chat's history sits against the model's budget (LUM-1013).

    ``dropped``: messages ``truncate_messages`` removed on THIS turn, from this turn's own
    slice (a photo or a scoped document chat has a smaller one).
    ``share``: estimated tokens of the untrimmed history over the plain-turn reference,
    2 dp, 0..10. It describes the chat on this model, so it does not jump between turns.
    """

    dropped: int
    share: float


def measure_history_fit(
    original: list[dict], trimmed: list[dict], reference_tokens: int
) -> HistoryFit:
    """Measure *original* history against *reference_tokens* (pure; no logging).

    # NOTE (LUM-1013): ``dropped`` is a fact about this turn's own slice; it is reported
    # in ``lumogis.context`` but does not by itself raise the long-chat notice. A context
    # inspector (LUM-122/140/352) is its reader.
    """
    total = sum(
        estimate_tokens(c) for c in (m.get("content", "") for m in original) if isinstance(c, str)
    )
    if total == 0:
        share = 0.0
    elif reference_tokens <= 0:
        share = 10.0
    else:
        share = min(10.0, round(total / reference_tokens, 2))
    return HistoryFit(dropped=max(0, len(original) - len(trimmed)), share=share)


def truncate_text(text: str, max_tokens: int) -> str:
    """Hard truncate with sentence-boundary awareness."""
    if not text:
        return text

    tokens_est = estimate_tokens(text)
    if tokens_est <= max_tokens:
        return text

    char_limit = max_tokens * 4
    truncated = text[:char_limit]

    last_period = truncated.rfind(". ")
    last_newline = truncated.rfind("\n")
    boundary = max(last_period, last_newline)

    if boundary > char_limit * 0.5:
        truncated = truncated[: boundary + 1]

    return truncated.rstrip()
