# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Entity extraction, resolution, and storage.

Future entity-summary writers (LUM-108 write-back, LUM-109 consolidation) must
use ``services.entity_write_guard`` for OCC commits — never bare
``UPDATE entities SET summary=…`` without ``WHERE version=``.

Extracts structured entities from session/document text using the local LLM,
resolves them against existing entities using name + context_tag overlap,
persists to Postgres (entities + entity_relations + review_queue tables) and
Qdrant (entities collection), and fires Event.ENTITY_CREATED hooks.

Resolution rules:
  overlap >= 2 context_tags  → merge (append aliases, increment mention_count)
  overlap == 1 context_tag   → ambiguous (log to review_queue, create separate)
  overlap == 0 context_tags  → create separate entity

Entity names are preserved in the original language of the source text.
"""

import logging
import os
import uuid
from typing import Optional

import hooks
from auth import UserContext
from events import Event
from models.entities import ExtractedEntity
from services.llm_json import parse_json_list
from services.llm_json import salvage_json_array_items
from visibility import not_hidden_sql
from visibility import visible_filter

import config
from services import entity_constraints
from services import entity_name_rules
from services import entity_quality
from services import llm_truncation
from services import task_models

_log = logging.getLogger(__name__)


def resolve_relation_source_id(entity_row: dict) -> str:
    """Return the personal source `entity_id` for an entity row.

    For shared/system projection rows, ``entity_relations`` always live on
    the original personal source — readers must follow ``published_from``
    back to that source before querying relations. For personal rows
    (no projection), ``published_from`` is ``NULL`` and the row's own
    ``entity_id`` is the answer. See plan §2.4 rule 9 + the
    cross-user-invisibility scenario in §2.15.
    """
    pf = entity_row.get("published_from")
    return pf if pf else entity_row["entity_id"]


# Sampling temperature for extraction (LUM-1063). With none sent, Ollama 0.20.3's /v1 ran
# at 1.0 and about 40% of llama3.2:3b replies on the release-smoke document were not a JSON
# array. Not 0: the retry below would get the same broken reply again. Safe to send because
# the task is local_only (task_models.py); some cloud reasoning models reject any
# non-default temperature with HTTP 400 (pinned by test_entity_extraction_stays_local_only).
# Measured in an extraction-temperature benchmark (LUM-1063).
_EXTRACT_TEMPERATURE = 0.2

_EXTRACT_PROMPT = """\
Extract all named entities from the text below. For each entity, identify:
- name: the exact name as it appears in the text (do NOT translate — preserve the original language)
- entity_type: one of PERSON, ORG, PROJECT, CONCEPT
- aliases: alternative names for this entity found in the text (empty list if none)
- context_tags: 2-5 short lowercase tags for domain/topic (e.g. ["finance", "engineering"])

Return a JSON array of objects with keys: name, entity_type, aliases, context_tags.
If no entities are found, return an empty array [].

Example output:
[
  {"name": "Ada Lovelace", "entity_type": "PERSON",
   "aliases": ["Ada"], "context_tags": ["computing", "mathematics"]},
  {"name": "Bundesamt für Statistik", "entity_type": "ORG",
   "aliases": ["BFS"], "context_tags": ["government", "statistics"]}
]

