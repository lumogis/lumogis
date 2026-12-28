# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""MCP memory write surface orchestrator (LUM-291).

Composes the existing entity write path with the new `memories` / `entity_edges`
writers into the three MVP write tools: ``add_memory``, ``add_entity``,
``add_relation``. Bank-aware for memories and edges; entities are user-scoped
(shared across banks) by design.

Quality-gate policy is asymmetric and deliberate:

* ``add_memory`` entities are LLM-extracted → go through the quality gate
  (``skip_quality_gate=False``) so hallucinations are filtered.
* ``add_entity`` / ``add_relation`` endpoints are explicit, user-asserted →
  ``skip_quality_gate=True`` so they are never silently discarded.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from typing import Literal

from models.entities import ExtractedEntity
from models.mcp_write import _MAX_METADATA_BYTES
from models.mcp_write import _MAX_NAME
from models.mcp_write import RELATION_TYPES
from models.mcp_write import ExtractedRelation
from models.structured_tasks import RelationReply
from services.banks import MCP_MEMORY_SOURCE
from services.entities import extract_entities
from services.entities import store_entities
from services.entity_name_rules import NameRulesUnavailable
from services.mcp_tool_runner import ToolInputError

import config
from services import entity_edges
from services import entity_name_rules
from services import entity_quality
from services import memories
from services import structured_output
from services import task_models

_log = logging.getLogger(__name__)

_EVIDENCE_TYPE = "MEMORY"
_ADD_RELATION_EVIDENCE = "mcp:add_relation:"

_EXTRACT_RELATIONS_PROMPT = (
    "Extract directed relations between the given entities from the text. "
    "Respond ONLY with a JSON array of objects "
    '{"src_name": str, "dst_name": str, "relation_type": str}. '
    "relation_type MUST be one of: " + ", ".join(sorted(RELATION_TYPES)) + ". "
    "Use only the provided entity names verbatim. Entities: "
)

# Used only while ``_RELATIONS_CONSTRAIN`` is on (LUM-975): the same task asked for as an
# object, because the grammar's top level must be one.
_EXTRACT_RELATIONS_PROMPT_ENVELOPE = (
    "Extract directed relations between the given entities from the text. "
    'Respond ONLY with a JSON object {"relations": [...]} holding objects '
    '{"src_name": str, "dst_name": str, "relation_type": str}. '
    "relation_type MUST be one of: " + ", ".join(sorted(RELATION_TYPES)) + ". "
    "Use only the provided entity names verbatim. "
    'Example: {"relations":[{"src_name":"Ada","dst_name":"Acme","relation_type":"PART_OF"}]}. '
    "Entities: "
)

# Structured-output levers (LUM-975): shipped at today's behaviour, changed only from
# recorded live numbers, with the line above replaced by ``# measured: ...``.
# unmeasured: switch on only from Pass 4 numbers
_RELATIONS_CONSTRAIN = False
# unmeasured: switch on only from Pass 4 numbers
_RELATIONS_RETRY: Literal["none", "resample", "reask"] = "none"


def default_bank() -> str:
    return os.environ.get("LUMOGIS_MCP_DEFAULT_BANK", "coding").strip() or "coding"


def _mcp_memory_metadata(metadata: dict | None) -> dict:
    merged = dict(metadata or {})
    merged["source"] = MCP_MEMORY_SOURCE
    return merged


