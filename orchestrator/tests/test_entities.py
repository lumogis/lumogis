# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Tests for services/entities.py and POST /entities/extract."""

import inspect
import json
import re
import uuid
from unittest.mock import patch

import pytest
from models.entities import ExtractedEntity
from models.llm import LLMResponse
from services.entities import extract_entities
from services.entities import personal_entity_point
from services.entities import resolve_entity
from services.entities import store_entities
from tests.conftest import MockEmbedder
from tests.conftest import MockMetadataStore
from tests.conftest import MockVectorStore

import config as _config

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _llm_response(text: str) -> LLMResponse:
    return LLMResponse(text=text, tool_calls=[], stop_reason="stop")


def _entity_json(
    name="Alice",
    entity_type="PERSON",
    aliases=None,
    context_tags=None,
):
    return {
        "name": name,
        "entity_type": entity_type,
        "aliases": aliases or [],
        "context_tags": context_tags or ["engineering"],
    }


class TrackingMetadataStore(MockMetadataStore):
    """MockMetadataStore that records calls and simulates entity lookups."""

    def __init__(self, existing_entity=None, already_recorded=None):
        super().__init__()
        self.executed: list[tuple] = []
        self._existing = existing_entity  # returned by the name/alias lookup
        # LUM-994: the entity already counted for this evidence, if any.
        self._already = already_recorded
        self.relation_inserted = True  # what ``INSERT … RETURNING`` answers

    def execute(self, query: str, params: tuple | None = None) -> None:
        self.executed.append((query, params))

    def fetch_one(self, query: str, params: tuple | None = None) -> dict | None:
        if query.lstrip().startswith("INSERT INTO entity_relations"):
            self.executed.append((query, params))
            return {"source_id": params[0]} if self.relation_inserted else None
        if "FROM entity_relations" in query:  # the once-per-evidence lookup
            return self._already
        return self._existing


# ---------------------------------------------------------------------------
# extract_entities — unit tests (LLM mocked)
# ---------------------------------------------------------------------------


