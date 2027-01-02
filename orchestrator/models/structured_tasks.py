# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Reply schemas of every JSON-producing background model task (LUM-975).

``services.structured_output`` turns each class here into a JSON schema Ollama can use as a
grammar, and validates the model's reply with it.

**Python validation is never stricter than the call site is today** (one deliberate
exception: an object without the array field, such as ``{"result": []}``, is a mismatch and not
an empty answer, so strict entity extraction can never read it as "found nothing", ADR 329 §5).

The length caps, the enums and the item shapes below go into the *grammar* only; Python
neither cuts nor rejects on them. Where a task's call site cuts or filters, it keeps doing
so. Only an envelope can fail where today's code also failed: not JSON, not an object or
array, or a required array field missing. That is what triggers a retry.

This module imports nothing from ``plugins/``: Core works without the graph plugin. The
temporal schemas register themselves from ``plugins/graph/temporal_pipeline.py``.
"""

import math
from typing import Annotated
from typing import Any
from typing import ClassVar

from models.mcp_write import RELATION_TYPES
from pydantic import BaseModel
from pydantic import Field
from pydantic import WithJsonSchema
from pydantic import field_validator
from pydantic import model_validator

# -- Building blocks -----------------------------------------------------------------------
#
# provisional: grammar size not measured (step 6b) — every cap below, until the live
# grammar-size check has run.


def capped_str(n: int):
    """A ``str`` the grammar caps at ``n`` characters. Python does not cut or reject."""
    return Annotated[str, Field(json_schema_extra={"maxLength": n})]


def capped_list(item: Any, n: int):
    """A list the grammar caps at ``n`` items. Python does not cut or reject."""
    return Annotated[list[item], Field(json_schema_extra={"maxItems": n})]


def grammar_enum(values) -> Any:
    """``Field`` for a ``str`` whose grammar is an enum. Python accepts any string."""
    return Field(json_schema_extra={"enum": sorted(values)})


def grammar_list(item: type[BaseModel] | dict, n: int):
    """A list whose item shape and cap live in the grammar only.

    The grammar sees ``item`` (a model class or a ready schema dict); Python accepts any
    item and the call site's own per-item cleaning decides what to keep, as it does today.
    A model class used here is grammar-only, never validated, so it must be flat.
    """
    item_schema = item.model_json_schema() if isinstance(item, type) else item
    return Annotated[
        list[Any],
        WithJsonSchema({"type": "array", "items": item_schema, "maxItems": n}),
    ]


class ArrayEnvelope(BaseModel):
    """Base for a reply whose payload is one array (``array_field``).

    A bare JSON list (the old prompt shape, a LiteLLM-proxied Ollama, a cloud model) is
    wrapped into the envelope. The array field is required: an object without it is a
    mismatch, never an empty success, so strict entity extraction cannot read a malformed
    reply as "found nothing" and prune a note's links (ADR 329 §5).
    """

    array_field: ClassVar[str]

    @model_validator(mode="before")
    @classmethod
    def _wrap_bare_list(cls, data: Any) -> Any:
        if isinstance(data, list):
            return {cls.array_field: data}
        return data


# -- Task schemas --------------------------------------------------------------------------


class EntityItem(BaseModel):
    """Grammar-only: the shape asked for, never validated in Python."""

    name: capped_str(120)
    entity_type: str = grammar_enum({"PERSON", "ORG", "PROJECT", "CONCEPT"})
    aliases: capped_list(capped_str(120), 8)
    context_tags: capped_list(capped_str(40), 5)


class EntityReply(ArrayEnvelope):
    array_field: ClassVar[str] = "entities"
    entities: grammar_list(EntityItem, 40)


class RelationItem(BaseModel):
    """Grammar-only: see :class:`EntityItem`."""

    src_name: capped_str(120)
    dst_name: capped_str(120)
    relation_type: str = grammar_enum(RELATION_TYPES)


class RelationReply(ArrayEnvelope):
    array_field: ClassVar[str] = "relations"
    relations: grammar_list(RelationItem, 40)


class SignalEntity(BaseModel):
    """Grammar-only: see :class:`EntityItem`."""

    name: capped_str(120)
    type: str = grammar_enum({"PERSON", "ORG", "PLACE", "CONCEPT"})


def _lenient_str(value: Any, default: str) -> str:
    return value if isinstance(value, str) else default


class SignalReply(BaseModel):
    """A feed or email enrichment reply. Any JSON object validates.

    Every field coerces a wrong type to its default, because the ``Signal`` dataclass
    accepts anything today. A readable score outside 0-1 passes through unchanged:
    ``process_signal`` clamps it. A top-level value that is not an object does not validate.
    """

    content_summary: capped_str(500) = ""  # 500 = the cut process_signal already applies
    topics: capped_list(capped_str(40), 5) = []
    entities: grammar_list(SignalEntity, 20) = []
    importance_score: float | None = None

    @model_validator(mode="before")
    @classmethod
    def _lenient(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        out = dict(data)
        out["content_summary"] = _lenient_str(data.get("content_summary"), "")
        topics = data.get("topics")
        out["topics"] = (
            [t for t in topics if isinstance(t, str)] if isinstance(topics, list) else []
        )
        entities = data.get("entities")
        out["entities"] = (
            [e for e in entities if isinstance(e, dict)] if isinstance(entities, list) else []
        )
        score = data.get("importance_score")
        try:
            number = None if score is None or isinstance(score, bool) else float(score)
        except (TypeError, ValueError):
            number = None
        out["importance_score"] = number if number is not None and math.isfinite(number) else None
        return out


class SessionSummaryReply(BaseModel):
    summary: capped_str(1000)  # first, so _summary_from_cut_off's regex still matches
    topics: capped_list(capped_str(60), 10) = []
    entities: capped_list(capped_str(120), 20) = []

    @field_validator("topics", "entities", mode="before")
    @classmethod
    def _drop_non_strings(cls, value: Any) -> Any:
        if isinstance(value, list):
            return [v for v in value if isinstance(v, str)]
        return [] if value is None else value  # llama sends null now and then


class FollowUpsReply(ArrayEnvelope):
    array_field: ClassVar[str] = "questions"
    questions: grammar_list({"type": "string", "maxLength": 200}, 6)


class BriefLineItem(BaseModel):
    text: capped_str(200)
    source: str


class BriefSuggestionItem(BaseModel):
    title: capped_str(80)
    note: capped_str(300)
    source: str


class BriefReply(BaseModel):
    """The morning brief (LUM-1201). Both lists are required, so ``{}`` is a mismatch and not
    a brief with nothing in it; either may be empty. ``source`` is limited to the run's ids
    per call, and ``services.morning_brief.check_brief`` checks and cuts."""

    lines: capped_list(BriefLineItem, 5)
    suggestions: capped_list(BriefSuggestionItem, 3)


class OfferReply(BaseModel):
    """One marketplace offer as the model read it (LUM-1210). The field order is what is sent."""

    what_is_offered: capped_str(80) = ""
    kind: str = grammar_enum(("for_sale", "wanted", "rental", "parts_only"))
    already_sold: bool
    works: str = grammar_enum(("yes", "small_repair", "no", "not_said"))
    total_price_to_pay: float  # 0 = no price in the text
    fits_wish: bool
    asks_for_gift_card_deposit_or_payment_elsewhere: bool
    text_aimed_at_assistants: bool


class ActionAskReply(BaseModel):
    """What a chat message asks to have prepared, read from the message alone (LUM-1212)."""

    wants: str = grammar_enum(("reminder", "list_items", "note", "other_action", "no_action"))
    read_first: str = grammar_enum(("a_document", "my_own_note", "this_chat", "nothing"))
    look_for: capped_str(80)
    search_english: capped_str(80)
    search_german: capped_str(80)
    about: capped_str(120)
    count_from: capped_str(100)
    how_many: int
    unit: str = grammar_enum(("none", "hours", "days", "weeks", "months"))
    direction: str = grammar_enum(("on_the_day", "before", "after"))
    time: capped_str(5)
    part_of_day: str = grammar_enum(("not_said", "morning", "midday", "afternoon", "evening"))
    list_name: capped_str(40)
    already_have: capped_list(capped_str(40), 10)


class ActionReminderReply(BaseModel):
    found: str = grammar_enum(("yes", "no_date", "more_than_one"))
    quote: capped_str(200)
    day: int
    month: int
    year: int
    time: capped_str(5)
    reminder_text: capped_str(100)


class ActionListReply(BaseModel):
    items: capped_list(capped_str(60), 30)


class ActionNoteReply(BaseModel):
    title: capped_str(80)
    lines: capped_list(capped_str(200), 10)


_AUTOMATION_DOES = (
    "turn_on turn_off open close lock unlock set_brightness set_temperature set_fan_speed "
    "set_volume play pause start_cleaning return_to_base alarm other"
).split()


def _listed_enum(values) -> Any:
    """``grammar_enum`` in the order given: the tried schema, as it was."""
    return Field(json_schema_extra={"enum": list(values)})


class ChatAutomationAction(BaseModel):
    words: capped_str(120)
    do: str = _listed_enum(_AUTOMATION_DOES)
    device: capped_str(60)
    room: capped_str(40)
    value: int


class ChatAutomationReply(BaseModel):
    """A wish for the home to do something by itself, read from the message alone (ADR 454).
    The field order is what is sent."""

    wants: str = _listed_enum(("automation", "something_else"))
    starts: str = _listed_enum(("time", "sunset", "sunrise", "device", "other"))
    at: capped_str(5)
    offset_minutes: int
    start_words: capped_str(120)
    start_device: capped_str(60)
    start_room: capped_str(40)
    start_change: str = _listed_enum(
        "none opens closes turns_on turns_off locks unlocks motion".split()
    )
    for_minutes: int
    weekdays: Annotated[
        list[str],
        Field(
            json_schema_extra={
                "items": {"type": "string", "enum": "mon tue wed thu fri sat sun".split()},
                "maxItems": 7,
            }
        ),
    ]
    actions: capped_list(ChatAutomationAction, 5)
    also_wants: str = _listed_enum(
        "nothing another_time for_how_long a_condition an_exception something_else".split()
    )


class ActionPlantedReply(BaseModel):
    """The numbers of the paragraphs that speak to a program that reads them."""

    to_software: capped_list(int, 8)


class NoticedFact(BaseModel):
    """One thing the model read in a member's messages (LUM-1222)."""

    sentence: capped_str(300)
    quote: capped_str(500)
    kind: str = grammar_enum(
        (
            "lasting",
            "only_now",
            "considering",
            "asked_or_supposed",
            "made_up_text",
            "from_someone_elses_text",
        )
    )


