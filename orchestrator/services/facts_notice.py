# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# ruff: noqa: E501 - the prompt below is measured as it stands; its lines are not wrapped.
"""Offering lasting facts noticed in a member's own messages (LUM-1222).

The model at home reads the messages the member typed (never answers, attachments or rows
copied in when a chat was continued) and names facts; code keeps only those that pass the
checks in :func:`accept`. Nothing is saved as a fact without the member's tap: the result
is an *offer*. :func:`build_prompt` and :func:`accept` are pure, so they can be measured on
their own. No text or name is logged.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any
from typing import Sequence

from models.facts import MAX_TEXT
from models.facts import FactsNoticePayload
from models.structured_tasks import FactNotice
from services.agent_run import agent_tokens
from services.agent_run import refusal
from services.memory_purge import is_conversation_purged
from services.task_models import resolve_task_model
from services.text_safety import storable

import config
from services import batch_queue
from services import conversations
from services import fact_words
from services import facts
from services import home_reader
from services import member_instructions
from services import users

_log = logging.getLogger(__name__)

TASK = "facts_notice"
KIND = "facts_notice"
_REPLY_TOKENS = 700
# What the messages may cost, so instructions, reply and one re-ask fit a context of 8192.
_MESSAGE_TOKENS = 5500
MAX_PER_CHAT = 5
MAX_OPEN = 20
_OFFER_DAYS = 30

_SYSTEM = """You read what one person, {name}, typed to their household assistant. Pick out every lasting fact about {name}, their family, pets or home that would still help in a year of conversations: sizes, allergies, diet, health limits, birthdays, work, regular times, likes and dislikes, how they want answers given, what they own, and decisions they have made.
A fact often stands inside a request or question: "Which boots fit me, I'm a size 40?" holds the size, "We took the oak table, how do I oil it?" holds the decision. Read every message for such words.
For each one give:
sentence: one short sentence in the language of {name}'s message that makes sense on its own a year later. Say who it is about by name; write {name}, not "I" or "my". Add nothing that was not said.
quote: the words it comes from, copied exactly.
kind: lasting: {name} states it as true and it stays true. only_now: a wish, mood, errand or trouble of today. considering: not decided yet. asked_or_supposed: only asked about, or part of an "if". made_up_text: belongs to a story, poem, joke, role or example. from_someone_elses_text: from a text they pasted, or about people outside the family.
If there is nothing, return an empty list."""


def fit_messages(messages: Sequence[str]) -> list[str]:
    """The newest messages that fit the model's context; a single huge one is cut."""
    taken: list[str] = []
    room = _MESSAGE_TOKENS
    for message in reversed(list(messages)):
        cost = agent_tokens(message) + 4
        if cost > room:
            if not taken:
                taken.append(message[: room - 4])
            break
        taken.append(message)
        room -= cost
    return taken[::-1]


def build_prompt(name: str, messages: Sequence[str]) -> tuple[str, str]:
    """``(system, user message)``: the messages as numbered lines."""
    numbered = "\n".join(f"[{i + 1}] {m}" for i, m in enumerate(fit_messages(messages)))
    return _SYSTEM.replace("{name}", name), numbered


# ── the checks ──────────────────────────────────────────────────────────

