# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""One typed question to the model at home (LUM-1210, LUM-1212).

The model has no tools and its reply is typed. Nothing that is asked or answered is logged.
"""

from __future__ import annotations

from typing import Literal

from models.agent import RunError
from pydantic import BaseModel
from services.agent_run import agent_tokens
from services.agent_run import cut
from services.agent_run import refusal
from services.agent_run import wrap
from services.privacy_mode import PrivacyModeBlocked
from services.structured_output import REASK_RESERVE_TOKENS
from services.structured_output import structured_call
from services.task_models import resolve_task_model

import config

Code = Literal["no_home_model", "model_unavailable", "model_error"]


class HomeReadError(Exception):
    """``model`` is set when a model was asked, and ``None`` when none may be asked."""

    def __init__(self, code: Code, model: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.model = model


def read(
    task: str,
    schema: type[BaseModel],
    *,
    user_id: str,
    system: str,
    content: str,
    max_tokens: int,
    breaker_scope: str,
    schema_name: str | None = None,
) -> tuple[BaseModel, str]:
    """``(reply, model)``: ``task`` picks the model, ``schema_name`` (else ``task``) the reply's
    registered schema. Raises :class:`HomeReadError`."""
    model = resolve_task_model(task, user_id=user_id)
    if model is None:
        raise HomeReadError("no_home_model")
    refused = refusal(model)
    if refused is not None:
        raise HomeReadError(
            "no_home_model" if refused is RunError.NOT_ON_BOX else "model_unavailable"
        )
    try:
        provider = config.get_llm_provider(
            model, user_id=user_id, breaker_scope=breaker_scope, local_only=True
        )
    except PrivacyModeBlocked:  # the name stands for another model since the check above
        raise HomeReadError("no_home_model") from None
    except config.UnknownModelError:
        raise HomeReadError("model_unavailable") from None
    result = structured_call(
        schema_name or task,
        schema,
        provider=provider,
        model=model,
        messages=[{"role": "user", "content": content}],
        system=system,
        max_tokens=max_tokens,
        temperature=0,
        retry="reask",
        thinking=False,
    )
    if not result.ok:
        gone = result.model_gone or result.reason in ("timeout", "unavailable")
        raise HomeReadError("model_unavailable" if gone else "model_error", model)
    return result.value, model


def fit(
    system: str,
    head: str,
    text: str,
    reply_tokens: int,
    source: str,
    flagged: bool = False,
    *,
    tail: str = "",
    chars: int | None = None,
) -> str:
    """``head``, the outside ``text`` wrapped, then ``tail``: the text is cut until prompt,
    reply and re-ask fit."""
    ceiling = config.get_ollama_planning_ceiling() - REASK_RESERVE_TOKENS
    chars = len(text) if chars is None else chars
    while True:
        content = head + wrap(cut(text, chars), source=source, flagged=flagged) + tail
        over = agent_tokens(system) + agent_tokens(content) + reply_tokens - ceiling
        if over <= 0 or chars == 0:
            return content
        # ``cut`` counts written characters and a token is at least one of them.
        chars = max(0, min(chars, len(text)) - over)