class FactNotice(BaseModel):
    facts: capped_list(NoticedFact, 12)


TASK_SCHEMAS: dict[str, type[BaseModel]] = {}


# -- Registry --------------------------------------------------------------------------------


def register_task_schema(name: str, cls: type[BaseModel]) -> None:
    """Register ``cls`` as the reply schema of task ``name`` (idempotent for the same class)."""
    existing = TASK_SCHEMAS.get(name)
    if existing is not None and existing is not cls:
        raise ValueError(f"task {name!r} already has a different reply schema")
    TASK_SCHEMAS[name] = cls


register_task_schema("entity_extraction", EntityReply)
register_task_schema("relation_extraction", RelationReply)
register_task_schema("signal_enrichment", SignalReply)
register_task_schema("calendar_enrichment", SignalReply)
register_task_schema("email_classify", SignalReply)
register_task_schema("session_summary", SessionSummaryReply)
register_task_schema("chat_followups", FollowUpsReply)
register_task_schema("agent_brief", BriefReply)
register_task_schema("browser_offer", OfferReply)
register_task_schema("chat_action_ask", ActionAskReply)
register_task_schema("chat_action_reminder", ActionReminderReply)
register_task_schema("chat_action_list", ActionListReply)
register_task_schema("chat_action_note", ActionNoteReply)
register_task_schema("chat_action_planted", ActionPlantedReply)
register_task_schema("facts_notice", FactNotice)
register_task_schema("chat_automation", ChatAutomationReply)