Text to analyse:
"""


class EntityExtractionFailed(RuntimeError):
    """Strict extraction: the model call, the reply or its parsing failed.

    Messages are fixed strings: they reach the batch queue's ``error`` column and
    logs, so they never carry source text.
    """


class EntityExtractionUnavailable(RuntimeError):
    """Strict extraction: no model resolves for this member (a setup problem)."""


class EntityStoreFailed(RuntimeError):
    """``store_entities(raise_on_error=True)``: an entry could not be stored.

    The message names the error type only, never the entry (LUM-966).
    """


def entity_extraction_model(user_id: str | None) -> str | None:
    """The model a member's entity extraction would run on, or ``None``.

    ``None`` means none resolves: none configured, privacy mode blocks the task's
    model, or its credential is missing or unusable.
    """
    from services.connector_credentials import ConnectorNotConfigured
    from services.connector_credentials import CredentialUnavailable
    from services.privacy_mode import resolve_job_model

    try:
        return resolve_job_model(
            task_models.resolve_task_model("entity_extraction", user_id=user_id), user_id
        )
    except (ConnectorNotConfigured, CredentialUnavailable) as exc:
        _log.warning("entity_extraction_model: no usable credential (user=%s): %s", user_id, exc)
        return None


def extract_entities(
    session_text: str, *, user_id: str | None = None, strict: bool = False
) -> list[ExtractedEntity]:
    """Call the local model to extract named entities from session text.

    Returns a list of ExtractedEntity objects. Returns an empty list on
    any LLM or parse failure (never raises — caller continues without entities).

    ``strict=True`` is for a caller that **removes** links the result does not
    name: "found nothing" and "failed" must not look alike there. It raises
    :class:`EntityExtractionUnavailable` when no model resolves and
    :class:`EntityExtractionFailed` on a model, parse or truncation failure, and
    returns ``[]`` only for a real empty answer.

    Plan llm_provider_keys_per_user_migration Pass 2.10: ``user_id`` is
    threaded into ``get_llm_provider`` so a future switch to a cloud model
    resolves the key per-user.

    The model comes from the ``entity_extraction`` task (``services/task_models.py``;
    the code default is ``llama``). Listed models must be on-box: email attachment
    text reaches this task (``ingest.ingest_email_attachment``), so the resolver
    skips any off-box entry.
    """
    if not session_text or not session_text.strip():
        return []

    from services.connector_credentials import ConnectorNotConfigured
    from services.connector_credentials import CredentialUnavailable

    job_model = entity_extraction_model(user_id)
    if not job_model:
        if strict:
            raise EntityExtractionUnavailable("entity extraction: no model resolves")
        return []
    try:
        provider = config.get_llm_provider(job_model, user_id=user_id)
    except ConnectorNotConfigured as exc:
        _log.warning(
            "extract_entities: missing per-user credential (user=%s): %s",
            user_id,
            exc,
        )
        if strict:
            raise EntityExtractionUnavailable("entity extraction: no credential") from None
        return []
    except CredentialUnavailable as exc:
        _log.warning(
            "extract_entities: stored credential unusable (user=%s): %s",
            user_id,
            exc,
        )
        if strict:
            raise EntityExtractionUnavailable("entity extraction: unusable credential") from None
        return []
    try:
        data = None
        for attempt in range(2):
            response = provider.chat(
                messages=[{"role": "user", "content": _EXTRACT_PROMPT + session_text}],
                system=(
                    "You are a precise entity extractor. "
                    "Respond only with a valid JSON array. "
                    "Never translate entity names — preserve the original language."
                ),
                max_tokens=1024,
                temperature=_EXTRACT_TEMPERATURE,
            )
            # A cut-off answer is not retried: the same max_tokens would cut it again.
            response = llm_truncation.require_complete(response, task="entity_extraction")
            data = parse_json_list(response.text)
            if data is not None:
                break
            # One broken item used to cost every entity in the reply, and the retry
            # often slipped too: about 1 document in 4 got none on llama3.2:3b
            # (0.16.0 release smoke, GRAPH-ENTITIES). Keep the items that parse.
            salvaged = salvage_json_array_items(response.text)
            if salvaged:
                _log.info(
                    "Entity extraction: reply was not a JSON array; kept %d well-formed item(s)",
                    len(salvaged),
                )
                data = salvaged
                break
            _log.warning(
                "Entity extraction: reply was not a JSON array (attempt %d of 2)", attempt + 1
            )
        if data is not None:
            entities = [e for e in (_clean_extracted_item(item) for item in data) if e is not None]
            if len(entities) < len(data):
                _log.info(
                    "Entity extraction: dropped %d unusable item(s)", len(data) - len(entities)
                )

    except Exception as exc:
        # Strict callers' text is private to one member: the error type only.
        _log.warning("Entity extraction failed: %s", type(exc).__name__ if strict else exc)
        if strict:
            raise EntityExtractionFailed("entity extraction: model call failed") from None
        return []

    # A reply with items and not one usable entity is a broken reply, not "nothing".
    if data is None or (strict and data and not entities):
        if strict:
            raise EntityExtractionFailed("entity extraction: reply was not usable")
        return []
    _log.info("Extracted %d entities from session text", len(entities))
    return entities


# Words a model writes where it means "nothing" (seen in the wild: "aliases": ["null"]).
_EMPTY_WORDS = frozenset({"", "null", "none", "n/a", "na", "-", "[]"})
_TYPE_SYNONYMS = {
    "ORGANIZATION": "ORG",
    "ORGANISATION": "ORG",
    "COMPANY": "ORG",
    "PEOPLE": "PERSON",
}


def _clean_strings(value) -> list[str]:
    """A list of non-empty strings from whatever the model put there."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for v in value:
        if not isinstance(v, str):
            continue
        v = v.strip()
        if v.lower() in _EMPTY_WORDS or v in out:
            continue
        out.append(v)
    return out