def add_memory(
    *,
    user_id: str,
    bank: str,
    content: str,
    tags: list[str] | None = None,
    metadata: dict | None = None,
) -> dict:
    """Store a memory, extract + persist entities (gated) and relations."""
    memory_id = memories.store_memory(
        user_id=user_id,
        bank=bank,
        content=content,
        tags=tags,
        metadata=_mcp_memory_metadata(metadata),
    )

    # Entity half — LLM-extracted, so the quality gate stays ON.
    extracted = extract_entities(content, user_id=user_id)
    try:
        entity_ids = store_entities(
            extracted, evidence_id=memory_id, evidence_type=_EVIDENCE_TYPE, user_id=user_id
        )
    except NameRulesUnavailable:
        # LUM-966: the member's name rules could not be read, so entities are
        # not stored (fail closed). The memory itself IS stored, so return it
        # without an error: a client retry would duplicate it.
        _log.warning("add_memory: entities deferred: name rules unavailable")
        return {
            "memory_id": memory_id,
            "entity_ids": [],
            "relation_ids": [],
            "entities_skipped": True,
        }

    # Relation half — NEW lightweight prompt; fail-soft.
    relation_ids: list[str] = []
    relations = extract_relations(content, extracted, user_id=user_id)
    for rel in relations:
        try:
            # LLM-chosen endpoints go through the member's name rules (LUM-966);
            # the explicit add_relation tool does not (explicit wins, ADR 269).
            src_id = _resolve_or_create_entity(
                rel.src_name, user_id=user_id, evidence_id=memory_id, apply_rules=True
            )
            dst_id = _resolve_or_create_entity(
                rel.dst_name, user_id=user_id, evidence_id=memory_id, apply_rules=True
            )
            relation_ids.append(
                entity_edges.store_edge(
                    user_id=user_id,
                    bank=bank,
                    src_entity_id=src_id,
                    dst_entity_id=dst_id,
                    relation_type=rel.relation_type,
                    evidence_id=memory_id,
                )
            )
        except Exception as exc:  # noqa: BLE001 — best-effort enrichment of a stored memory.
            # Log only the relation_type (not src/dst names, which are user content).
            _log.warning("add_memory: skipping a %s relation: %s", rel.relation_type, exc)

    return {
        "memory_id": memory_id,
        "entity_ids": entity_ids,
        "relation_ids": relation_ids,
        "entities_skipped": False,
    }


def add_entity(
    *,
    user_id: str,
    bank: str,
    name: str,
    entity_type: str,
    aliases: list[str] | None = None,
    context_tags: list[str] | None = None,
) -> dict:
    """Write a single explicit entity (quality gate bypassed).

    A name or other name the member's entry already has joins that entry and
    keeps its stored kind (LUM-1007); the reply carries the stored name and kind.
    """
    entity = ExtractedEntity(
        name=name,
        entity_type=entity_type,
        aliases=aliases or [],
        context_tags=context_tags or [],
    )
    decisions: list[str] = []
    ids = store_entities(
        [entity],
        evidence_id="mcp:add_entity:" + uuid.uuid4().hex,
        evidence_type=_EVIDENCE_TYPE,
        user_id=user_id,
        skip_quality_gate=True,
        decisions=decisions,
    )
    if not ids:
        raise RuntimeError("add_entity: entity write produced no id")
    row = config.get_metadata_store().fetch_one(
        "SELECT name, entity_type FROM entities WHERE entity_id = %s AND user_id = %s",
        (ids[0], user_id),
    )
    return {
        "entity_id": ids[0],
        "entity_type": (row or {}).get("entity_type") or entity_type,
        "name": (row or {}).get("name") or entity.name,
        "joined_existing": decisions != ["new"],
    }


def add_relation(
    *,
    user_id: str,
    bank: str,
    src: str,
    dst: str,
    relation_type: str,
) -> dict:
    """Create a typed edge, resolving/creating both endpoints first.

    Stating a relation again reuses the earlier statement. One that only a memory
    states gets its own row, so it outlives that memory (LUM-1131).
    """
    evidence = _ADD_RELATION_EVIDENCE + uuid.uuid4().hex
    src_id = _resolve_or_create_entity(src, user_id=user_id, evidence_id=evidence)
    dst_id = _resolve_or_create_entity(dst, user_id=user_id, evidence_id=evidence)
    stated = entity_edges.find_stated_evidence(
        user_id=user_id,
        bank=bank,
        src_entity_id=src_id,
        dst_entity_id=dst_id,
        relation_type=relation_type,
        evidence_prefix=_ADD_RELATION_EVIDENCE,
    )
    relation_id = entity_edges.store_edge(
        user_id=user_id,
        bank=bank,
        src_entity_id=src_id,
        dst_entity_id=dst_id,
        relation_type=relation_type,
        evidence_id=stated or evidence,
    )
    return {"relation_id": relation_id, "already_existed": stated is not None}