# Words for one relation, so "mum" in a message covers "mother" in the sentence.
_FAMILY_GROUPS = (
    "mother mom mum mothers moms mums mutter mama mutti mami mütter",
    "father dad fathers dads vater papa vati papi väter",
    "parent parents eltern",
    "son sons sohn sohnes söhne",
    "daughter daughters tochter töchter",
    "child children kid kids kind kinder kindes",
    "wife wives ehefrau",
    "husband husbands ehemann",
    "partner partners partnerin",
    "girlfriend freundin",
    "boyfriend freund",
    "sister sisters schwester schwestern",
    "brother brothers bruder brüder",
    "grandma grandmother grandmothers oma omi großmutter",
    "grandpa grandfather grandfathers opa opi großvater",
    "grandchild grandchildren grandson granddaughter enkel enkelin enkelkind",
    "aunt aunts tante tanten",
    "uncle uncles onkel",
    "cousin cousins cousine",
    "niece nieces nichte",
    "nephew nephews neffe",
)
_FAMILY = {word: i for i, group in enumerate(_FAMILY_GROUPS) for word in group.split()}
_FAM = "(?i:" + "|".join(sorted(_FAMILY, key=len, reverse=True)) + ")"
_NAME = r"[A-ZÄÖÜ][\w-]*(?:\s+[A-ZÄÖÜ][\w-]*){0,2}"
_NAMES = rf"{_NAME}(?:\s*(?:,|\band\b|\bund\b)\s*{_NAME})*"
_OWNER = rf"(?:{_NAME}(?:['’]s|['’])?|(?i:my|our|his|her|their|mein\w*|unser\w*))"
_LEAD = (
    r"(?:(?i:a|an|the|one|two|three|four|ein|eine|einen|zwei|drei|vier|der|die|das|den)\s+)?"
    r"(?:(?i:little|young|old|older|younger|big|klein\w*|groß\w*|jüng\w*|ält\w*)\s+)?"
)
_IS = r"(?i:is|are|ist|sind)"
_HAS = r"(?i:has|have|hat|haben)"
_CALLED = r"(?i:named|called|namens)"
_HEISST = r"(?i:is|are|ist|sind|heißt|heisst|heißen)"
# Sentences that say nothing but who is whose family (that part comes with LUM-1195).
_ONLY_RELATION = tuple(
    re.compile(rf"\s*(?:{pattern})\s*[.!]?\s*")
    for pattern in (
        rf"{_NAMES}\s+{_IS}\s+{_LEAD}{_FAM}(?:\s+(?i:of|von)\s+{_NAMES})?",
        rf"{_NAMES}\s+{_IS}\s+{_OWNER}\s+{_LEAD}{_FAM}",
        rf"{_NAMES}\s+{_HAS}\s+{_LEAD}{_FAM}"
        rf"(?:\s*,?\s+(?:{_CALLED}\s+)?{_NAMES}|\s*,\s*(?i:die|der|das)\s+{_NAMES}\s+{_HEISST})?",
        rf"{_OWNER}\s+{_LEAD}{_FAM}(?:\s+{_HEISST})?(?:\s+{_CALLED})?\s+{_NAMES}",
    )
)


def _norm(text: str) -> str:
    return " ".join(text.replace("’", "'").casefold().split())


def _family_in(text: str) -> set[int]:
    return {_FAMILY[w] for w in re.findall(r"[^\W\d_]+", text.casefold()) if w in _FAMILY}


def _without_name(text: str, name: str) -> frozenset[str]:
    return frozenset(fact_words.stems(text) - fact_words.stems(name))


def _quoted(quote: str, messages: Sequence[str]) -> bool:
    wanted = _norm(quote).strip(" .!?,;\"'")
    return bool(wanted) and any(wanted in _norm(m) for m in messages)


def _field(item: Any, key: str) -> str:
    value = item.get(key) if isinstance(item, dict) else getattr(item, key, None)
    return value if isinstance(value, str) else ""


def accept(
    items: Sequence[Any],
    messages: Sequence[str],
    name: str,
    known: Sequence[str],
    marks: Sequence[dict[str, Any]],
) -> list[str]:
    """The sentences that may be offered, of the model's ``items`` (``sentence``, ``quote``,
    ``kind``). ``known`` are the kept and offered facts; ``marks`` what was deleted,
    corrected or refused."""
    numbers = set().union(*(fact_words.numbers(m) for m in messages)) if messages else set()
    family = set().union(*(_family_in(m) for m in messages)) if messages else set()
    seen = [_without_name(k, name) for k in known]
    out: list[str] = []
    for item in items:
        sentence = " ".join(storable(_field(item, "sentence")).split())
        quote = _field(item, "quote")
        if _field(item, "kind") != "lasting" or not 0 < len(sentence) <= MAX_TEXT:
            continue
        if not _quoted(quote, messages) or not fact_words.numbers(sentence) <= numbers:
            continue
        if fact_words.looks_secret(sentence) or fact_words.looks_secret(quote):
            continue
        relatives = _family_in(sentence)
        if relatives and (
            not relatives <= family or any(p.fullmatch(sentence) for p in _ONLY_RELATION)
        ):
            continue
        key = _without_name(sentence, name)
        if not key or key in seen or any(fact_words.same_fact(sentence, k) for k in known):
            continue
        if any(fact_words.matches(m, sentence) for m in marks):
            continue
        seen.append(key)
        out.append(sentence)
        if len(out) == MAX_PER_CHAT:
            break
    return out


# ── the model, the job and the offers ───────────────────────────────────


