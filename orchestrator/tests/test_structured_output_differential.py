# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-975 (X1): the new parser accepts at least what today's parsers accepted.

``tests/fixtures/lum975_replies.json`` holds hand-written synthetic replies (fenced, prose
before and after, a trailing note holding JSON, trailing commas, bare arrays, envelope
objects, broken items, wrong types, ``null``s). Each site runs through a **test-only copy of
the parser it used before this change** (the oracle) and through ``parse_structured`` plus the
site's post-processing. Wherever the oracle yields a usable value, the new path yields the same
value. The only allowed differences are the two listed in ``ALLOWED`` (by fixture id).
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import plugins.graph.temporal_pipeline as tp
import pytest
from models.structured_tasks import EntityReply
from models.structured_tasks import FollowUpsReply
from models.structured_tasks import RelationReply
from models.structured_tasks import SessionSummaryReply
from models.structured_tasks import SignalReply
from pydantic import BaseModel
from services.llm_json import parse_json_list
from services.llm_json import salvage_json_array_items
from services.llm_json import strip_code_fence
from services.structured_output import parse_structured

CORPUS = json.loads((Path(__file__).parent / "fixtures" / "lum975_replies.json").read_text())

# fixture id -> why the new path differs from the oracle (the Default-path differences).
ALLOWED: dict[str, str] = {
    # Q5: a JSON-shaped reply with no summary used to be stored as the summary, raw. The
    # call site now stores "" (summary site only; see test_memory.py).
}


def _texts(site: str):
    return [(c["id"], c["text"]) for c in CORPUS if c["site"] == site]


def _new(text: str, schema: type[BaseModel], task: str, salvage=None):
    res = parse_structured(text, schema, task=task, model="m", salvage=salvage, record=False)
    return res.value if res.ok else None


# -- oracles: copies of the parsers each site used before LUM-975 --------------------------------


def _oracle_entities(text: str):
    data = parse_json_list(text)
    if data is None:
        data = salvage_json_array_items(text) or None
    return data


def _oracle_strict_json(text: str):
    try:
        return json.loads(strip_code_fence(text))
    except ValueError:
        return None


def _oracle_first_span(raw: str):
    """A copy of the deleted ``temporal_pipeline._parse_llm_json``."""
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        raise ValueError("no JSON payload in LLM reply")
    obj, _end = json.JSONDecoder().raw_decode(text[start:])
    return obj


def _skip_if_allowed(fixture_id: str):
    if fixture_id in ALLOWED:
        pytest.skip(ALLOWED[fixture_id])


@pytest.mark.parametrize(("fixture_id", "text"), _texts("entity"))
def test_entity_replies_accepted_today_are_accepted_with_the_same_items(fixture_id, text):
    _skip_if_allowed(fixture_id)
    old = _oracle_entities(text)
    new = _new(text, EntityReply, "entity_extraction", salvage_json_array_items)
    if old is None:
        return  # today's code found nothing; the new parser may accept more
    assert new is not None, f"{fixture_id}: today's parser accepted this reply, the new one did not"
    assert new.entities == old


@pytest.mark.parametrize(("fixture_id", "text"), _texts("relation"))
def test_relation_replies_accepted_today_are_accepted_with_the_same_items(fixture_id, text):
    _skip_if_allowed(fixture_id)
    old = _oracle_strict_json(text)
    if not isinstance(old, list):
        return  # today a non-list reply was []
    new = _new(text, RelationReply, "relation_extraction")
    assert new is not None and new.relations == old


@pytest.mark.parametrize(("fixture_id", "text"), _texts("followups"))
def test_follow_up_replies_accepted_today_are_accepted_with_the_same_items(fixture_id, text):
    _skip_if_allowed(fixture_id)
    old = parse_json_list(text)
    if old is None:
        return
    new = _new(text, FollowUpsReply, "chat_followups", parse_json_list)
    assert new is not None and new.questions == old