def extract_relations(
    text: str, entities: list[ExtractedEntity], *, user_id: str | None = None
) -> list[ExtractedRelation]:
    """LLM-extract typed relations among ``entities``. Fail-soft → ``[]``."""
    if not text or not text.strip() or len(entities) < 2:
        return []
    try:
        from services.privacy_mode import resolve_job_model

        job_model = resolve_job_model(
            task_models.resolve_task_model("relation_extraction", user_id=user_id), user_id
        )
        if not job_model:
            return []
        provider = config.get_llm_provider(job_model, user_id=user_id)
        names = ", ".join(e.name for e in entities)
        name_list = [e.name for e in entities]

        def _patch(schema: dict) -> None:
            props = schema["properties"]["relations"]["items"]["properties"]
            # The enum narrows what an injected instruction can make the model name; the
            # relation_type allowlist below is still the Cypher injection control.
            longest = max((len(n) for n in name_list), default=120)
            for key in ("src_name", "dst_name"):
                structured_output.restrict_string(
                    props[key], name_list, fallback_max_length=longest
                )

        prompt = (
            _EXTRACT_RELATIONS_PROMPT_ENVELOPE
            if _RELATIONS_CONSTRAIN
            else _EXTRACT_RELATIONS_PROMPT
        )
        result = structured_output.structured_call(
            "relation_extraction",
            RelationReply,
            provider=provider,
            model=job_model,
            messages=[{"role": "user", "content": prompt + names + "\n\n" + text}],
            system=(
                "You are a precise relation extractor. Respond only with a valid JSON "
                + ("object." if _RELATIONS_CONSTRAIN else "array.")
            ),
            max_tokens=512,
            constrain=_RELATIONS_CONSTRAIN,
            schema_patch=_patch,
            retry=_RELATIONS_RETRY,
        )
        if not result.ok:
            return []
        out: list[ExtractedRelation] = []
        for item in result.value.relations:
            try:
                out.append(ExtractedRelation(**item))  # validates relation_type allowlist
            except Exception as exc:  # noqa: BLE001 — drop off-allowlist / malformed items
                _log.debug("extract_relations: dropping %r: %s", item, exc)
        return out
    except Exception as exc:  # noqa: BLE001
        _log.warning("extract_relations failed (degrading to []): %s", exc)
        return []


class EndpointBlocked(Exception):
    """An LLM-chosen relation endpoint is a name the member deleted (LUM-966) or a
    calendar word (LUM-1007).

    Carries no name: a name is user content and must not reach a log line.
    """


def _resolve_or_create_entity(
    name: str, *, user_id: str, evidence_id: str, apply_rules: bool = False
) -> str:
    """Return the user's entity id for ``name``, creating it (bypassing the
    quality gate) when absent so an edge endpoint is always real.

    ``apply_rules`` (LUM-966): run a *new* endpoint through the member's name
    rules first — a blocked name raises :class:`EndpointBlocked`, a retyped one is
    stored at the corrected kind. ``add_memory`` passes ``True`` (the endpoints
    are LLM-chosen); the explicit ``add_relation`` keeps ``False``.
    """
    name = entity_name_rules.tidy_name(name)
    ms = config.get_metadata_store()
    row = ms.fetch_one(
        "SELECT entity_id FROM entities "
        # SCOPE-EXEMPT: write-side personal-scope entity lookup (mirrors
        # entities._upsert_entity); endpoints resolve within the caller's user.
        "WHERE user_id = %s AND scope = 'personal' AND published_from IS NULL "
        "  AND lower(name) = lower(%s) LIMIT 1",
        (user_id, name),
    )
    if row and row.get("entity_id"):
        return str(row["entity_id"])
    entity = ExtractedEntity(name=name, entity_type="CONCEPT")
    if apply_rules:
        if entity_quality.is_calendar_expression(name, "CONCEPT"):
            raise EndpointBlocked("relation endpoint is a calendar word")
        kept = entity_name_rules.apply_name_rules([entity], user_id)
        if not kept:
            raise EndpointBlocked("relation endpoint is a name the member deleted")
        entity = kept[0]
    ids = store_entities(
        [entity],
        evidence_id=evidence_id,
        evidence_type=_EVIDENCE_TYPE,
        user_id=user_id,
        skip_quality_gate=True,
    )
    if not ids:
        raise RuntimeError("could not resolve or create a relation endpoint")
    return ids[0]


def forget(*, user_id: str, memory_id: str) -> dict:
    """Soft-archive a memory + its typed edges (LUM-526). Reversible; no delete.

    A relation that another memory (or ``add_relation``) also states stays active.
    """
    if memories.get_memory(memory_id, user_id=user_id) is None:
        raise ToolInputError("memory not found")
    active_edges = entity_edges.fetch_active_edges_for_memory(memory_id, user_id=user_id)
    memories.archive_memory(memory_id, user_id=user_id)
    entity_edges.archive_edges_for_memory(memory_id, user_id=user_id)
    entity_edges.purge_graph_projections_for_edges(active_edges, user_id=user_id)
    # The memory IS archived after this call (newly or already) — report True;
    # archive_memory returning False just means it was already archived.
    return {"memory_id": memory_id, "archived": True}