class TestExtractEntities:
    def test_empty_input_returns_empty_list(self):
        assert extract_entities("") == []
        assert extract_entities("   ") == []
        assert extract_entities(None) == []  # type: ignore[arg-type]

    @patch("services.entities.config.get_llm_provider")
    def test_valid_json_parsed_correctly(self, mock_get_llm):
        payload = [_entity_json("Bob", "PERSON", ["Bobby"], ["leadership"])]
        mock_get_llm.return_value.chat.return_value = _llm_response(json.dumps(payload))

        result = extract_entities("Bob led the team.")

        assert len(result) == 1
        assert result[0].name == "Bob"
        assert result[0].entity_type == "PERSON"
        assert result[0].aliases == ["Bobby"]
        assert "leadership" in result[0].context_tags

    @patch("services.entities.config.get_llm_provider")
    def test_entity_extraction_length_no_retry(self, mock_get_llm):
        # LUM-974: a cut-off answer is not retried (the same max_tokens would cut it again).
        mock_get_llm.return_value.chat.return_value = LLMResponse(
            text='[{"name": "Bo', stop_reason="length"
        )
        assert extract_entities("Bob led the team.") == []
        assert mock_get_llm.return_value.chat.call_count == 1

    @patch("services.entities.config.get_llm_provider")
    def test_entity_extraction_malformed_complete_reply_retried(self, mock_get_llm):
        good = json.dumps([_entity_json("Bob", "PERSON")])
        mock_get_llm.return_value.chat.side_effect = [
            LLMResponse(text="not json", stop_reason="stop"),
            _llm_response(good),
        ]
        result = extract_entities("Bob led the team.")
        assert [e.name for e in result] == ["Bob"]
        assert mock_get_llm.return_value.chat.call_count == 2

    @patch("services.entities.config.get_llm_provider")
    def test_extract_entities_asks_for_low_temperature(self, mock_get_llm):
        # LUM-1063: extraction asks the local model for 0.2 (no temperature ran at 1.0).
        from services import entities

        mock_get_llm.return_value.chat.return_value = _llm_response("[]")
        extract_entities("Bob led the team.")
        sent = mock_get_llm.return_value.chat.call_args.kwargs["temperature"]
        assert sent == entities._EXTRACT_TEMPERATURE == 0.2

    @patch("services.entities.config.get_llm_provider")
    def test_extract_entities_retry_uses_same_temperature(self, mock_get_llm):
        # "sorry" holds nothing salvage_json_array_items can keep, so the retry fires. A
        # partial array such as '[{"name": "A"}, {"name"' would be salvaged and skip the
        # retry, quietly making this a one-call test.
        good = json.dumps([_entity_json("Bob", "PERSON")])
        mock_get_llm.return_value.chat.side_effect = [
            _llm_response("sorry"),
            _llm_response(good),
        ]
        assert [e.name for e in extract_entities("Bob led the team.")] == ["Bob"]
        calls = mock_get_llm.return_value.chat.call_args_list
        assert mock_get_llm.return_value.chat.call_count == 2
        assert [c.kwargs["temperature"] for c in calls] == [0.2, 0.2]

    @patch("services.entities.config.get_llm_provider")
    def test_multiple_entities_parsed(self, mock_get_llm):
        payload = [
            _entity_json("Alice", "PERSON"),
            _entity_json("Acme Corp", "ORG", [], ["finance"]),
            _entity_json("Project X", "PROJECT"),
        ]
        mock_get_llm.return_value.chat.return_value = _llm_response(json.dumps(payload))

        result = extract_entities("Alice works at Acme Corp on Project X.")

        assert len(result) == 3
        assert {e.name for e in result} == {"Alice", "Acme Corp", "Project X"}

    @patch("services.entities.config.get_llm_provider")
    def test_markdown_code_fence_stripped(self, mock_get_llm):
        payload = [_entity_json()]
        fenced = f"```json\n{json.dumps(payload)}\n```"
        mock_get_llm.return_value.chat.return_value = _llm_response(fenced)

        result = extract_entities("Alice wrote the report.")
        assert len(result) == 1
        assert result[0].name == "Alice"

    @patch("services.entities.config.get_llm_provider")
    def test_non_json_response_returns_empty(self, mock_get_llm):
        mock_get_llm.return_value.chat.return_value = _llm_response("sorry, no entities found")

        result = extract_entities("Some text.")
        assert result == []

    @patch("services.entities.config.get_llm_provider")
    def test_non_list_json_returns_empty(self, mock_get_llm):
        mock_get_llm.return_value.chat.return_value = _llm_response('{"name": "Alice"}')

        result = extract_entities("Alice said hello.")
        assert result == []

    @patch("services.entities.config.get_llm_provider")
    def test_empty_json_array_returns_empty(self, mock_get_llm):
        mock_get_llm.return_value.chat.return_value = _llm_response("[]")

        result = extract_entities("No names here.")
        assert result == []

    @patch("services.entities.config.get_llm_provider")
    def test_malformed_items_skipped_valid_items_kept(self, mock_get_llm):
        payload = [
            {"entity_type": "PERSON"},  # missing 'name'
            _entity_json("Charlie", "CONCEPT"),
        ]
        mock_get_llm.return_value.chat.return_value = _llm_response(json.dumps(payload))

        result = extract_entities("Charlie discussed a concept.")
        assert len(result) == 1
        assert result[0].name == "Charlie"

    @patch("services.entities.config.get_llm_provider")
    def test_llm_exception_returns_empty(self, mock_get_llm):
        mock_get_llm.return_value.chat.side_effect = RuntimeError("LLM unavailable")

        result = extract_entities("Some session text.")
        assert result == []

    @patch("services.entities.config.get_llm_provider")
    def test_original_language_preserved(self, mock_get_llm):
        payload = [_entity_json("Bundesamt für Statistik", "ORG", ["BFS"], ["government"])]
        mock_get_llm.return_value.chat.return_value = _llm_response(json.dumps(payload))

        result = extract_entities("Das Bundesamt für Statistik veröffentlichte neue Daten.")
        assert result[0].name == "Bundesamt für Statistik"

    @patch("services.entities.config.get_llm_provider")
    def test_one_bad_item_does_not_discard_the_others(self, mock_get_llm):
        """A null alias list used to raise a ValidationError that threw away the
        whole reply (0.14.1 release smoke: no entities on most runs)."""
        payload = [
            {"name": "Lumogis", "entity_type": "ORG", "aliases": None, "context_tags": None},
            _entity_json("Maren Voss", "PERSON", ["Maren"], ["logbook"]),
        ]
        mock_get_llm.return_value.chat.return_value = _llm_response(json.dumps(payload))

        result = extract_entities("Maren Voss used Lumogis.")

        assert [e.name for e in result] == ["Lumogis", "Maren Voss"]
        assert result[0].aliases == [] and result[0].context_tags == []

    @patch("services.entities.config.get_llm_provider")
    def test_empty_and_null_words_are_not_aliases(self, mock_get_llm):
        """LUM-1007: "May" was stored with the other name "null"."""
        payload = [
            {"name": "May", "entity_type": "CONCEPT", "aliases": ["null", "", " ", "None", "May"]},
            {"name": "Anna Becker", "entity_type": "person", "aliases": "Anna"},
            {"name": "null", "entity_type": "PERSON"},
            {"name": "Westway", "entity_type": "Organization", "aliases": ["Westway", 7]},
        ]
        mock_get_llm.return_value.chat.return_value = _llm_response(json.dumps(payload))

        result = {e.name: e for e in extract_entities("text")}

        assert set(result) == {"May", "Anna Becker", "Westway"}
        assert result["May"].aliases == []
        assert result["Anna Becker"].aliases == ["Anna"]
        assert result["Anna Becker"].entity_type == "PERSON"
        assert result["Westway"].entity_type == "ORG"
        assert result["Westway"].aliases == []

    @patch("services.entities.config.get_llm_provider")
    def test_retries_once_when_the_reply_is_not_json(self, mock_get_llm):
        good = json.dumps([_entity_json("Tobias Hale", "PERSON")])
        mock_get_llm.return_value.chat.side_effect = [
            _llm_response('[{"name": "Tobias Hale", "context_tags": ["baker\'] }'),
            _llm_response(good),
        ]

        result = extract_entities("Tobias Hale ran the bakery.")

        assert [e.name for e in result] == ["Tobias Hale"]
        assert mock_get_llm.return_value.chat.call_count == 2

    @patch("services.entities.config.get_llm_provider")
    def test_one_broken_item_keeps_the_well_formed_ones(self, mock_get_llm):
        # Real llama3.2:3b replies to the release-smoke fixture (0.16.0 GRAPH-ENTITIES):
        # one slip anywhere made the whole array unparseable, the retry often slipped too,
        # and the document got no entities at all (about 1 run in 4 on CPU).
        replies = [
            '[\n  {"name": "Maren Voss", "entity_type": "PERSON",\n'
            '   "aliases": ["Maren"], "context_tags": ["harbour", "keeper"]},\n'
            '  {"name": "Tobias Hale", "entity_type": "PERSON",\n'
            '   "aliases": [], "context_tags": ["bayery", "baker"]},\n'
            '  {"name": "Councillor Priya Anand", "entity_type": "PERSON",\n'
            '   "aliases", "context_tags": ["town-government", "law"]} \n]',
            '[\n  {"name": "Maren Voss", "entity_type": "PERSON",\n'
            '   "aliases": ["Maren"], "context_tags": ["household", "lore"]},\n'
            '  {"name": "Councillor Priya Anand", "entity_type": "PERSON",\n'
            '   "aliases": ["Priya Anand"], "context_tags": ["government", "leader\']},\n'
            '  {"name": "Jonas Berg", "entity_type": "PERSON",\n'
            '   "aliases": ["Jonas"], "context_tags": ["engineering"]},\n'
            '  {"name": "Gull Rock", "entity_type": "GEO", },\n]',
        ]
        expected = [["Maren Voss", "Tobias Hale"], ["Maren Voss", "Jonas Berg", "Gull Rock"]]
        for reply, names in zip(replies, expected):
            mock_get_llm.reset_mock()
            mock_get_llm.return_value.chat.return_value = _llm_response(reply)

            result = extract_entities("Notes from the household library.")

            assert [e.name for e in result] == names
            # Something usable came back, so no second 70-second call on a CPU box.
            assert mock_get_llm.return_value.chat.call_count == 1

    @patch("services.entities.config.get_llm_provider")
    def test_gives_up_after_two_bad_replies(self, mock_get_llm):
        mock_get_llm.return_value.chat.return_value = _llm_response("sorry, no entities")

        assert extract_entities("Some text.") == []
        assert mock_get_llm.return_value.chat.call_count == 2

    @patch("services.entities.config.get_llm_provider")
    def test_trailing_comma_and_prose_are_forgiven(self, mock_get_llm):
        reply = (
            'Here are the entities:\n[{"name": "Port Elowen", "entity_type": "CONCEPT",},]\n'
            "Hope this helps."
        )
        mock_get_llm.return_value.chat.return_value = _llm_response(reply)

        result = extract_entities("Port Elowen is a harbour town.")

        assert [e.name for e in result] == ["Port Elowen"]
        assert mock_get_llm.return_value.chat.call_count == 1


# ---------------------------------------------------------------------------
# store_entities — unit tests
# ---------------------------------------------------------------------------