def _clean_extracted_item(item) -> ExtractedEntity | None:
    """One extracted entity, or ``None`` if the item is unusable.

    Small local models send ``"aliases": null``, ``[""]``, ``["null"]`` or a bare
    string. Before this, one such item raised a validation error that discarded
    the whole reply, so most documents got no entities at all.
    """
    if not isinstance(item, dict):
        return None
    name = item.get("name")
    if not isinstance(name, str) or name.strip().lower() in _EMPTY_WORDS:
        return None
    name = name.strip()
    raw_type = item.get("entity_type")
    entity_type = (
        raw_type.strip().upper() if isinstance(raw_type, str) and raw_type.strip() else "CONCEPT"
    )
    entity_type = _TYPE_SYNONYMS.get(entity_type, entity_type)
    aliases = [a for a in _clean_strings(item.get("aliases")) if a != name]
    try:
        return ExtractedEntity(
            name=name,
            entity_type=entity_type,
            aliases=aliases,
            context_tags=_clean_strings(item.get("context_tags")),
        )
    except ValueError as exc:  # pydantic ValidationError is a ValueError
        _log.debug("Skipping malformed entity item %r: %s", item, exc)
        return None


def resolve_entity(entity: ExtractedEntity, existing: dict | None) -> str:
    """Determine how to handle an incoming entity against an existing DB candidate.

    Args:
        entity:   Newly extracted entity.
        existing: DB row dict with at least a ``context_tags`` list, or None.

    Returns:
        ``'merge'``     — overlap >= 2 context_tags → merge into existing.
        ``'new'``       — no existing candidate, or overlap == 0 → insert new entity.
        ``'ambiguous'`` — overlap == 1 → log to review_queue, insert as separate entity.
    """
    if existing is None:
        return "new"

    existing_tags = set(existing.get("context_tags") or [])
    incoming_tags = set(entity.context_tags or [])
    overlap = len(existing_tags & incoming_tags)

    if overlap >= 2:
        return "merge"
    if overlap == 0:
        return "new"
    return "ambiguous"  # overlap == 1


def store_entities(
    entities: list[ExtractedEntity],
    evidence_id: str,
    evidence_type: str,
    user_id: str = "default",
    *,
    skip_quality_gate: bool = False,
    raise_on_error: bool = False,
) -> list[str]:
    """Persist extracted entities to Postgres + Qdrant and fire hooks.

    For each entity, resolve_entity() decides whether to merge, create new,
    or log as ambiguous. Ambiguous matches are written to review_queue AND
    stored as a separate entity. MENTIONED_IN_SESSION / MENTIONED_IN_DOCUMENT
    / MENTIONED_IN_MEMORY / MENTIONED_IN_NOTE relations are always recorded
    regardless of resolution outcome. NOTE evidence ids are ``captures.id``.

    ``skip_quality_gate`` (LUM-291): when True, the LLM-extraction quality gate
    (``score_and_filter_entities``) is bypassed and each entity is given
    ``extraction_quality = 1.0``. This is for *explicit, user-asserted* entities
    (the MCP ``add_entity`` / ``add_relation`` tools) which must never be
    silently discarded. Default False keeps every existing caller's behaviour.

    Name rules (LUM-967): on the extraction path (``skip_quality_gate=False``)
    the member's kind corrections are applied first, before the quality gate
    (``services.entity_name_rules``), so a re-read cannot bring a corrected kind
    back. Explicit kinds (``skip_quality_gate=True``, the MCP tools) win and are
    not rewritten.

    Name rules (LUM-966): the same call drops every entity whose name the member
    deleted at that kind (a "block"), before the quality gate, so a blocked name
    never reaches ``review_queue``. If the rules cannot be read,
    :class:`services.entity_name_rules.NameRulesUnavailable` propagates and nothing
    is written (fail closed): callers retry or re-queue.

    Returns the list of resolved entity_id UUIDs (one per entity, in order).
    Failed entities are skipped and excluded from the returned list, unless
    ``raise_on_error`` is True: then the first one raises
    :class:`EntityStoreFailed` (for a caller that removes links the returned list
    does not name). Quality-gate and name-rule skips never raise.
    """
    if not entities:
        return []

    if not skip_quality_gate:
        entities = entity_name_rules.apply_name_rules(entities, user_id)

    if skip_quality_gate:
        for entity in entities:
            if entity.extraction_quality is None:
                entity.extraction_quality = 1.0
    else:
        entities, discarded_count = entity_quality.score_and_filter_entities(entities, user_id)
        if discarded_count > 0:
            _log.debug(
                "Entity quality gate discarded %d low-quality entities for user=%s",
                discarded_count,
                user_id,
            )

    if not entities:
        return []

    ms = config.get_metadata_store()
    embedder = config.get_embedder()
    vs = config.get_vector_store()

    entity_ids: list[str] = []
    for entity in entities:
        try:
            entity_id = _upsert_entity(
                entity, evidence_id, evidence_type, user_id, ms, embedder, vs
            )
            entity_ids.append(entity_id)
        except Exception as exc:
            # No name in the log (LUM-966): an entity that failed may be a name the
            # member just deleted, and a log line must not carry it.
            _log.error(
                "Failed to store entity (%s): %s",
                entity.entity_type,
                type(exc).__name__,
            )
            if raise_on_error:
                raise EntityStoreFailed(f"entity store failed: {type(exc).__name__}") from None

    if entity_ids:
        new_violations = entity_constraints.run_batch_constraints(entity_ids, user_id)
        if new_violations > 0:
            _log.debug(
                "Constraint validation: %d new violation(s) for user=%s",
                new_violations,
                user_id,
            )

    return entity_ids