@pytest.mark.parametrize(("fixture_id", "text"), _texts("signal"))
def test_signal_replies_accepted_today_are_accepted_with_the_same_fields(fixture_id, text):
    _skip_if_allowed(fixture_id)
    old = _oracle_strict_json(text)
    if not isinstance(old, dict):
        return  # a bare list raised in process_signal; the new path gives {} (more lenient)
    new = _new(text, SignalReply, "signal_enrichment")
    assert new is not None, fixture_id
    dumped = new.model_dump(exclude_none=True)
    # Today the keys the model sent were used as sent; compare the well-typed ones.
    if isinstance(old.get("content_summary"), str):
        assert dumped["content_summary"] == old["content_summary"]
    if isinstance(old.get("topics"), list) and all(isinstance(t, str) for t in old["topics"]):
        assert dumped["topics"] == old["topics"]
    if isinstance(old.get("importance_score"), (int, float)):
        assert dumped["importance_score"] == old["importance_score"]
    if old.get("importance_score") is None:
        assert "importance_score" not in dumped  # downstream reads `or 0.0`


@pytest.mark.parametrize(("fixture_id", "text"), _texts("summary"))
def test_summary_replies_accepted_today_are_accepted_with_the_same_fields(fixture_id, text):
    _skip_if_allowed(fixture_id)
    old = _oracle_strict_json(text)
    if not (isinstance(old, dict) and isinstance(old.get("summary"), str)):
        return  # prose, bare lists and summary-less objects: the listed Q5 differences
    new = _new(text, SessionSummaryReply, "session_summary")
    assert new is not None
    assert new.summary == old["summary"]
    assert new.topics == old.get("topics", []) and new.entities == old.get("entities", [])


@pytest.mark.parametrize(("fixture_id", "text"), _texts("valid_at"))
def test_valid_at_replies_accepted_today_are_accepted_with_the_same_date(fixture_id, text):
    _skip_if_allowed(fixture_id)
    try:
        old = tp.ValidAtExtraction.model_validate(_oracle_first_span(text))
    except Exception:
        return
    new = _new(text, tp.ValidAtExtraction, "temporal_extract")
    assert new is not None, f"{fixture_id}: today's parser accepted this reply, the new one did not"
    assert new.valid_at == old.valid_at
    assert isinstance(new.valid_at, (datetime, type(None)))


@pytest.mark.parametrize(("fixture_id", "text"), _texts("judge"))
def test_judge_replies_accepted_today_are_accepted_with_the_same_verdicts(fixture_id, text):
    _skip_if_allowed(fixture_id)
    try:
        payload = _oracle_first_span(text)
        assert isinstance(payload, list)
        old = [tp.ContradictionVerdict.model_validate(item) for item in payload]
    except Exception:
        return
    new = _new(text, tp.JudgeReply, "temporal_judge")
    assert new is not None, f"{fixture_id}: today's parser accepted this reply, the new one did not"
    assert new.verdicts == old


def test_the_corpus_is_large_and_covers_every_site():
    assert len(CORPUS) >= 40
    assert {c["site"] for c in CORPUS} == {
        "entity",
        "relation",
        "signal",
        "summary",
        "valid_at",
        "judge",
        "followups",
    }
    assert len({c["id"] for c in CORPUS}) == len(CORPUS)


def _accepts(oracle, text) -> bool:
    try:
        return oracle(text) is not None
    except Exception:
        return False


def test_the_oracle_is_not_vacuous_it_accepts_many_replies_per_site():
    assert sum(_accepts(_oracle_entities, t) for _i, t in _texts("entity")) >= 8
    assert sum(_accepts(_oracle_first_span, t) for _i, t in _texts("judge")) >= 4
    assert sum(_accepts(_oracle_first_span, t) for _i, t in _texts("valid_at")) >= 4
    assert sum(_accepts(_oracle_strict_json, t) for _i, t in _texts("relation")) >= 3