class TestStoreEntities:
    def _setup(self, existing_entity=None):
        ms = TrackingMetadataStore(existing_entity=existing_entity)
        vs = MockVectorStore()
        emb = MockEmbedder()
        _config._instances["metadata_store"] = ms
        _config._instances["vector_store"] = vs
        _config._instances["embedder"] = emb
        return ms, vs

    def teardown_method(self):
        _config._instances.clear()

    def test_empty_entities_is_noop(self):
        ms, vs = self._setup()
        store_entities([], evidence_id="sess-1", evidence_type="SESSION")
        assert ms.executed == []
        assert vs.count("entities") == 0

    @patch("services.entities.hooks.fire_background")
    def test_new_entity_inserted(self, mock_fire):
        ms, vs = self._setup(existing_entity=None)
        entity = ExtractedEntity(
            name="Diana",
            entity_type="PERSON",
            aliases=["Di"],
            context_tags=["leadership"],
        )

        store_entities([entity], evidence_id="sess-abc", evidence_type="SESSION", user_id="u1")

        insert_calls = [q for q, _ in ms.executed if "INSERT INTO entities" in q]
        assert len(insert_calls) == 1

        relation_calls = [q for q, _ in ms.executed if "INSERT INTO entity_relations" in q]
        assert len(relation_calls) == 1
        relation_params = next(p for q, p in ms.executed if "INSERT INTO entity_relations" in q)
        assert relation_params[1] == "MENTIONED_IN_SESSION"
        assert relation_params[2] == "SESSION"
        assert relation_params[3] == "sess-abc"

        assert vs.count("entities") == 1
        mock_fire.assert_called_once()
        fired_kwargs = mock_fire.call_args.kwargs
        assert fired_kwargs["name"] == "Diana"
        assert fired_kwargs["evidence_type"] == "SESSION"

    @patch("services.entities.hooks.fire_background")
    def test_existing_entity_updated_not_inserted(self, mock_fire):
        # Two overlapping context_tags (>= 2) → merge decision
        existing = {
            "entity_id": str(uuid.uuid4()),
            "name": "Diana",
            "aliases": ["Di"],
            "context_tags": ["leadership", "strategy"],
            "mention_count": 2,
        }
        ms, vs = self._setup(existing_entity=existing)
        entity = ExtractedEntity(
            name="Diana",
            entity_type="PERSON",
            aliases=["Diana Prince"],
            context_tags=["strategy", "leadership"],
        )

        store_entities([entity], evidence_id="sess-xyz", evidence_type="SESSION", user_id="u1")

        insert_calls = [q for q, _ in ms.executed if "INSERT INTO entities" in q]
        update_calls = [q for q, _ in ms.executed if "UPDATE entities" in q]
        assert len(insert_calls) == 0
        assert len(update_calls) == 1

        update_params = next(p for q, p in ms.executed if "UPDATE entities" in q)
        merged_aliases = update_params[0]
        merged_tags = update_params[1]
        assert "Di" in merged_aliases
        assert "Diana Prince" in merged_aliases
        assert "leadership" in merged_tags
        assert "strategy" in merged_tags

    def _alias_merge_setup(self, *, stored_type="PERSON"):
        existing = {
            "entity_id": str(uuid.uuid4()),
            "name": "Dr. Meier",
            "entity_type": stored_type,
            "aliases": ["Meier"],
            "context_tags": ["clinic", "hospital"],
            "mention_count": 2,
        }
        ms, vs = self._setup(existing_entity=existing)
        return existing, ms, vs

    @patch("services.entities.hooks.fire_background")
    def test_alias_match_fires_canonical_name(self, mock_fire):
        _, _, _ = self._alias_merge_setup()
        entity = ExtractedEntity(
            name="Meier", entity_type="PERSON", context_tags=["clinic", "hospital"]
        )

        store_entities([entity], evidence_id="d1", evidence_type="DOCUMENT", user_id="u")

        assert mock_fire.call_args.kwargs["name"] == "Dr. Meier"

    @patch("services.entities.hooks.fire_background")
    def test_new_entity_fires_surface_name(self, mock_fire):
        self._setup(existing_entity=None)
        entity = ExtractedEntity(name="Meier", entity_type="PERSON", context_tags=["clinic"])

        store_entities([entity], evidence_id="d1", evidence_type="DOCUMENT", user_id="u")

        assert mock_fire.call_args.kwargs["name"] == "Meier"

    @patch("services.entities.hooks.fire_background")
    def test_alias_match_point_carries_canonical_name(self, mock_fire):
        _, _, vs = self._alias_merge_setup()
        entity = ExtractedEntity(
            name="Meier", entity_type="PERSON", context_tags=["clinic", "hospital", "ward"]
        )

        store_entities([entity], evidence_id="d1", evidence_type="DOCUMENT", user_id="u")

        point = vs._collections["entities"][0]
        assert point["id"] == str(uuid.uuid5(uuid.NAMESPACE_URL, "entity::u::meier"))
        assert point["payload"]["name"] == "Dr. Meier"
        assert "Meier" in point["payload"]["aliases"]
        assert "ward" in point["payload"]["context_tags"]

    @patch("services.entities.hooks.fire_background")
    def test_alias_match_uses_stored_type(self, mock_fire):
        _, _, vs = self._alias_merge_setup(stored_type="ORG")
        entity = ExtractedEntity(
            name="Meier", entity_type="PROJECT", context_tags=["clinic", "hospital"]
        )

        store_entities([entity], evidence_id="d1", evidence_type="DOCUMENT", user_id="u")

        assert mock_fire.call_args.kwargs["entity_type"] == "ORG"
        assert vs._collections["entities"][0]["payload"]["entity_type"] == "ORG"

    @patch("services.entities.hooks.fire_background")
    def test_new_path_uses_incoming_type(self, mock_fire):
        _, vs = self._setup(existing_entity=None)
        entity = ExtractedEntity(name="Zed", entity_type="PROJECT", context_tags=["a"])

        store_entities([entity], evidence_id="d1", evidence_type="DOCUMENT", user_id="u")

        assert mock_fire.call_args.kwargs["entity_type"] == "PROJECT"
        assert vs._collections["entities"][0]["payload"]["entity_type"] == "PROJECT"

    @patch("services.entities.hooks.fire_background")
    def test_relation_type_document(self, mock_fire):
        ms, vs = self._setup(existing_entity=None)
        entity = ExtractedEntity(name="Acme", entity_type="ORG")

        store_entities([entity], evidence_id="/data/report.pdf", evidence_type="DOCUMENT")

        relation_params = next(p for q, p in ms.executed if "INSERT INTO entity_relations" in q)
        assert relation_params[1] == "MENTIONED_IN_DOCUMENT"
        assert relation_params[2] == "DOCUMENT"

    @patch("services.entities.hooks.fire_background")
    def test_qdrant_upsert_idempotent_same_entity(self, mock_fire):
        ms, vs = self._setup(existing_entity=None)
        entity = ExtractedEntity(name="Eve", entity_type="PERSON", context_tags=["security"])

        store_entities([entity], evidence_id="sess-1", evidence_type="SESSION", user_id="u1")
        point_id_first = vs._collections["entities"][0]["id"]

        # Reset executed to allow a second store call (still no existing entity)
        ms._existing = None
        ms.executed.clear()
        store_entities([entity], evidence_id="sess-2", evidence_type="SESSION", user_id="u1")
        point_id_second = vs._collections["entities"][-1]["id"]

        assert point_id_first == point_id_second, "Same entity should produce same Qdrant point ID"

    @patch("services.entities.hooks.fire_background")
    def test_multiple_entities_each_fires_hook(self, mock_fire):
        ms, vs = self._setup(existing_entity=None)
        entities = [
            ExtractedEntity(name="Frank", entity_type="PERSON"),
            ExtractedEntity(name="GovOrg", entity_type="ORG"),
        ]

        store_entities(entities, evidence_id="sess-multi", evidence_type="SESSION")

        assert mock_fire.call_count == 2
        fired_names = {c.kwargs["name"] for c in mock_fire.call_args_list}
        assert fired_names == {"Frank", "GovOrg"}

    @patch("services.entities.hooks.fire_background")
    def test_one_entity_failure_does_not_abort_others(self, mock_fire):
        ms, vs = self._setup(existing_entity=None)
        entities = [
            ExtractedEntity(name="Good Entity", entity_type="CONCEPT"),
            ExtractedEntity(name="Bad Entity", entity_type="PERSON"),
        ]

        original_execute = ms.execute

        def execute_with_bomb(query, params=None):
            if params and "Bad Entity" in str(params):
                raise RuntimeError("DB write failed")
            original_execute(query, params)

        ms.execute = execute_with_bomb

        store_entities(entities, evidence_id="sess-err", evidence_type="SESSION")

        assert mock_fire.call_count == 1
        assert mock_fire.call_args.kwargs["name"] == "Good Entity"

    @patch("services.entities.hooks.fire_background")
    def test_alias_same_as_name_excluded(self, mock_fire):
        ms, vs = self._setup(existing_entity=None)
        entity = ExtractedEntity(
            name="Alice",
            entity_type="PERSON",
            aliases=["Alice", "Ali"],
        )

        store_entities([entity], evidence_id="sess-1", evidence_type="SESSION")

        insert_params = next(p for q, p in ms.executed if "INSERT INTO entities" in q)
        aliases_stored = insert_params[3]
        assert "Alice" not in aliases_stored
        assert "Ali" in aliases_stored

    # ----------------------------------------------------------------------
    # Migration 012 — entity_relations evidence dedup contract
    # See .cursor/plans/entity_relations_evidence_dedup.plan.md
    # ----------------------------------------------------------------------

    @patch("services.entities.hooks.fire_background")
    def test_store_entities_writer_emits_on_conflict_do_nothing(self, mock_fire):
        """The entity_relations INSERT must carry the dedup ON CONFLICT clause.

        Regression gate for migration 012: if a future edit drops the
        ON CONFLICT target or changes its column list, this test fails
        loudly before the writer can re-introduce duplicate rows.

        Limitation: this regex inspects the *literal* INSERT string passed
        to ms.execute(). Dynamically assembled SQL (e.g. concatenation of
        "ON " + "CONFLICT") would slip past it. That is out of scope for an
        honest-edit regression gate.
        """
        ms, _ = self._setup(existing_entity=None)
        entity = ExtractedEntity(name="OnConflictTest", entity_type="ORG")

        store_entities([entity], evidence_id="sess-oc", evidence_type="SESSION", user_id="u1")

        relation_queries = [q for q, _p in ms.executed if "INSERT INTO entity_relations" in q]
        assert len(relation_queries) == 1, (
            f"expected exactly one entity_relations INSERT, got {len(relation_queries)}"
        )
        query = relation_queries[0]
        # Tolerate whitespace variation; lock the column tuple + DO NOTHING action.
        pattern = re.compile(
            r"ON\s+CONFLICT\s*\(\s*source_id\s*,\s*evidence_id\s*,\s*"
            r"relation_type\s*,\s*user_id\s*\)\s*DO\s+NOTHING",
            re.IGNORECASE,
        )
        assert pattern.search(query), (
            "entity_relations INSERT is missing the post-012 dedup clause "
            "ON CONFLICT (source_id, evidence_id, relation_type, user_id) DO NOTHING. "
            f"Got query: {query!r}"
        )

    @patch("services.entities.hooks.fire_background")
    def test_store_entities_is_idempotent_on_repeat_evidence(self, mock_fire):
        """Writer-shape idempotency contract (NOT row-collapse — see below).

        Mocks cannot exercise the real Postgres ON CONFLICT path, so this
        test does not verify that the database collapses duplicate rows
        (that is owned by the unique index from migration 012). What it
        DOES verify is the writer-side contract that downstream subscribers
        depend on: every store_entities call for a given (entity, evidence)
        pair fires exactly one ENTITY_CREATED hook and emits exactly one
        entity_relations INSERT carrying the ON CONFLICT clause — even on
        repeat ingest. Together with Test 1 (clause shape) and the unique
        index itself (migration 012), this nails down the end-to-end dedup
        contract from this layer's perspective.
        """
        ms, _ = self._setup(existing_entity=None)
        entity = ExtractedEntity(name="RepeatEntity", entity_type="PERSON")

        store_entities([entity], evidence_id="sess-rep", evidence_type="SESSION", user_id="u1")
        ms._existing = None  # second call: writer also sees no prior row
        store_entities([entity], evidence_id="sess-rep", evidence_type="SESSION", user_id="u1")

        relation_queries = [q for q, _p in ms.executed if "INSERT INTO entity_relations" in q]
        assert len(relation_queries) == 2, (
            f"expected one entity_relations INSERT per call, got {len(relation_queries)}"
        )
        for query in relation_queries:
            assert "ON CONFLICT" in query.upper(), (
                "every entity_relations INSERT must carry the dedup clause"
            )

        assert mock_fire.call_count == 2, (
            "ENTITY_CREATED must fire on every call — downstream subscribers "
            "(graph projection, audit) depend on this signal even when the "
            "underlying row is dropped by ON CONFLICT DO NOTHING"
        )

    def test_tools_query_entity_uses_distinct_on_for_recent_relations(self):
        """services/tools.py:_query_entity must use DISTINCT ON wrapped in a
        subquery with an outer ORDER BY created_at DESC LIMIT 10.

        The subquery wrapper preserves "10 most recent distinct mentions"
        semantics. A naked DISTINCT ON ... ORDER BY evidence_id, ... LIMIT 10
        would return the 10 alphabetically-first evidence_ids instead — a
        silent correctness regression. This test fails on that shape.
        """
        from services import tools as tools_module

        source = inspect.getsource(tools_module._query_entity)
        # Collapse Python string-concatenation whitespace and quote chars so
        # the SQL pattern matches across split string literals (e.g.
        # `") sub " "ORDER BY..."`).
        flat = re.sub(r"['\"\s]+", " ", source)

        # Lock the canonical shape: DISTINCT ON inside a subquery, with
        # outer ORDER BY created_at DESC LIMIT 10 outside the closing ")".
        inner_pattern = re.compile(
            r"DISTINCT\s+ON\s*\(\s*evidence_id\s*,\s*relation_type\s*\)",
            re.IGNORECASE,
        )
        assert inner_pattern.search(flat), (
            "services/tools.py:_query_entity must use DISTINCT ON "
            "(evidence_id, relation_type) on the entity_relations SELECT."
        )

        outer_pattern = re.compile(
            r"\)\s*sub\s+ORDER\s+BY\s+created_at\s+DESC\s+LIMIT\s+10",
            re.IGNORECASE,
        )
        assert outer_pattern.search(flat), (
            "services/tools.py:_query_entity DISTINCT ON SELECT must be "
            "wrapped in a subquery aliased `sub`, with the outer query "
            "applying ORDER BY created_at DESC LIMIT 10. A naked DISTINCT "
            "ON ... LIMIT 10 returns the 10 alphabetically-first "
            "evidence_ids instead of the 10 most recent — a silent "
            "correctness regression."
        )

    def test_tools_query_entity_qdrant_fallback_uses_visible_filter(self):
        """services/tools.py:_query_entity Qdrant fallback MUST go through
        :func:`visibility.visible_qdrant_filter`, mirroring the Postgres
        path's :func:`visibility.visible_filter` use.

        Asymmetry here is a real household-sharing leak: Alice publishes
        an entity as ``shared``; Bob's exact-name lookup hits the Postgres
        path and finds it (visible_filter admits shared/system); but if
        the Qdrant fallback uses a raw ``user_id`` payload filter, Bob's
        near-miss semantic lookup silently drops the row. Pin both halves
        of the contract by source inspection so a regression cannot
        re-introduce a bare ``{"key": "user_id", "match": ...}`` shape on
        this code path.
        """
        from services import tools as tools_module

        source = inspect.getsource(tools_module._query_entity)

        # Both helpers must be referenced — Postgres path AND Qdrant path
        # resolve through the household visibility rule.
        assert "visible_filter" in source, (
            "services/tools.py:_query_entity Postgres lookup must use "
            "visibility.visible_filter so shared/system entities are "
            "reachable by exact name."
        )
        assert "visible_qdrant_filter" in source, (
            "services/tools.py:_query_entity Qdrant fallback must use "
            "visibility.visible_qdrant_filter so shared/system entities "
            "are reachable by semantic similarity. A raw "
            '`{"key": "user_id", ...}` payload filter is a sharing leak.'
        )

        # Defence-in-depth: forbid a bare user_id-only payload-filter
        # shape on the Qdrant call site (collapse whitespace + quotes
        # like the existing DISTINCT ON test). This catches the legacy
        # `filter={"must": [{"key": "user_id", "match": {"value": ...}}]}`
        # being re-introduced under the `else:` branch.
        flat = re.sub(r"\s+", "", source)
        legacy_shape = 'filter={"must":[{"key":"user_id","match":{"value":user_id}}]}'
        assert legacy_shape not in flat, (
            "services/tools.py:_query_entity Qdrant fallback re-introduced "
            "the legacy user_id-only payload filter — this breaks the "
            "Postgres↔Qdrant visibility symmetry. Use visible_qdrant_filter."
        )