def personal_entity_point(
    *,
    entity_id: str,
    point_name: str,
    name: str,
    entity_type: str,
    aliases: list[str],
    context_tags: list[str],
    user_id: str,
) -> tuple[str, str, dict]:
    """Build the personal ``entities`` Qdrant point: ``(point_id, embed_text, payload)``.

    The single builder of personal ``entities`` points (extraction, rename,
    merge Phase B). ``point_name`` only seeds the point id (one point per
    surface form); ``name`` is what the payload and the embed text carry, so an
    alias-matched mention embeds and returns the entry's canonical name
    (LUM-161).
    """
    point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"entity::{user_id}::{point_name.lower()}"))
    embed_text = f"{name} ({entity_type})"
    if context_tags:
        embed_text += f": {', '.join(context_tags)}"
    payload = {
        "entity_id": entity_id,
        "name": name,
        "entity_type": entity_type,
        "aliases": aliases,
        "context_tags": context_tags,
        "user_id": user_id,
        "scope": "personal",
    }
    return point_id, embed_text, payload


def _insert_new_entity(entity: ExtractedEntity, user_id: str, ms) -> str:
    """Insert a brand-new entity row and return its UUID.

    Always writes ``scope='personal'``. The publish path
    (``services/projection.py``) creates the shared/system projection rows
    with ``published_from`` set; the personal source is never mutated.
    """
    entity_id = str(uuid.uuid4())
    aliases_clean = [a for a in entity.aliases if a.lower() != entity.name.lower()]
    is_staged = bool(entity.is_staged) if entity.is_staged is not None else False
    ms.execute(
        "INSERT INTO entities "
        "(entity_id, name, entity_type, aliases, context_tags, mention_count, user_id, "
        " extraction_quality, is_staged, scope) "
        "VALUES (%s, %s, %s, %s, %s, 1, %s, %s, %s, 'personal')",
        (
            entity_id,
            entity.name,
            entity.entity_type,
            aliases_clean,
            entity.context_tags,
            user_id,
            entity.extraction_quality,
            is_staged,
        ),
    )
    _log.debug(
        "Inserted entity %r (id=%s, type=%s, quality=%.3f, staged=%s)",
        entity.name,
        entity_id,
        entity.entity_type,
        entity.extraction_quality or 0.0,
        is_staged,
    )
    return entity_id


_RELATION_INSERT_SQL = (
    "INSERT INTO entity_relations "
    "(source_id, relation_type, evidence_type, evidence_id, user_id) "
    "VALUES (%s, %s, %s, %s, %s) "
    "ON CONFLICT (source_id, evidence_id, relation_type, user_id) DO NOTHING"
)


