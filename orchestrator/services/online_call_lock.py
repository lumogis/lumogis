# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The lock on every online model call (LUM-1125).

``config.get_llm_provider`` hands out every online model inside an
:class:`OnlineCallLock`. The lock looks at the caller's privacy level **on each
call**, directly before anything is sent, so neither a provider object that
outlived a changed level nor a feature that forgot the rule can send anything:

* without an approval, the level must allow raw questions
  (``OutboundUse.ONLINE_AI``, "Online AI allowed");
* with an approval, the level must allow approved questions
  (``OutboundUse.ONLINE_AI_CLEANED``) and the call must hold exactly the text the
  member approved, for the approved model, and nothing else: no picture, no file,
  no tools, no reply schema.

Anything else raises :class:`OnlineCallNotApproved`. No text is logged or audited.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass

from models.privacy_mode import OutboundUse

from services import privacy_mode

_log = logging.getLogger(__name__)


class OnlineCallNotApproved(privacy_mode.PrivacyModeBlocked):
    """The call does not hold the text its approval was given for."""


@dataclass(frozen=True)
class ApprovedText:
    """What one member approved for one model. Make it with :func:`approve` only.

    It holds a digest, never the text, so it can be logged or kept without leaking.
    """

    user_id: str
    model_name: str
    digest: str


def _digest(messages, system: str | None) -> str:
    """Digest of the whole outgoing text. ``ValueError`` when it is not plain text."""
    if system is not None and not isinstance(system, str):
        raise ValueError("system is not plain text")
    if not isinstance(messages, (list, tuple)) or not messages:
        raise ValueError("no messages")
    pairs = []
    for message in messages:
        # An unknown key (tool calls, provider blocks, images) could carry something the
        # member never saw, so only these two are accepted.
        if not isinstance(message, dict) or set(message) != {"role", "content"}:
            raise ValueError("a message holds more than text")
        role, content = message["role"], message["content"]
        if role not in ("user", "assistant") or not isinstance(content, str):
            raise ValueError("a message holds more than text")
        pairs.append([role, content])
    # ASCII escapes, so any string (a lone surrogate too) has exactly one digest.
    return hashlib.sha256(json.dumps([system, pairs]).encode("ascii")).hexdigest()


def text_digest(messages, system: str | None = None) -> str:
    """The digest a preview carries, so that the member approves exactly this text."""
    return _digest(messages, system)


def approve(*, user_id: str, model_name: str, messages, system: str | None = None) -> ApprovedText:
    """Record that ``user_id`` approved exactly this text for ``model_name``.

    Call it only after the member confirmed the text they were shown.
    ``tests/test_online_call_lock.py`` lists the modules that may.
    """
    if not user_id or not model_name:
        raise ValueError("an approval names a member and a model")
    return ApprovedText(user_id=user_id, model_name=model_name, digest=_digest(messages, system))


class OnlineCallLock:
    """LLMProvider decorator that refuses an online call the privacy level does not allow.

    It is the outermost wrapper: a refusal is not a provider failure, so the circuit
    breaker never sees it. Made per request and never cached, because it holds the
    caller and the approval.
    """

    def __init__(
        self,
        inner,
        *,
        model_name: str,
        user_id: str | None,
        approval: ApprovedText | None = None,
    ) -> None:
        self._inner = inner
        self._model_name = model_name
        self._user_id = user_id
        self._approval = approval

    def _check(self, messages, *, tools, system, response_schema=None) -> None:
        if self._approval is None:
            privacy_mode.assert_use_allowed(
                self._model_name, self._user_id, use=OutboundUse.ONLINE_AI
            )
            return
        privacy_mode.assert_use_allowed(
            self._model_name, self._user_id, use=OutboundUse.ONLINE_AI_CLEANED
        )
        # Checked at "Online AI allowed" too: a call that says "approved" never sends
        # anything else.
        if not self._matches(messages, tools, system, response_schema):
            privacy_mode.record_unapproved_call(
                requested_model=self._model_name, user_id=self._user_id
            )
            raise OnlineCallNotApproved(self._model_name, effective_policy="not_approved")

    def _matches(self, messages, tools, system, response_schema) -> bool:
        approval = self._approval
        if approval is None or tools or response_schema is not None:
            return False
        if approval.user_id != self._user_id or approval.model_name != self._model_name:
            return False
        try:
            return _digest(messages, system) == approval.digest
        except ValueError:
            return False

    def chat(
        self,
        messages,
        tools=None,
        system=None,
        max_tokens=4096,
        temperature=None,
        response_schema=None,
        thinking=None,
    ):
        self._check(messages, tools=tools, system=system, response_schema=response_schema)
        return self._inner.chat(
            messages,
            tools=tools,
            system=system,
            max_tokens=max_tokens,
            # Only when set, so an inner provider without the keyword works.
            **({"temperature": temperature} if temperature is not None else {}),
            **({"response_schema": response_schema} if response_schema is not None else {}),
            **({"thinking": thinking} if thinking is not None else {}),
        )

    def chat_stream(self, messages, tools=None, system=None, max_tokens=4096, thinking=False):
        # A generator: the check runs at the first ``next()``, directly before the inner
        # stream is made, however long the caller held it.
        self._check(messages, tools=tools, system=system)
        yield from self._inner.chat_stream(
            messages,
            tools=tools,
            system=system,
            max_tokens=max_tokens,
            **({"thinking": True} if thinking else {}),
        )