def test_restore_path_remains_generic_on_conflict_do_nothing():
    """routes/admin.py restore must use generic ON CONFLICT DO NOTHING (no
    inference target column list).

    This is a forward-compatibility contract: a generic clause is satisfied
    by ANY unique constraint on the target table, including the new
    migration-012 unique index on entity_relations. If a future edit
    inserts an explicit (col1, col2, ...) target list here, the restore
    would break for any table whose unique constraint differs from that
    list. This test pins the generic shape.
    """
    from routes import admin as admin_module

    source = inspect.getsource(admin_module)

    # Pattern: ON CONFLICT immediately followed by DO NOTHING (no parens).
    pattern = re.compile(r"ON\s+CONFLICT\s+DO\s+NOTHING", re.IGNORECASE)
    matches = pattern.findall(source)
    assert matches, (
        "routes/admin.py restore must emit a generic 'ON CONFLICT DO NOTHING' "
        "(no inference target) so it stays forward-compatible with any unique "
        "constraint on the target table — including the post-012 unique index "
        "on entity_relations(source_id, evidence_id, relation_type, user_id)."
    )

    # Also assert that no ON CONFLICT in admin.py carries an explicit target
    # column list — a stricter pin to catch partial reverts.
    explicit_target = re.compile(r"ON\s+CONFLICT\s*\([^)]+\)\s*DO\s+NOTHING", re.IGNORECASE)
    assert not explicit_target.search(source), (
        "routes/admin.py restore must NOT use ON CONFLICT (target_cols) DO NOTHING — "
        "the generic form is required for cross-table forward-compatibility."
    )