def _upsert_entity(
    entity: ExtractedEntity,
    evidence_id: str,
    evidence_type: str,
    user_id: str,
    ms,
    embedder,
    vs,
) -> str:
    """Resolve, store, relate, embed and hook a single entity. Returns entity_id."""
    # SCOPE-EXEMPT: personal-scope precheck for write-side merge target.
    # Merging targets the user's own personal source of truth; we deliberately
    # do NOT consider other users' personal rows or any shared/system
    # projection rows when looking for an existing match, because (a)
    # cross-user merge would leak attribution and (b) projection rows have
    # `published_from != NULL` and are derived data — never write targets.
    # The query is narrowed with `AND scope = 'personal'` per plan §2.11.
    existing = ms.fetch_one(
        "SELECT entity_id, name, entity_type, aliases, context_tags, mention_count, is_staged "
        "FROM entities "
        # SCOPE-EXEMPT: write-side merge target lookup (see comment above).
        "WHERE user_id = %s AND scope = 'personal' AND published_from IS NULL "
        "  AND ("
        "  lower(name) = lower(%s) "
        "  OR lower(%s) = ANY(SELECT lower(a) FROM unnest(aliases) a)"
        ")",
        (user_id, entity.name, entity.name),
    )

    relation_type = {
        "SESSION": "MENTIONED_IN_SESSION",
        "MEMORY": "MENTIONED_IN_MEMORY",  # LUM-291 — MCP-originated provenance
        "NOTE": "MENTIONED_IN_NOTE",  # "Learn from this note"; evidence_id = captures.id
    }.get(evidence_type, "MENTIONED_IN_DOCUMENT")

    # LUM-994 — once per evidence. A re-summary of a growing chat and a re-read of
    # an unchanged document store the same entity for the same evidence again; the
    # entity this evidence was already counted against wins over whatever
    # ``resolve_entity`` would pick (another same-named row would count the evidence
    # twice). ``ORDER BY entity_id`` keeps the pick deterministic.
    # SCOPE-EXEMPT: write-side lookup narrowed to the caller's own personal rows.
    already = ms.fetch_one(
        "SELECT e.entity_id, e.name, e.entity_type, e.aliases, e.context_tags, "
        "       e.mention_count, e.is_staged "
        "FROM entities e "
        "WHERE e.user_id = %s AND e.scope = 'personal' AND e.published_from IS NULL "
        "  AND ("
        "  lower(e.name) = lower(%s) "
        "  OR lower(%s) = ANY(SELECT lower(a) FROM unnest(e.aliases) a)"
        ") "
        "  AND EXISTS (SELECT 1 FROM entity_relations r "
        "              WHERE r.source_id = e.entity_id AND r.evidence_id = %s "
        "                AND r.relation_type = %s AND r.user_id = %s) "
        "ORDER BY e.entity_id LIMIT 1",
        (user_id, entity.name, entity.name, evidence_id, relation_type, user_id),
    )
    if already is not None:
        existing = already
        decision = "recorded"
    else:
        decision = resolve_entity(entity, existing)

    # What the Qdrant point and ENTITY_CREATED carry. New / ambiguous entries:
    # the incoming mention. Merge: the entry's canonical name and stored type,
    # so a mention under another surface form never renames the graph node or
    # the search point back to that form (LUM-161, Decisions 10-11).
    out_name = entity.name
    out_type = entity.entity_type
    out_aliases = entity.aliases
    out_tags = entity.context_tags

    if decision == "recorded" and existing:
        # Already counted for this evidence: merge aliases and tags only. No
        # mention_count change, no promotion, no new row, no review_queue row.
        entity_id = existing["entity_id"]
        merged_aliases = [
            a
            for a in list({*(existing["aliases"] or []), *entity.aliases})
            if a.lower() != existing["name"].lower()
        ]
        merged_tags = list({*(existing["context_tags"] or []), *entity.context_tags})
        out_name = existing["name"]
        out_type = existing.get("entity_type") or entity.entity_type
        out_aliases = merged_aliases
        out_tags = merged_tags
        ms.execute(
            "UPDATE entities SET aliases = %s, context_tags = %s, updated_at = NOW() "
            "WHERE entity_id = %s",
            (merged_aliases, merged_tags, entity_id),
        )
        _log.debug("Entity %r already recorded for this evidence (id=%s)", entity.name, entity_id)

    elif decision == "merge" and existing:
        entity_id = existing["entity_id"]
        # NOTE (LUM-161): the alias array below is computed from an unlocked
        # read, so a rename committed in between can lose its kept old name (and
        # the event can carry the pre-rename name); and `_insert_new_entity`
        # takes no lock, so an extraction creating "Foo" while the member renames
        # another entry to "Foo" can leave two entries named "Foo" (the member
        # merges them with LUM-965). Considered, not filed (LUM-161).
        # Keep every alias, including the one this mention matched by: dropping it
        # would make the next mention of that surface form create a second entry
        # (LUM-161 review: the old `- {entity.name.lower()}` deleted a lowercase
        # alias as soon as it matched). The canonical name is filtered below.
        merged_aliases = list({*existing["aliases"], *entity.aliases})
        # Re-add any alias that is NOT the canonical name (case-insensitive check)
        merged_aliases = [a for a in merged_aliases if a.lower() != existing["name"].lower()]
        merged_tags = list({*existing["context_tags"], *entity.context_tags})
        out_name = existing["name"]
        out_type = existing.get("entity_type") or entity.entity_type
        out_aliases = merged_aliases
        out_tags = merged_tags

        promote_on_count = int(os.environ.get("ENTITY_PROMOTE_ON_MENTION_COUNT", "3"))
        upper_threshold = float(os.environ.get("ENTITY_QUALITY_UPPER", "0.60"))
        existing_is_staged = existing.get("is_staged", False)
        new_mention_count = existing["mention_count"] + 1

        should_promote = existing_is_staged and (
            (entity.extraction_quality is not None and entity.extraction_quality > upper_threshold)
            or new_mention_count >= promote_on_count
        )

        # LUM-994 — the relation row is the "counted for this evidence" record: the
        # +1 and any promotion run only when this insert really added it.
        relation_row = ms.fetch_one(
            _RELATION_INSERT_SQL + " RETURNING source_id",
            (entity_id, relation_type, evidence_type, evidence_id, user_id),
        )
        relation_inserted = relation_row is not None

        if not relation_inserted:
            ms.execute(
                "UPDATE entities SET aliases = %s, context_tags = %s, updated_at = NOW() "
                "WHERE entity_id = %s",
                (merged_aliases, merged_tags, entity_id),
            )
        elif should_promote:
            ms.execute(
                "UPDATE entities "
                "SET mention_count = mention_count + 1, "
                "    aliases = %s, "
                "    context_tags = %s, "
                "    is_staged = FALSE, "
                "    graph_projected_at = NULL, "
                "    updated_at = NOW() "
                "WHERE entity_id = %s",
                (merged_aliases, merged_tags, entity_id),
            )
            # LUM-599: edges to a staged entity missed on every reconcile pass
            # (no node yet); the promotion gives them a fresh retry budget.
            from services.entity_edges import reset_edge_reconcile_attempts_for_entity

            reset_edge_reconcile_attempts_for_entity(entity_id, user_id=user_id, ms=ms)
            _log.debug(
                "Merged entity %r into existing %r (id=%s, +1 mention) — promoted from staged",
                entity.name,
                existing["name"],
                entity_id,
            )
        else:
            ms.execute(
                "UPDATE entities "
                "SET mention_count = mention_count + 1, "
                "    aliases = %s, "
                "    context_tags = %s, "
                "    updated_at = NOW() "
                "WHERE entity_id = %s",
                (merged_aliases, merged_tags, entity_id),
            )
            _log.debug(
                "Merged entity %r into existing %r (id=%s, +1 mention)",
                entity.name,
                existing["name"],
                entity_id,
            )

    elif decision == "ambiguous" and existing:
        _log.info(
            "Ambiguous entity match: %r vs existing %r (1 tag overlap) — logging to review_queue",
            entity.name,
            existing["name"],
        )
        entity_id = _insert_new_entity(entity, user_id, ms)
        reason = (
            f"Name match with only 1 context_tag overlap: '{existing['name']}' vs '{entity.name}'"
        )
        ms.execute(
            "INSERT INTO review_queue "
            "(candidate_a_id, candidate_b_id, reason, user_id, scope) "
            "VALUES (%s, %s, %s, %s, 'personal')",
            (existing["entity_id"], entity_id, reason, user_id),
        )

    else:
        # decision == "new" — no match or zero tag overlap → fresh entity
        entity_id = _insert_new_entity(entity, user_id, ms)

    if decision not in ("merge", "recorded"):
        # new / ambiguous: the entity row is fresh, so the relation is new too. (The
        # merge branch inserted its relation above, before counting; a recorded one
        # already has it.)
        ms.execute(
            _RELATION_INSERT_SQL,
            (entity_id, relation_type, evidence_type, evidence_id, user_id),
        )

    # One point per surface form: an alias-matched mention adds a second point
    # for the same entity_id. Lookups resolve through payload entity_id; rename
    # (services/entity_edit.py) and merge collapse them. Considered, not filed
    # (LUM-161).
    point_id, embed_text, payload = personal_entity_point(
        entity_id=entity_id,
        point_name=entity.name,
        name=out_name,
        entity_type=out_type,
        aliases=out_aliases,
        context_tags=out_tags,
        user_id=user_id,
    )
    vector = embedder.embed(embed_text)
    vs.upsert(collection="entities", id=point_id, vector=vector, payload=payload)

    hooks.fire_background(
        Event.ENTITY_CREATED,
        entity_id=entity_id,
        name=out_name,
        entity_type=out_type,
        evidence_id=evidence_id,
        evidence_type=evidence_type,
        user_id=user_id,
        is_staged=bool(entity.is_staged) if entity.is_staged is not None else False,
    )
    return entity_id


