# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-975: every registered reply schema is one Ollama can use as a grammar."""

from __future__ import annotations

import copy
import json

import models.research  # noqa: F401  (registers the research schemas)
import plugins.graph.temporal_pipeline as tp  # noqa: F401  (registers the temporal schemas)
import pytest
from models.structured_tasks import TASK_SCHEMAS
from models.structured_tasks import RelationReply
from models.structured_tasks import SessionSummaryReply
from models.structured_tasks import capped_str
from pydantic import BaseModel
from pydantic import ValidationError
from services.structured_output import assert_grammar_safe
from services.structured_output import enum_or_none
from services.structured_output import restrict_string
from services.structured_output import schema_for

from services import structured_output as so

SENTINEL = "ZQX-SENTINEL-7781"


def test_the_registry_holds_every_json_task():
    assert set(TASK_SCHEMAS) == {
        "entity_extraction",
        "relation_extraction",
        "signal_enrichment",
        "calendar_enrichment",
        "email_classify",
        "session_summary",
        "chat_followups",
        "temporal_extract",
        "temporal_judge",
        "agent_brief",
        "browser_offer",
        "chat_action_ask",
        "chat_automation",
        "chat_action_reminder",
        "chat_action_list",
        "chat_action_note",
        "chat_action_planted",
        "facts_notice",
        "research_plan",
        "research_pick",
        "research_read",
        "research_gap",
        "research_write",
    }


@pytest.mark.parametrize("task", sorted(TASK_SCHEMAS))
def test_every_registered_schema_is_grammar_safe(task):
    schema = schema_for(TASK_SCHEMAS[task])
    assert_grammar_safe(schema)
    # Required lists every property, in order, on every object (the grammar emits them all).
    assert schema["required"] == list(schema["properties"])


class _Pick(BaseModel):
    """A reply with one short string, for the per-call enum patches."""

    category: capped_str(40) = "other"


# -- L2: the lint rejects each forbidden shape ---------------------------------------------------

_OK = {"type": "object", "properties": {"a": {"type": "string", "maxLength": 5}}}


def _with(prop: dict) -> dict:
    return {"type": "object", "properties": {"a": prop}}


@pytest.mark.parametrize(
    "schema",
    [
        _with({"$ref": "#/$defs/X"}),
        _with({"type": "string", "maxLength": 5, "format": "date-time"}),
        _with({"type": "array", "items": {"type": "string", "maxLength": 5}}),
        _with({"type": "string"}),
        _with({"type": "number", "minimum": 0}),
        {"type": "object", "properties": {}, "anyOf": [{"type": "null"}]},
        _with({"type": "string", "maxLength": 5, "pattern": "abc"}),
        {"type": "array", "items": {}},
    ],
    ids=[
        "ref",
        "format",
        "uncapped-array",
        "uncapped-string",
        "number-bound",
        "props+anyOf",
        "unanchored-pattern",
        "not-an-object",
    ],
)
def test_the_lint_rejects_forbidden_shapes(schema):
    with pytest.raises(ValueError):
        assert_grammar_safe(schema)


def test_the_lint_accepts_a_small_safe_schema():
    assert_grammar_safe(_OK)


# -- L3, L6, L7: per-call patches ----------------------------------------------------------------


def test_a_string_enum_patch_stays_grammar_safe_and_never_empties_the_enum():
    def patch(s):
        restrict_string(s["properties"]["category"], {"school", "bills"} | {"other"})

    schema = schema_for(_Pick, patch=patch)
    assert_grammar_safe(schema)
    assert schema["properties"]["category"]["enum"] == ["bills", "other", "school"]
    only_other = schema_for(
        _Pick, patch=lambda s: restrict_string(s["properties"]["category"], {"other"})
    )
    assert only_other["properties"]["category"]["enum"] == ["other"]


def test_the_relation_names_patch_drops_max_length_so_a_long_name_stays_emittable():
    long_name = "N" * 150

    def patch(s):
        for key in ("src_name", "dst_name"):
            restrict_string(
                s["properties"]["relations"]["items"]["properties"][key],
                [long_name, "Ada"],
                fallback_max_length=150,
            )

    schema = schema_for(RelationReply, patch=patch)
    assert_grammar_safe(schema)
    item = schema["properties"]["relations"]["items"]["properties"]["src_name"]
    assert item["enum"] == sorted([long_name, "Ada"]) and "maxLength" not in item


def test_the_judge_patch_sets_the_uid_enum_and_the_item_cap():
    def patch(s):
        v = s["properties"]["verdicts"]
        v["maxItems"] = 2
        restrict_string(v["items"]["properties"]["edge_uid"], {"u1", "u2"})

    schema = schema_for(tp.JudgeReply, patch=patch)
    assert_grammar_safe(schema)
    assert schema["properties"]["verdicts"]["maxItems"] == 2
    assert schema["properties"]["verdicts"]["items"]["properties"]["edge_uid"]["enum"] == [
        "u1",
        "u2",
    ]


def test_a_per_call_enum_over_the_limits_is_not_sent_and_the_field_stays_capped():
    many = [f"v{i}" for i in range(so.MAX_ENUM_VALUES + 1)]
    assert enum_or_none(many) is None
    assert enum_or_none(["x" * (so.MAX_ENUM_VALUE_CHARS + 1)]) is None
    assert enum_or_none([]) is None
    schema = schema_for(_Pick, patch=lambda s: restrict_string(s["properties"]["category"], many))
    cat = schema["properties"]["category"]
    assert "enum" not in cat and cat["maxLength"] == 40
    assert_grammar_safe(schema)


def test_enum_values_survive_json_and_never_reach_the_schema_name():
    from adapters.openai_llm import _schema_name

    nasty = ['quo"te', "back\\slash", "new\nline"]
    schema = schema_for(_Pick, patch=lambda s: restrict_string(s["properties"]["category"], nasty))
    assert json.loads(json.dumps(schema))["properties"]["category"]["enum"] == sorted(nasty)
    assert all(v not in _schema_name(schema) for v in nasty)


# -- L4: field order ----------------------------------------------------------------------------


def test_evidence_comes_before_verdict_in_the_judge_and_the_summary_comes_first():
    item = schema_for(tp.JudgeReply)["properties"]["verdicts"]["items"]
    assert list(item["properties"]) == ["edge_uid", "reason", "verdict", "confidence"]
    assert list(schema_for(SessionSummaryReply)["properties"])[0] == "summary"


# -- L8: validator messages never carry input values ----------------------------------------------


@pytest.mark.parametrize("task", sorted(TASK_SCHEMAS))
def test_validation_errors_never_quote_the_input(task):
    cls = TASK_SCHEMAS[task]
    bad = {name: SENTINEL for name in cls.model_fields}
    bad["verdicts"] = [{"edge_uid": SENTINEL, "verdict": SENTINEL, "confidence": SENTINEL}]
    for candidate in (bad, SENTINEL, {name: {SENTINEL: SENTINEL} for name in cls.model_fields}):
        try:
            cls.model_validate(candidate)
        except ValidationError as exc:
            for err in exc.errors(include_input=False, include_url=False):
                assert SENTINEL not in err["msg"]
                assert SENTINEL not in json.dumps(err.get("ctx", {}), default=str)


def test_the_cached_schema_is_never_handed_out():
    a = schema_for(tp.JudgeReply)
    snapshot = copy.deepcopy(a)
    a["properties"]["verdicts"]["items"]["properties"].clear()
    assert schema_for(tp.JudgeReply) == snapshot