# ---------------------------------------------------------------------------
# Route: POST /entities/extract
# ---------------------------------------------------------------------------


class TestEntitiesExtractRoute:
    def test_entities_extract_returns_queued(self):
        import main
        from fastapi.testclient import TestClient

        with (
            patch("routes.data.enqueue", return_value=1) as mock_enq,
            TestClient(main.app) as client,
        ):
            resp = client.post(
                "/entities/extract",
                json={
                    "text": "Alice met Bob at Acme Corp.",
                    "evidence_id": "sess-route-test",
                    "evidence_type": "SESSION",
                },
            )

        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "extraction queued"
        assert data["evidence_id"] == "sess-route-test"
        mock_enq.assert_called_once()
        assert mock_enq.call_args.kwargs["kind"] == "entities_extract"

    def test_entities_extract_missing_text_returns_422(self):
        import main
        from fastapi.testclient import TestClient

        with TestClient(main.app) as client:
            resp = client.post(
                "/entities/extract",
                json={"evidence_id": "sess-x"},
            )

        assert resp.status_code == 422

    def test_entities_extract_missing_evidence_id_returns_422(self):
        import main
        from fastapi.testclient import TestClient

        with TestClient(main.app) as client:
            resp = client.post(
                "/entities/extract",
                json={"text": "some text"},
            )

        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Route: POST /session/end triggers entity extraction
# ---------------------------------------------------------------------------


class TestSessionEndTriggersExtraction:
    @patch("routes.data.enqueue", return_value=1)
    def test_session_end_enqueues_with_messages_in_payload(self, mock_enqueue):
        import uuid

        import main
        from fastapi.testclient import TestClient

        session_id = str(uuid.uuid4())
        with TestClient(main.app) as client:
            resp = client.post(
                "/session/end",
                json={
                    "session_id": session_id,
                    "messages": [
                        {"role": "user", "content": "Alice wrote the report."},
                        {"role": "assistant", "content": "Got it."},
                    ],
                },
            )

        assert resp.status_code == 200
        assert resp.json()["status"] == "session end queued"
        mock_enqueue.assert_called_once()
        payload = mock_enqueue.call_args.kwargs["payload"]
        assert payload["session_id"] == session_id
        msgs = payload["messages"]
        assert any(m["content"] == "Alice wrote the report." for m in msgs)
        assert any(m["content"] == "Got it." for m in msgs)

    @patch("routes.data.enqueue", return_value=1)
    def test_session_end_enqueues_session_id_for_downstream_evidence(self, mock_enqueue):
        import uuid

        import main
        from fastapi.testclient import TestClient

        session_id = str(uuid.uuid4())
        with TestClient(main.app) as client:
            client.post(
                "/session/end",
                json={
                    "session_id": session_id,
                    "messages": [{"role": "user", "content": "hello"}],
                },
            )

        payload = mock_enqueue.call_args.kwargs["payload"]
        assert payload["session_id"] == session_id
        assert mock_enqueue.call_args.kwargs["kind"] == "session_end"