# ----------------------------------------------------------------------
# What one piece of evidence contributed: shared by document re-read and purge,
# and by "Learn from this note".
# ----------------------------------------------------------------------


def prune_stale_entity_relations(
    ms,
    *,
    evidence_type: str,
    evidence_id: str,
    user_id: str,
    keep_entity_ids: list[str],
) -> list[str]:
    """Drop this evidence's relations to entries not in ``keep_entity_ids``.

    A new pass only INSERTs ``entity_relations`` rows (``ON CONFLICT DO NOTHING``),
    so without this a link the latest pass did not find would stay. Returns the
    personal ``entity_id`` values whose relations were removed.
    """
    if not evidence_id or not user_id:
        return []
    rows = ms.fetch_all(
        """
        SELECT source_id
        FROM entity_relations
        WHERE evidence_type = %s
          AND evidence_id = %s
          AND user_id = %s
          AND NOT (source_id = ANY(%s::uuid[]))
        """,
        (evidence_type, evidence_id, user_id, keep_entity_ids or []),
    )
    if not rows:
        return []
    removed = [str(r["source_id"]) for r in rows]
    ms.execute(
        """
        DELETE FROM entity_relations
        WHERE evidence_type = %s
          AND evidence_id = %s
          AND user_id = %s
          AND source_id = ANY(%s::uuid[])
        """,
        (evidence_type, evidence_id, user_id, removed),
    )
    return removed


