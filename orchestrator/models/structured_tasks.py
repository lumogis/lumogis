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


# -- Registry --------------------------------------------------------------------------------

TASK_SCHEMAS: dict[str, type[BaseModel]] = {}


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