# ---------------------------------------------------------------------------
# resolve_entity — unit tests
# ---------------------------------------------------------------------------


class TestResolveEntity:
    def _existing(self, context_tags: list[str]) -> dict:
        return {
            "entity_id": str(uuid.uuid4()),
            "name": "Alice",
            "aliases": [],
            "context_tags": context_tags,
            "mention_count": 1,
        }

    def test_no_existing_returns_new(self):
        entity = ExtractedEntity(name="Alice", entity_type="PERSON", context_tags=["leadership"])
        assert resolve_entity(entity, None) == "new"

    def test_two_tag_overlap_returns_merge(self):
        entity = ExtractedEntity(
            name="Alice", entity_type="PERSON", context_tags=["leadership", "finance"]
        )
        existing = self._existing(["leadership", "finance", "strategy"])
        assert resolve_entity(entity, existing) == "merge"

    def test_exactly_two_tag_overlap_returns_merge(self):
        entity = ExtractedEntity(
            name="Alice", entity_type="PERSON", context_tags=["leadership", "engineering"]
        )
        existing = self._existing(["leadership", "engineering"])
        assert resolve_entity(entity, existing) == "merge"

    def test_one_tag_overlap_returns_ambiguous(self):
        entity = ExtractedEntity(
            name="Alice", entity_type="PERSON", context_tags=["leadership", "finance"]
        )
        existing = self._existing(["leadership", "strategy"])
        assert resolve_entity(entity, existing) == "ambiguous"

    def test_zero_tag_overlap_returns_new(self):
        entity = ExtractedEntity(name="Alice", entity_type="PERSON", context_tags=["finance"])
        existing = self._existing(["engineering", "strategy"])
        assert resolve_entity(entity, existing) == "new"

    def test_empty_entity_tags_always_returns_new(self):
        entity = ExtractedEntity(name="Alice", entity_type="PERSON", context_tags=[])
        existing = self._existing(["leadership", "finance"])
        assert resolve_entity(entity, existing) == "new"

    def test_empty_existing_tags_always_returns_new(self):
        entity = ExtractedEntity(name="Alice", entity_type="PERSON", context_tags=["leadership"])
        existing = self._existing([])
        assert resolve_entity(entity, existing) == "new"


# ---------------------------------------------------------------------------
# store_entities — ambiguous resolution writes to review_queue
# ---------------------------------------------------------------------------


class TestAmbiguousResolution:
    def _setup(self, existing_entity=None):
        ms = TrackingMetadataStore(existing_entity=existing_entity)
        vs = MockVectorStore()
        emb = MockEmbedder()
        _config._instances["metadata_store"] = ms
        _config._instances["vector_store"] = vs
        _config._instances["embedder"] = emb
        return ms, vs

    def teardown_method(self):
        _config._instances.clear()

    @patch("services.entities.hooks.fire_background")
    def test_ambiguous_match_logs_to_review_queue(self, mock_fire):
        # 1 overlapping tag → ambiguous
        existing = {
            "entity_id": str(uuid.uuid4()),
            "name": "Alice",
            "aliases": [],
            "context_tags": ["leadership", "finance"],
            "mention_count": 1,
        }
        ms, _ = self._setup(existing_entity=existing)
        entity = ExtractedEntity(
            name="Alice",
            entity_type="PERSON",
            context_tags=["leadership", "engineering"],  # overlap = 1 → ambiguous
        )

        store_entities([entity], evidence_id="sess-amb", evidence_type="SESSION", user_id="u1")

        review_calls = [q for q, _ in ms.executed if "INSERT INTO review_queue" in q]
        assert len(review_calls) == 1

        # A new entity row is also inserted (conservative: keep separate)
        insert_calls = [q for q, _ in ms.executed if "INSERT INTO entities" in q]
        assert len(insert_calls) == 1

    @patch("services.entities.hooks.fire_background")
    def test_zero_tag_overlap_creates_separate_entity_no_review_queue(self, mock_fire):
        existing = {
            "entity_id": str(uuid.uuid4()),
            "name": "Alice",
            "aliases": [],
            "context_tags": ["engineering"],
            "mention_count": 1,
        }
        ms, _ = self._setup(existing_entity=existing)
        entity = ExtractedEntity(
            name="Alice",
            entity_type="PERSON",
            context_tags=["finance"],  # 0 overlap → new
        )

        store_entities([entity], evidence_id="sess-new", evidence_type="SESSION", user_id="u1")

        review_calls = [q for q, _ in ms.executed if "INSERT INTO review_queue" in q]
        assert len(review_calls) == 0
        insert_calls = [q for q, _ in ms.executed if "INSERT INTO entities" in q]
        assert len(insert_calls) == 1


# ---------------------------------------------------------------------------
# MENTIONED_IN_DOCUMENT — entity extraction triggered from ingest
# ---------------------------------------------------------------------------


class TestIngestEntityExtraction:
    @patch("services.entities.store_entities")
    @patch("services.entities.extract_entities", return_value=[])
    def test_ingest_file_triggers_entity_extraction(self, mock_extract, mock_store):
        """ingest_file() must call extract_entities with the document text."""
        import os
        import tempfile

        # Create a temp .txt file
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False, encoding="utf-8"
        ) as f:
            f.write("Alice worked at Acme Corp on the Zurich project.\n")
            tmp_path = f.name

        try:
            from services.ingest import ingest_file

            with (
                patch("services.ingest.config.get_metadata_store") as mock_ms,
                patch("services.ingest.config.get_embedder") as mock_emb,
                patch("services.ingest.config.get_vector_store") as mock_vs,
                patch("services.ingest.config.get_extractors") as mock_ext,
                patch("services.ingest.hooks.fire"),
            ):
                # Configure minimal mocks
                mock_ms.return_value.fetch_one.return_value = None
                mock_ms.return_value.execute.return_value = None
                mock_emb.return_value.embed_batch.return_value = [[0.0] * 768]
                mock_vs.return_value.upsert.return_value = None
                mock_ext.return_value = {".txt": lambda p: open(p).read()}

                ingest_file(tmp_path, user_id="test-user")

            mock_extract.assert_called_once()
            call_text = mock_extract.call_args.args[0]
            assert "Alice" in call_text
        finally:
            os.unlink(tmp_path)

    @patch("services.entities.store_entities")
    @patch("services.entities.extract_entities")
    def test_ingest_file_stores_with_document_evidence_type(self, mock_extract, mock_store):
        """Entities from ingest must be stored with evidence_type=DOCUMENT."""
        import os
        import tempfile

        from models.entities import ExtractedEntity

        fake_entity = ExtractedEntity(name="Alice", entity_type="PERSON")
        mock_extract.return_value = [fake_entity]

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False, encoding="utf-8"
        ) as f:
            f.write("Alice worked at Acme Corp.\n")
            tmp_path = f.name

        try:
            from services.ingest import ingest_file

            with (
                patch("services.ingest.config.get_metadata_store") as mock_ms,
                patch("services.ingest.config.get_embedder") as mock_emb,
                patch("services.ingest.config.get_vector_store") as mock_vs,
                patch("services.ingest.config.get_extractors") as mock_ext,
                patch("services.ingest.hooks.fire"),
            ):
                mock_ms.return_value.fetch_one.return_value = None
                mock_ms.return_value.execute.return_value = None
                mock_emb.return_value.embed_batch.return_value = [[0.0] * 768]
                mock_vs.return_value.upsert.return_value = None
                mock_ext.return_value = {".txt": lambda p: open(p).read()}

                ingest_file(tmp_path, user_id="test-user")

            mock_store.assert_called_once()
            _, kwargs = mock_store.call_args
            assert kwargs["evidence_type"] == "DOCUMENT"
            assert kwargs["evidence_id"] == tmp_path
        finally:
            os.unlink(tmp_path)