# The evidence kinds whose orphans are collected; an unknown type is a ValueError.
_ORPHAN_EVIDENCE_TYPES = frozenset({"DOCUMENT", "NOTE"})

_NOT_TYPED_LINKED_SQL = (
    " AND NOT EXISTS ("
    "  SELECT 1 FROM entity_edges ee "
    "  WHERE ee.user_id = e.user_id"
    "  AND (ee.src_entity_id = e.entity_id::text OR ee.dst_entity_id = e.entity_id::text)"
    ")"
)


def orphan_entry_ids(
    ms,
    *,
    user_id: str,
    evidence_type: str,
    evidence_id: str,
    keep_linked: bool = False,
) -> list:
    """The member's entries whose only mention is this piece of evidence.

    Call it while the evidence's relations still exist. An entry the member shared
    themselves is never an orphan; ``keep_linked`` also keeps one that has a typed
    link (``entity_edges``).
    """
    if evidence_type not in _ORPHAN_EVIDENCE_TYPES:
        raise ValueError(f"orphan_entry_ids: unsupported evidence type {evidence_type!r}")
    # SCOPE-EXEMPT: inline entity GC targets personal entities for the deleting user.
    sql = (
        "SELECT e.entity_id FROM entities e "
        "WHERE e.user_id = %s AND e.scope = 'personal' "
        "AND e.entity_id IN ("
        "  SELECT DISTINCT er.source_id FROM entity_relations er "
        "  WHERE er.evidence_id = %s AND er.evidence_type = %s"
        "  AND er.user_id = %s"
        ") "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM entity_relations er2 "
        "  WHERE er2.source_id = e.entity_id AND er2.user_id = %s"
        "  AND NOT (er2.evidence_id = %s AND er2.evidence_type = %s)"
        ") "
        # LUM-581 / ADR-158: a direct user share (or 'multiple' with a surviving
        # direct share) must survive — the personal row is the FK parent of the
        # shared projection (ON DELETE CASCADE). Orphan GC must not delete it.
        "AND NOT EXISTS ("
        "  SELECT 1 FROM entities sh "
        "  WHERE sh.published_from = e.entity_id AND sh.scope = 'shared' "
        "  AND sh.share_origin IN ('user', 'multiple')"
        ")"
    )
    if keep_linked:
        sql += _NOT_TYPED_LINKED_SQL
    rows = ms.fetch_all(
        sql, (user_id, evidence_id, evidence_type, user_id, user_id, evidence_id, evidence_type)
    )
    return [r["entity_id"] for r in (rows or [])]


# ----------------------------------------------------------------------
# Read helpers (Area 4 — backing the MCP entity.lookup / entity.search
# tools). Thin Postgres wrappers, no business logic. They mirror the
# error-handling pattern of routes/data.py::list_entities: on any DB
# failure, log a WARNING and return the empty answer (None / []), never
# raise. Callers (MCP tools, future REST surfaces) treat empty as
# "nothing found", which is the only safe answer when the DB is down.
# ----------------------------------------------------------------------


