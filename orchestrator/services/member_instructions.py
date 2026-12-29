# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A member's personal instructions and the system-text block built from them (LUM-1018).

One row per member in ``member_instructions``: "About you" and "How Lumogis should
answer", and the switches: "About you" shares one with the facts (``use_facts``, see
``services.facts``, LUM-1222), the style has its own, and ``notice_facts`` is for noticing.
Only the member reads or writes the row (no admin variant). While a text is on and not
empty, a Lumogis Web chat turn adds the block built here to the one per-request system
string, between the base prompt and the ADR 282 looked-up note. The text is never logged.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from models.member_instructions import MAX_CHARS  # noqa: F401  (the one Python copy)
from services.context_budget import estimate_tokens
from services.injection_sanitiser import neutralize_wrapper_breakout_literals

import config

_log = logging.getLogger(__name__)

_WRAPPER_TAGS = ("member_preferences", "lumogis_injected_context", "retrieved_chunk")

_FRAMING = (
    "The person you are talking to has told Lumogis about themselves and how they like "
    "answers. Take this into account in every reply, unless it conflicts with the rules "
    "above or they ask for something different in this chat. Do not mention these "
    "preferences unless they ask about them."
)
_ABOUT_LABEL = "About them:"
_STYLE_LABEL = "How they like answers:"


@dataclass(frozen=True)
class MemberInstructions:
    about_you: str
    answer_style: str
    enabled: bool
    updated_at: datetime | None
    #: LUM-1222: About you (and the facts) has its own switch; ``enabled`` is the style's.
    use_facts: bool = True
    notice_facts: bool = True


@dataclass(frozen=True)
class MemberBlock:
    text: str
    tokens: int


_EMPTY = MemberInstructions("", "", True, None)


def _row_to_instructions(row) -> MemberInstructions:
    return MemberInstructions(
        about_you=row.get("about_you") or "",
        answer_style=row.get("answer_style") or "",
        enabled=bool(row.get("enabled", True)),
        updated_at=row.get("updated_at"),
        use_facts=bool(row.get("use_facts", True)),
        notice_facts=bool(row.get("notice_facts", True)),
    )


def get(user_id: str) -> MemberInstructions:
    """The member's row; no row reads as empty, on, never saved."""
    ms = config.get_metadata_store()
    # SCOPE-EXEMPT: the member's own instructions row (no scope column).
    row = ms.fetch_one(
        "SELECT about_you, answer_style, enabled, updated_at, use_facts, notice_facts "
        "FROM member_instructions WHERE user_id = %s",
        (user_id,),
    )
    if not row:
        return _EMPTY
    return _row_to_instructions(row)


def put(
    user_id: str,
    *,
    about_you: str | None = None,
    answer_style: str | None = None,
    enabled: bool | None = None,
    use_facts: bool | None = None,
    notice_facts: bool | None = None,
) -> MemberInstructions:
    """Upsert the member's row and return what is stored (re-read). ``None`` keeps a field."""
    ms = config.get_metadata_store()
    given = (about_you, answer_style, enabled, use_facts, notice_facts)
    # SCOPE-EXEMPT: the member's own instructions row (no scope column).
    ms.execute(
        "INSERT INTO member_instructions "
        "(user_id, about_you, answer_style, enabled, use_facts, notice_facts, updated_at) "
        "VALUES (%s, COALESCE(%s, ''), COALESCE(%s, ''), COALESCE(%s, TRUE), "
        "COALESCE(%s, TRUE), COALESCE(%s, TRUE), NOW()) "
        "ON CONFLICT (user_id) DO UPDATE SET "
        "about_you = COALESCE(%s, member_instructions.about_you), "
        "answer_style = COALESCE(%s, member_instructions.answer_style), "
        "enabled = COALESCE(%s, member_instructions.enabled), "
        "use_facts = COALESCE(%s, member_instructions.use_facts), "
        "notice_facts = COALESCE(%s, member_instructions.notice_facts), "
        "updated_at = NOW()",
        (user_id, *given, *given),
    )
    return get(user_id)


def _sends_about(mi: MemberInstructions) -> bool:
    return bool(mi.use_facts and mi.about_you.strip())


def _sends_style(mi: MemberInstructions) -> bool:
    return bool(mi.enabled and mi.answer_style.strip())


def is_active(mi: MemberInstructions) -> bool:
    """Something of the two boxes is sent: About you under its switch, the style under its."""
    return _sends_about(mi) or _sends_style(mi)


def _neutralise(text: str) -> str:
    # NOTE: the shared helper is case-sensitive, as for every caller since LUM-704, so
    # "</MEMBER_PREFERENCES>" is not defused. Accepted (the author is the member and the
    # effect is their own chat); pinned by test_uppercase_tag_documented_as_not_neutralised.
    return neutralize_wrapper_breakout_literals(text.strip(), _WRAPPER_TAGS)


def _compose(about: str | None, style: str | None) -> str:
    parts: list[str] = []
    if about is not None:
        parts.append(f"{_ABOUT_LABEL}\n{about}")
    if style is not None:
        parts.append(f"{_STYLE_LABEL}\n{style}")
    body = "\n\n".join(parts)
    return f"{_FRAMING}\n\n<member_preferences>\n{body}\n</member_preferences>"


def build_block(mi: MemberInstructions) -> MemberBlock | None:
    """The system-text block for these instructions; ``None`` when not active."""
    if not is_active(mi):
        return None
    about = _neutralise(mi.about_you) if _sends_about(mi) else None
    style = _neutralise(mi.answer_style) if _sends_style(mi) else None
    text = _compose(about, style)
    # estimate_tokens samples text[:200] to choose its divisor; on the joined block that
    # is always the English framing, so each part is estimated on its own.
    skeleton = _compose("" if about is not None else None, "" if style is not None else None)
    tokens = estimate_tokens(skeleton)
    for field in (about, style):
        if field is not None:
            tokens += estimate_tokens(field)
    return MemberBlock(text=text, tokens=tokens)


def system_block(user_id: str) -> MemberBlock | None:
    """``get`` + ``build_block``; fail-soft. Never logs the text."""
    try:
        block = build_block(get(user_id))
    except Exception as exc:
        _log.warning("member_instructions read failed user=%s exc=%s", user_id, type(exc).__name__)
        return None
    _log.debug(
        "member_instructions active=%s tokens=%d", block is not None, block.tokens if block else 0
    )
    return block


def join_system_text(*parts: str | None) -> str | None:
    """Join the non-empty system-text layers with a blank line.

    Order is the call order; the ADR 282 looked-up note must be the last argument.
    """
    return "\n\n".join(p for p in parts if p) or None