# ---------------------------------------------------------------------------
# Route: GET /entities
# ---------------------------------------------------------------------------


class TestGetEntitiesEndpoint:
    def _setup_ms(self, rows: list[dict]):
        ms = MockMetadataStore()

        def _fetch_all(q, p=None):
            # Return entity rows only for entity queries.  Other queries fired
            # during lifespan startup (e.g. feed_monitor loading FROM sources)
            # must receive an empty list to avoid KeyError on missing columns.
            if "FROM entities" in q:
                return rows
            return []

        ms.fetch_all = _fetch_all
        _config._instances["metadata_store"] = ms
        return ms

    def teardown_method(self):
        _config._instances.clear()

    def test_returns_entity_list(self):
        import main
        from fastapi.testclient import TestClient

        rows = [
            {
                "name": "Alice",
                "entity_type": "PERSON",
                "mention_count": 3,
                "aliases": ["Ali"],
                "context_tags": ["leadership"],
            }
        ]
        self._setup_ms(rows)

        with TestClient(main.app) as client:
            resp = client.get("/entities")

        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["name"] == "Alice"
        assert data[0]["mention_count"] == 3
        assert data[0]["aliases"] == ["Ali"]

    def test_returns_empty_list_when_no_entities(self):
        import main
        from fastapi.testclient import TestClient

        self._setup_ms([])

        with TestClient(main.app) as client:
            resp = client.get("/entities")

        assert resp.status_code == 200
        assert resp.json() == []

    def test_type_filter_param_accepted(self):
        import main
        from fastapi.testclient import TestClient

        self._setup_ms([])

        with TestClient(main.app) as client:
            resp = client.get("/entities?type=Person")

        assert resp.status_code == 200

    def test_pagination_params_accepted(self):
        import main
        from fastapi.testclient import TestClient

        self._setup_ms([])

        with TestClient(main.app) as client:
            resp = client.get("/entities?limit=5&offset=10")

        assert resp.status_code == 200

    def test_invalid_limit_returns_422(self):
        import main
        from fastapi.testclient import TestClient

        with TestClient(main.app) as client:
            resp = client.get("/entities?limit=0")

        assert resp.status_code == 422


def test_personal_entity_point_payload_and_id():
    point_id, embed_text, payload = personal_entity_point(
        entity_id="e1",
        point_name="Alex",
        name="Alex",
        entity_type="PERSON",
        aliases=["Al"],
        context_tags=["a", "b"],
        user_id="u",
    )
    assert point_id == str(uuid.uuid5(uuid.NAMESPACE_URL, "entity::u::alex"))
    assert embed_text == "Alex (PERSON): a, b"
    assert set(payload) == {
        "entity_id",
        "name",
        "entity_type",
        "aliases",
        "context_tags",
        "user_id",
        "scope",
    }
    assert payload["scope"] == "personal"


def test_personal_entity_point_name_vs_point_name():
    point_id, embed_text, payload = personal_entity_point(
        entity_id="e1",
        point_name="Meier",
        name="Dr. Meier",
        entity_type="PERSON",
        aliases=[],
        context_tags=[],
        user_id="u",
    )
    assert point_id == str(uuid.uuid5(uuid.NAMESPACE_URL, "entity::u::meier"))
    assert embed_text == "Dr. Meier (PERSON)"
    assert payload["name"] == "Dr. Meier"


class TestAliasKeptOnMatch:
    def teardown_method(self):
        _config._instances.clear()

    @patch("services.entities.hooks.fire_background")
    def test_lowercase_alias_survives_the_mention_that_matched_it(self, mock_fire):
        """A renamed entry keeps its old (lowercase) name as an alias; the next
        mention under that name must not delete it, or the one after creates a
        second entry (LUM-161 review)."""
        existing = {
            "entity_id": str(uuid.uuid4()),
            "name": "Alexander",
            "entity_type": "PERSON",
            "aliases": ["alex"],
            "context_tags": ["a", "b"],
            "mention_count": 2,
        }
        ms = TrackingMetadataStore(existing_entity=existing)
        _config._instances.update(
            {"metadata_store": ms, "vector_store": MockVectorStore(), "embedder": MockEmbedder()}
        )
        entity = ExtractedEntity(name="alex", entity_type="PERSON", context_tags=["a", "b"])

        store_entities([entity], evidence_id="d", evidence_type="DOCUMENT", user_id="u")

        update_params = next(p for q, p in ms.executed if "UPDATE entities" in q)
        assert update_params[0] == ["alex"]


# ---------------------------------------------------------------------------
# LUM-994 — an entity is counted once per evidence
# ---------------------------------------------------------------------------