def lookup_by_name(
    name: str,
    user_id: str = "default",
    *,
    scope_filter: Optional[str] = None,
) -> dict | None:
    """Find an entity by exact case-insensitive name match.

    Returns a serialisable dict or None when no match (or DB failure).
    Aliases are NOT searched — this is the strict-lookup path used by
    `entity.lookup`. For partial matches use `search_by_name`.

    Visibility: applies :func:`visibility.visible_filter` so the result
    can be a personal-mine, shared, or system entity. ``scope`` is
    included in the result dict so callers can render badges. The MCP
    `entity.lookup` schema requires this field (plan §6).
    """
    if not name or not name.strip():
        return None

    ms = config.get_metadata_store()
    user = UserContext(user_id=user_id)
    where_clause, where_params = visible_filter(user, scope_filter)
    hidden_clause, hidden_params = not_hidden_sql(user_id)  # LUM-966: Hide
    try:
        row = ms.fetch_one(
            "SELECT name, entity_type, mention_count, aliases, context_tags, scope "
            "FROM entities "
            f"WHERE {where_clause} AND {hidden_clause} AND lower(name) = lower(%s) "
            "LIMIT 1",
            (*where_params, *hidden_params, name.strip()),
        )
    except Exception as exc:
        _log.warning("lookup_by_name: DB query failed — %s", exc)
        return None

    if row is None:
        return None
    return {
        "name": row["name"],
        "entity_type": row["entity_type"],
        "mention_count": row["mention_count"],
        "aliases": row.get("aliases") or [],
        "context_tags": row.get("context_tags") or [],
        "scope": row.get("scope", "personal"),
    }


def search_by_name(
    query: str,
    limit: int = 10,
    user_id: str = "default",
    *,
    scope_filter: Optional[str] = None,
) -> list[dict]:
    """Find entities whose name matches `query` as a case-insensitive substring.

    Ordered by mention_count descending so the strongest signals surface
    first. Returns [] on empty/whitespace query or any DB failure.

    Visibility: applies :func:`visibility.visible_filter` (household union
    by default; ``scope_filter`` narrows). Each result row includes
    ``scope`` per plan §6.
    """
    if not query or not query.strip():
        return []

    ms = config.get_metadata_store()
    user = UserContext(user_id=user_id)
    pattern = f"%{query.strip()}%"
    where_clause, where_params = visible_filter(user, scope_filter)
    hidden_clause, hidden_params = not_hidden_sql(user_id)  # LUM-966: Hide
    try:
        rows = ms.fetch_all(
            "SELECT name, entity_type, mention_count, aliases, context_tags, scope "
            "FROM entities "
            f"WHERE {where_clause} AND {hidden_clause} AND name ILIKE %s "
            "ORDER BY mention_count DESC "
            "LIMIT %s",
            (*where_params, *hidden_params, pattern, limit),
        )
    except Exception as exc:
        _log.warning("search_by_name: DB query failed — %s", exc)
        return []

    return [
        {
            "name": r["name"],
            "entity_type": r["entity_type"],
            "mention_count": r["mention_count"],
            "aliases": r.get("aliases") or [],
            "context_tags": r.get("context_tags") or [],
            "scope": r.get("scope", "personal"),
        }
        for r in rows
    ]


def entity_ids_for_query(
    query: str,
    *,
    user_id: str,
    limit: int = 10,
    ms=None,
) -> list[str]:
    """Return ``entity_id``s seeding the recall graph leg (LUM-295).

    Matches the query — and each whitespace-split term — as a case-insensitive
    ``name`` substring, ordered by ``mention_count`` (strongest signals first).
    Unlike :func:`search_by_name` (which returns no id and applies the
    household-union ``visible_filter``), this is **personal-only**
    (``WHERE user_id = %s``): graph-seed expansion must not pull another
    household member's entities into a user's recall. Household-union seeding
    is a tracked follow-up. Returns ``[]`` on empty/whitespace query or any DB
    failure (the leg degrades; recall never fails on the graph seed).
    """
    if not query or not query.strip():
        return []

    ms = ms or config.get_metadata_store()
    terms = [query.strip(), *query.split()]
    patterns = list({f"%{t.strip()}%" for t in terms if t.strip()})
    try:
        rows = ms.fetch_all(
            # SCOPE-EXEMPT: personal-only seed read (user_id-only, no god-mode);
            # deliberately narrower than search_by_name's household union.
            "SELECT entity_id FROM entities "
            "WHERE user_id = %s AND name ILIKE ANY(%s) "
            "ORDER BY mention_count DESC "
            "LIMIT %s",
            (user_id, patterns, limit),
        )
    except Exception as exc:
        _log.warning("entity_ids_for_query: DB query failed — %s", exc)
        return []

    return [str(r["entity_id"]) for r in rows]