def update_observation(
    *,
    user_id: str,
    memory_id: str,
    content: str,
    tags: list[str] | None = None,
    metadata: dict | None = None,
) -> dict:
    """Supersede a memory: add the new observation, then archive the old (LUM-526).

    Add-before-archive is deliberate (fail-safe): the two writes are not in one
    transaction, so a partial failure leaves both active (recoverable) rather
    than the old archived with no replacement. The new memory carries
    ``metadata.supersedes = <old id>`` so the link survives a partial failure.
    A relation the new text still states stays active through the new memory's own
    row; one it no longer states goes away with the old memory (LUM-1131).
    If the memory archive succeeds but the edge archive raises, the old memory
    is archived while its edges stay active (harmless — recall filters by the
    memory's validity; re-``forget`` reconciles); this is the same best-effort
    posture as ``forget``.
    """
    old = memories.get_memory(memory_id, user_id=user_id)
    if old is None:
        raise ToolInputError("memory not found")
    if old.valid_until is not None:
        raise ToolInputError(
            "cannot supersede an already-superseded memory; update the current one"
        )
    new_metadata = dict(metadata or {})
    new_metadata["supersedes"] = memory_id
    # The input model bounds caller metadata at _MAX_METADATA_BYTES *before* the
    # supersedes pointer is added; re-check so the injected pointer can't push a
    # near-limit payload over the cap (Postgres jsonb would store it silently).
    if len(json.dumps(new_metadata)) > _MAX_METADATA_BYTES:
        raise ToolInputError(
            f"metadata + supersedes pointer exceeds {_MAX_METADATA_BYTES}-byte limit"
        )
    new = add_memory(
        user_id=user_id, bank=old.bank, content=content, tags=tags, metadata=new_metadata
    )
    active_edges = entity_edges.fetch_active_edges_for_memory(memory_id, user_id=user_id)
    memories.archive_memory(memory_id, user_id=user_id)
    entity_edges.archive_edges_for_memory(memory_id, user_id=user_id)
    entity_edges.purge_graph_projections_for_edges(active_edges, user_id=user_id)
    return {
        "old_memory_id": memory_id,
        "new_memory_id": new["memory_id"],
        "entity_ids": new["entity_ids"],
        "relation_ids": new["relation_ids"],
        "entities_skipped": new["entities_skipped"],
    }


def _session_label(summary: str, memory_id: str) -> str:
    """Unique, readable name for a checkpoint's SESSION entity (LUM-294).

    ``_upsert_entity`` merges entities by ``lower(name)`` with no entity_type
    constraint, so the name MUST be unique per checkpoint — otherwise two
    checkpoints with similar summaries silently collapse into one Session. We
    take the first line / first ~80 chars of the summary and append the
    ``memory_id`` prefix (a uuid4 hex → collision-free); an empty summary falls
    back to ``"Session [<id8>]"``. Bounded to ``_MAX_NAME``.
    """
    suffix = f" [{memory_id[:8]}]"
    stripped = (summary or "").strip()
    head = stripped.splitlines()[0].strip()[:80].strip() if stripped else ""
    base = head or "Session"
    return (base + suffix)[:_MAX_NAME]


def checkpoint(*, user_id: str, bank: str, summary: str) -> dict:
    """Write a session-boundary marker (LUM-526) + auto-create a SESSION entity (LUM-294).

    The marker is identified by the well-known ``metadata.kind == "checkpoint"``
    key (ADR 129), NOT by a ``tags`` entry; recall/UX special-case on metadata.
    A ``SESSION`` entity (LUM-294) anchored to the checkpoint memory is created
    best-effort: a failure logs a WARNING and is swallowed so the checkpoint
    memory is never lost (degrade-don't-fail, mirrors ``add_memory``).
    """
    memory_id = memories.store_memory(
        user_id=user_id,
        bank=bank,
        content=summary,
        metadata=_mcp_memory_metadata({"kind": "checkpoint"}),
    )
    result: dict = {"memory_id": memory_id, "entity_id": None}
    try:
        session = ExtractedEntity(
            name=_session_label(summary, memory_id),
            entity_type="SESSION",
            aliases=[],
            context_tags=[],
        )
        ids = store_entities(
            [session],
            evidence_id=memory_id,
            evidence_type=_EVIDENCE_TYPE,
            user_id=user_id,
            skip_quality_gate=True,
        )
        if ids:
            result["entity_id"] = ids[0]
    except Exception as exc:  # noqa: BLE001 — never lose the checkpoint memory.
        _log.warning("checkpoint: SESSION entity write failed (memory kept): %s", exc)
    return result