class TestMentionCountedOncePerEvidence:
    """A re-summary of a growing chat and a re-read of an unchanged document store
    the same entity for the same evidence again. Neither may add a mention."""

    def teardown_method(self):
        _config._instances.clear()

    def _existing(self, **kw):
        row = {
            "entity_id": str(uuid.uuid4()),
            "name": "Ana",
            "entity_type": "PERSON",
            "aliases": [],
            "context_tags": ["a", "b"],
            "mention_count": 1,
            "is_staged": False,
        }
        row.update(kw)
        return row

    def _run(self, ms, evidence_id="ev-1", evidence_type="SESSION"):
        _config._instances.update(
            {"metadata_store": ms, "vector_store": MockVectorStore(), "embedder": MockEmbedder()}
        )
        entity = ExtractedEntity(name="Ana", entity_type="PERSON", context_tags=["a", "b"])
        with patch("services.entities.hooks.fire_background"):
            store_entities(
                [entity], evidence_id=evidence_id, evidence_type=evidence_type, user_id="u"
            )

    def test_entity_mention_counted_once_per_evidence(self):
        row = self._existing()
        # first time this evidence is seen: counted
        ms = TrackingMetadataStore(existing_entity=row)
        self._run(ms)
        assert any("mention_count = mention_count + 1" in q for q, _ in ms.executed)
        # the same evidence again: the lookup finds the entity already related to it
        again = TrackingMetadataStore(existing_entity=row, already_recorded=row)
        self._run(again)
        assert not any("mention_count" in q for q, _ in again.executed)
        assert not any("INSERT INTO entity_relations" in q for q, _ in again.executed)

    def test_relation_that_was_not_inserted_does_not_count(self):
        """The relation row is the record: ``ON CONFLICT DO NOTHING`` returning no
        row (a racing writer got there first) means no +1."""
        ms = TrackingMetadataStore(existing_entity=self._existing())
        ms.relation_inserted = False
        self._run(ms)
        assert not any("mention_count" in q for q, _ in ms.executed)

    def test_entity_not_promoted_by_resummary(self, monkeypatch):
        monkeypatch.setenv("ENTITY_PROMOTE_ON_MENTION_COUNT", "3")
        staged = self._existing(is_staged=True, mention_count=2)
        for _ in range(3):
            ms = TrackingMetadataStore(existing_entity=staged, already_recorded=staged)
            self._run(ms)
            assert not any("is_staged = FALSE" in q for q, _ in ms.executed)

    def test_ambiguous_repeat_creates_no_duplicate(self):
        """Ambiguous match stored a second time for one evidence → no new entity, no
        review_queue row (the first store already made them)."""
        first = self._existing(context_tags=["x", "y"])
        ms = TrackingMetadataStore(existing_entity=first)
        ms._existing["context_tags"] = ["a", "z"]  # one overlapping tag → ambiguous
        self._run(ms)
        assert sum("INSERT INTO entities" in q for q, _ in ms.executed) == 1
        assert sum("INSERT INTO review_queue" in q for q, _ in ms.executed) == 1
        # the repeat: the fresh row from the first store is the one related to ev-1
        again = TrackingMetadataStore(existing_entity=first, already_recorded=first)
        self._run(again)
        assert not any("INSERT INTO entities" in q for q, _ in again.executed)
        assert not any("INSERT INTO review_queue" in q for q, _ in again.executed)

    def test_document_reingest_does_not_inflate_counts(self):
        row = self._existing()
        ms = TrackingMetadataStore(existing_entity=row, already_recorded=row)
        self._run(ms, evidence_id="/docs/a.pdf", evidence_type="DOCUMENT")
        assert not any("mention_count" in q for q, _ in ms.executed)

    def test_entity_evidence_match_wins(self):
        """Two entities share the name; the one already related to this evidence is
        the one stored against, whatever the name lookup would have picked."""
        first = self._existing(entity_id="eid-first")
        second = self._existing(entity_id="eid-second", context_tags=["a", "b"])
        ms = TrackingMetadataStore(existing_entity=first, already_recorded=second)
        self._run(ms)
        updates = [p for q, p in ms.executed if q.startswith("UPDATE entities")]
        assert updates and updates[0][-1] == "eid-second"
        assert not any("mention_count" in q for q, _ in ms.executed)
        # a new evidence follows resolve_entity as before: the name lookup's row, counted
        fresh = TrackingMetadataStore(existing_entity=first)
        self._run(fresh, evidence_id="ev-2")
        counted = [p for q, p in fresh.executed if "mention_count = mention_count + 1" in q]
        assert counted and counted[0][-1] == "eid-first"


# ---------------------------------------------------------------------------
# LUM-977 step 4: strict extraction, raise_on_error, NOTE evidence
# ---------------------------------------------------------------------------


def _strict_cases():
    """(what the model does, reply is a failure) — as the real adapters behave."""
    return [
        ([ConnectionError("down")], "raises"),
        ([_llm_response("not a list"), _llm_response("still not")], "unparseable twice"),
        ([LLMResponse(text='[{"name": "Bo', stop_reason="length")], "truncated"),
        ([_llm_response('[{"nope": 1}]')], "items, none usable"),
    ]


@pytest.mark.parametrize(("replies", "case"), _strict_cases())
def test_extract_entities_strict_raises_where_non_strict_returns_nothing(replies, case):
    from services.entities import EntityExtractionFailed

    with patch("services.entities.config.get_llm_provider") as get_llm:
        get_llm.return_value.chat.side_effect = list(replies)
        assert extract_entities("Bob led the team.") == [], case
        get_llm.return_value.chat.side_effect = list(replies)
        with pytest.raises(EntityExtractionFailed) as exc:
            extract_entities("Bob led the team.", strict=True)
    assert "Bob" not in str(exc.value) and exc.value.__cause__ is None


@pytest.mark.parametrize(
    ("reply", "names"),
    [("[]", []), ('[{"name": "Bob", "entity_type": "PERSON"}, {"name": ]', ["Bob"])],
)
def test_extract_entities_strict_returns_a_real_answer(reply, names):
    with patch("services.entities.config.get_llm_provider") as get_llm:
        get_llm.return_value.chat.return_value = _llm_response(reply)
        assert [e.name for e in extract_entities("text", strict=True)] == names


def test_extract_entities_strict_unavailable_without_a_model():
    from services.entities import EntityExtractionUnavailable

    with patch("services.entities.entity_extraction_model", return_value=None):
        assert extract_entities("text") == []
        with pytest.raises(EntityExtractionUnavailable):
            extract_entities("text", strict=True)


@pytest.mark.parametrize("where", ["resolve", "provider"])
@pytest.mark.parametrize("error", ["ConnectorNotConfigured", "CredentialUnavailable"])
def test_extract_entities_strict_credential_problem_is_unavailable(where, error):
    from services.entities import EntityExtractionUnavailable

    from services import connector_credentials

    exc = getattr(connector_credentials, error)("no key")
    target = {
        "resolve": "services.privacy_mode.resolve_job_model",
        "provider": "services.entities.config.get_llm_provider",
    }[where]
    with patch(target, side_effect=exc):
        assert extract_entities("text") == []
        with pytest.raises(EntityExtractionUnavailable):
            extract_entities("text", strict=True)


def _wire_store(ms):
    _config._instances["metadata_store"] = ms
    _config._instances["embedder"] = MockEmbedder()
    _config._instances["vector_store"] = MockVectorStore()


def test_run_learn_relation_type_note():
    ms = TrackingMetadataStore()
    _wire_store(ms)
    store_entities(
        [ExtractedEntity(name="Ada Lovelace", entity_type="PERSON")],
        evidence_id="11111111-2222-3333-4444-555555555555",
        evidence_type="NOTE",
        user_id="alice",
    )
    (params,) = [p for q, p in ms.executed if q.lstrip().startswith("INSERT INTO entity_relations")]
    assert params[1:3] == ("MENTIONED_IN_NOTE", "NOTE")


def test_store_entities_raise_on_error_names_no_entry():
    from services.entities import EntityStoreFailed

    class _Broken(TrackingMetadataStore):
        def execute(self, query, params=None):
            if "INSERT INTO entities" in query:
                raise RuntimeError("Key (name)=(Ada Lovelace) already exists")
            super().execute(query, params)

    _wire_store(_Broken())
    found = [ExtractedEntity(name="Ada Lovelace", entity_type="PERSON")]
    kw = {"evidence_id": "n1", "evidence_type": "NOTE", "user_id": "alice"}
    assert store_entities(list(found), **kw) == []  # the default: skipped
    with pytest.raises(EntityStoreFailed) as exc:
        store_entities(list(found), raise_on_error=True, **kw)
    assert "Ada" not in str(exc.value) and exc.value.__cause__ is None