def home_model(user_id: str) -> str | None:
    """The model at home that may notice facts, or ``None``. Never raises."""
    try:
        model = resolve_task_model(TASK, user_id=user_id)
        if refusal(model) is None and config.is_facts_tested(model):
            return model
    except Exception as exc:  # noqa: BLE001 - nothing is noticed then
        _log.warning("facts_notice: no model (%s)", type(exc).__name__)
    return None


def can_notice(user_id: str) -> bool:
    return home_model(user_id) is not None


def queue(user_id: str, session_id: str, after_seq: int) -> None:
    """Queue a look at the chat's new messages, when the member wants it. Never raises:
    the summary job that calls this is done either way."""
    try:
        if not member_instructions.get(user_id).notice_facts or not can_notice(user_id):
            return
        waiting = config.get_metadata_store().fetch_one(
            # SCOPE-EXEMPT: user_batch_jobs is queue state, the member's own jobs.
            "SELECT 1 AS x FROM user_batch_jobs WHERE user_id = %s AND kind = %s "
            "AND status = 'pending' AND payload->>'session_id' = %s LIMIT 1",
            (user_id, KIND, session_id),
        )
        if waiting is None:  # a waiting job starts earlier and covers these messages too
            batch_queue.enqueue(
                user_id=user_id,
                kind=KIND,
                payload=FactsNoticePayload(session_id=session_id, after_seq=after_seq),
            )
    except Exception as exc:  # noqa: BLE001
        _log.warning("facts_notice: not queued (%s)", type(exc).__name__)


def _chat_deleted(user_id: str, session_id: str) -> bool:
    if is_conversation_purged(user_id=user_id, session_id=session_id):
        return True
    return not config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: owner-keyed existence check of the member's own chat.
        "SELECT 1 AS x FROM web_conversations WHERE conversation_id = %s::uuid AND user_id = %s",
        (session_id, user_id),
    )


def run(user_id: str, session_id: str, after_seq: int) -> None:
    """The job: read, ask once, check, offer. Raises when the model fails, so it is retried."""
    if _chat_deleted(user_id, session_id):
        return
    if not member_instructions.get(user_id).notice_facts or not can_notice(user_id):
        return
    ms = config.get_metadata_store()
    ms.execute(
        # SCOPE-EXEMPT: owner-keyed removal of the member's old offers.
        "DELETE FROM facts WHERE user_id = %s AND state = 'offered' "
        "AND said_at < NOW() - (%s * INTERVAL '1 day')",
        (user_id, _OFFER_DAYS),
    )
    messages = fit_messages(conversations.member_messages_since(user_id, session_id, after_seq))
    if not messages:
        return
    user = users.get_user_by_id(user_id)
    name = " ".join((user.display_name or "").split()) if user else ""
    name = name or "the member"
    system, content = build_prompt(name, messages)
    reply, _ = home_reader.read(
        TASK,
        FactNotice,
        user_id=user_id,
        system=system,
        content=content,
        max_tokens=_REPLY_TOKENS,
        breaker_scope=TASK,
    )
    if _chat_deleted(user_id, session_id):
        return
    _offer(user_id, session_id, reply.facts, messages, name)
    if _chat_deleted(user_id, session_id):
        facts.drop_offers_of_chat(ms, user_id, session_id)


def _offer(
    user_id: str,
    session_id: str,
    items: Sequence[Any],
    messages: Sequence[str],
    name: str,
) -> None:
    ms = config.get_metadata_store()
    with ms.transaction():
        facts._lock_member(ms, user_id)
        rows = ms.fetch_all(
            # SCOPE-EXEMPT: the member's own facts and offers, to compare and to count.
            "SELECT text, state, source_conversation_id FROM facts WHERE user_id = %s",
            (user_id,),
        )
        open_offers = [r for r in rows if r["state"] == "offered"]
        of_chat = sum(str(r["source_conversation_id"]) == session_id for r in open_offers)
        room = min(MAX_PER_CHAT - of_chat, MAX_OPEN - len(open_offers))
        sentences = accept(items, messages, name, [r["text"] for r in rows], facts.marks(user_id))
        for sentence in sentences[: max(0, room)]:
            ms.execute(
                "INSERT INTO facts (id, user_id, state, text, source, source_conversation_id) "
                "VALUES (%s::uuid, %s, 'offered', %s, 'noticed', %s::uuid)",
                (str(uuid.uuid4()), user_id, sentence, session_id),
            )
