# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""
Tool registry and executor for the Lumogis orchestrator.

TOOLS is a list[ToolSpec]. run_tool() looks up the spec by name,
calls check_permission() using the spec's safety metadata, then
executes the handler. Plugins register tools by firing
Event.TOOL_REGISTERED with a ToolSpec object.
"""

import json
import logging
import os
from datetime import datetime
from datetime import timezone

import hooks
from events import Event
from models.tool_spec import ToolSpec
from services.injection_sanitiser import ResolvedOrigin
from services.injection_sanitiser import redact_for_log
from services.injection_sanitiser import sanitise_at_ingest
from services.injection_sanitiser import sanitize_attribute_source_token
from services.injection_sanitiser import wrap_retrieved_chunk
from services.tool_result_guard import guard_tool_result

import config

_log = logging.getLogger(__name__)


def _origin_from_search_metadata(metadata: dict | None) -> ResolvedOrigin:
    iso_now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    md = metadata or {}
    om = md.get("origin")

    if isinstance(om, dict):
        scope_raw = str(om.get("scope") or "personal")
        hits = list(om.get("pattern_hits") or [])

        return {
            "trusted": bool(om.get("trusted", False)),
            "scope": (
                scope_raw if scope_raw in ("personal", "shared", "system", "unknown") else "unknown"
            ),
            "source": str(
                om.get("source") or sanitize_attribute_source_token(md.get("file_path", "legacy"))
            ),
            "session_id": om.get("session_id"),
            "ingested": str(om.get("ingested") or iso_now),
            "pattern_hits": hits,
            "pre_wrapped": bool(om.get("pre_wrapped", False)),
        }

    scope_payload = str(md.get("scope") or "unknown")

    return {
        "trusted": False,
        "scope": scope_payload if scope_payload in ("personal", "shared", "system") else "unknown",
        "source": sanitize_attribute_source_token(str(md.get("file_path") or "legacy")),
        "session_id": None,
        "ingested": iso_now,
        "pattern_hits": [],
    }


def _tool_body_from_chunk(chunk_text: str, metadata: dict | None, *, user_id: str) -> str:
    """Truncate plaintext before escaping/wrapping + optional context rescan."""

    body_plain = chunk_text[:500]

    if not config.is_injection_sanitiser_enabled():
        return body_plain

    rescan = os.environ.get("INJECTION_CONTEXT_RESCAN", "false").strip().lower() in (
        "true",
        "1",
        "yes",
        "on",
    )

    if rescan:
        import config as _cfg

        outcome = sanitise_at_ingest(
            body_plain,
            scanner=_cfg.get_injection_scanner(),
            skip_if_empty=False,
        )
        body_plain = outcome["text"]
        hooks.fire_background(
            Event.INJECTION_FLAGGED,
            user_id=user_id,
            source=_origin_from_search_metadata(metadata)["source"],
            file_path="<tool_search_hit>",
            chunk_index=None,
            severity=outcome["max_severity"],
            action=os.environ.get("INJECTION_ACTION", "wrap"),
            pattern_hits=outcome["pattern_hits"],
            sanitised_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            stage="tool_result",
            text_probe=redact_for_log(outcome["text"]),
        )

    resolved = _origin_from_search_metadata(metadata)

    if resolved.get("pre_wrapped"):
        return chunk_text[:500]

    flagged = bool(resolved.get("pattern_hits"))
    return wrap_retrieved_chunk(body_plain, resolved, injection_flagged=flagged)


def _search_files(
    input_: dict,
    *,
    user_id: str,
    auto_rag_point_ids: set[str] | None = None,
) -> str:
    query = input_.get("query", "")
    try:
        from services.search import semantic_search

        results = semantic_search(query, limit=5, user_id=user_id)
        filtered = []
        for r in results:
            if (
                auto_rag_point_ids is not None
                and r.point_id is not None
                and r.point_id in auto_rag_point_ids
            ):
                continue
            filtered.append(r)
        return json.dumps(
            {
                "results": [
                    {
                        "path": r.file_path,
                        "text": _tool_body_from_chunk(r.chunk_text, r.metadata, user_id=user_id),
                        "score": r.score,
                    }
                    for r in filtered
                ],
                "count": len(filtered),
            }
        )
    except Exception:
        _log.exception("Semantic search failed, falling back to filename search")
        return _fallback_search(query, user_id=user_id)


def _query_entity(input_: dict, *, user_id: str) -> str:
    """Look up what Lumogis knows about a named entity.

    Searches Postgres by exact name / alias match first, then falls back to
    Qdrant semantic similarity. Returns entity metadata and every session /
    document the entity was mentioned in (last 10 appearances).
    """
    name = (input_.get("name") or "").strip()
    if not name:
        return json.dumps({"error": "name is required"})

    try:
        import config as _cfg

        ms = _cfg.get_metadata_store()
        embedder = _cfg.get_embedder()
        vs = _cfg.get_vector_store()

        # Both lookup paths (Postgres exact-match, Qdrant semantic fallback)
        # MUST resolve through the same household visibility rule so a
        # `shared` / `system` entity is reachable from either side. Asymmetry
        # here is a real sharing leak: Alice publishes "Friday meal plan"
        # as `shared`; Bob's exact "meal plan" lookup hits the Postgres path
        # and finds it, but Bob's near-miss "what's for dinner" lookup falls
        # through to Qdrant — and a `user_id`-only payload filter would
        # silently drop the shared row. See plan §2.6 retrieval rule and
        # §8 Qdrant filter shape.
        from auth import UserContext
        from visibility import not_hidden_sql
        from visibility import visible_filter
        from visibility import visible_qdrant_filter

        ctx = UserContext(user_id=user_id)
        vis_clause, vis_params = visible_filter(ctx)
        # LUM-966: an entry the member hid (or deleted) is not found here.
        hidden_clause, hidden_params = not_hidden_sql(user_id)
        row = ms.fetch_one(
            "SELECT entity_id, name, entity_type, aliases, context_tags, mention_count "
            "FROM entities "
            f"WHERE {vis_clause} AND {hidden_clause} "
            "  AND (lower(name) = lower(%s) "
            "       OR lower(%s) = ANY(SELECT lower(a) FROM unnest(aliases) a))",
            (*vis_params, *hidden_params, name, name),
        )

        if row:
            entity_id = row["entity_id"]
            entity_meta = {
                "name": row["name"],
                "type": row["entity_type"],
                "aliases": row["aliases"],
                "context_tags": row["context_tags"],
                "mention_count": row["mention_count"],
            }
        else:
            # Qdrant semantic fallback — household-visible payload filter
            # mirrors the Postgres path above.
            vector = embedder.embed(name)
            hits = vs.search(
                collection="entities",
                vector=vector,
                limit=1,
                threshold=0.75,
                filter=visible_qdrant_filter(ctx),
            )
            if not hits:
                return json.dumps({"found": False, "name": name})
            top_payload = hits[0].get("payload", {})
            entity_id = top_payload.get("entity_id")
            # LUM-966: a point is a hint, not the truth. A point left behind by a
            # delete (or for an entry the member hid) must not answer with a name
            # that no longer exists, so read the row again under the same rules.
            confirmed = ms.fetch_one(
                "SELECT entity_id, name, entity_type, aliases, context_tags, mention_count "
                "FROM entities "
                f"WHERE {vis_clause} AND {hidden_clause} AND entity_id::text = %s",
                (*vis_params, *hidden_params, str(entity_id) if entity_id else ""),
            )
            if not confirmed:
                return json.dumps({"found": False, "name": name})
            entity_id = confirmed["entity_id"]
            entity_meta = {
                "name": confirmed["name"],
                "type": confirmed["entity_type"],
                "aliases": confirmed["aliases"],
                "context_tags": confirmed["context_tags"],
                "mention_count": confirmed["mention_count"],
            }

        # Fetch provenance edges (last 10 distinct evidence mentions).
        #
        # DISTINCT ON (evidence_id, relation_type) is defence-in-depth: the
        # post-012 UNIQUE(source_id, evidence_id, relation_type, user_id)
        # constraint already prevents duplicates at write time. The subquery
        # wrapper preserves "10 most recent distinct mentions" semantics —
        # the inner ORDER BY is required by DISTINCT ON to pick one row per
        # group, but it would otherwise sort the result alphabetically by
        # evidence_id. The outer ORDER BY restores recency order.
        #
        # Why no `WHERE user_id = %s` on this SELECT (visibility contract):
        # the entity_id reaching this point was resolved upstream in this
        # same function under the household visibility rule — both the
        # Postgres lookup (visible_filter) and the Qdrant fallback
        # (visible_qdrant_filter) admit only entities the caller is
        # allowed to see (own personal + all shared/system). entity_relations
        # carries no `scope` column of its own (plan §2.4 rule 9 — visibility
        # inherits from endpoints), so once the endpoint is visible, every
        # relation rooted there is visible too, regardless of which user_id
        # owns the relation row. Adding a user_id predicate here would
        # silently strip the cross-user evidence on shared/system entities,
        # which is the *intended* household behaviour. The visibility
        # contract is owned by _query_entity's resolution path above.
        appearances: list[dict] = []
        if entity_id:
            relations = ms.fetch_all(
                "SELECT relation_type, evidence_type, evidence_id, created_at "
                "FROM ("
                "  SELECT DISTINCT ON (evidence_id, relation_type) "
                "    relation_type, evidence_type, evidence_id, created_at "
                "  FROM entity_relations "
                "  WHERE source_id = %s "
                "  ORDER BY evidence_id, relation_type, created_at DESC"
                ") sub "
                "ORDER BY created_at DESC "
                "LIMIT 10",
                (entity_id,),
            )
            appearances = [
                {
                    "type": r["relation_type"],
                    "evidence_type": r["evidence_type"],
                    "evidence_id": r["evidence_id"],
                    "at": str(r["created_at"]),
                }
                for r in relations
            ]

        return json.dumps(
            {
                "found": True,
                "entity": entity_meta,
                "appearances": appearances,
            }
        )

    except Exception:
        _log.exception("query_entity failed for name=%r", name)
        return json.dumps({"error": "entity lookup failed", "name": name})


def _fallback_search(query: str, *, user_id: str) -> str:
    """Filename fallback under the caller's visibility (LUM-884).

    Runs inside ``_search_files``'s ``except`` block, so the metadata store may
    be what failed; degrade to an empty result instead of raising from there.
    """
    from services.search import fuzzy_filename_search

    try:
        hits = fuzzy_filename_search(query, user_id=user_id)
    except Exception:
        _log.exception("filename fallback search failed")
        return json.dumps({"results": [], "count": 0, "error": "search unavailable"})
    return json.dumps({"results": hits, "count": len(hits)})


def _read_file(input_: dict, *, user_id: str) -> str:
    """Read a library file the caller could also find through search.

    A file is readable only when a ``file_index`` row for its resolved path
    passes ``visible_filter`` for the caller (LUM-884). No admin exception and
    no access to unindexed files.
    """
    from pathlib import Path

    from services.path_containment import _resolved_path_under_any_root
    from services.search import _caller_context
    from visibility import visible_filter

    import config

    path = input_.get("path", "")
    roots = config.get_effective_ingest_paths()
    resolved = Path(path).resolve()
    if roots:
        if not _resolved_path_under_any_root(resolved, roots):
            return json.dumps(
                {
                    "error": "Access denied: path is outside ingest roots",
                    "path": path,
                }
            )

    # Ingest stores the resolved path and shared projections copy it, so the
    # resolved form is the only one matched (a literal-path match would let a
    # symlink borrow another file's row).
    try:
        clause, params = visible_filter(_caller_context(user_id))
        row = config.get_metadata_store().fetch_one(
            f"SELECT 1 AS ok FROM file_index WHERE file_path = %s AND {clause} LIMIT 1",
            (str(resolved), *params),
        )
    except Exception:
        _log.exception("read_file ownership lookup failed")
        return json.dumps({"error": "File lookup failed", "path": path})
    if not row:
        # Same message for missing and hidden files: no existence oracle.
        _log.debug("read_file denied for user_id=%s", user_id)
        return json.dumps({"error": "Access denied: file is not in your library", "path": path})

    try:
        with open(resolved, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read(3000)
        truncated = len(content) >= 3000
        return json.dumps({"content": content, "truncated": truncated, "path": path})
    except Exception as e:
        return json.dumps({"error": str(e), "path": path})


TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        name="search_files",
        connector="filesystem-mcp",
        action_type="search_files",
        is_write=False,
        definition={
            "name": "search_files",
            "description": (
                "Semantic search over indexed files. Returns the top 5 "
                "matching text chunks with file paths and relevance scores. "
                "Use a single broad query — do not call repeatedly with "
                "slight variations. Use read_file to inspect a specific result."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Natural language search query.",
                    }
                },
                "required": ["query"],
            },
        },
        handler=_search_files,
    ),
    ToolSpec(
        name="read_file",
        connector="filesystem-mcp",
        action_type="read_file",
        is_write=False,
        definition={
            "name": "read_file",
            "description": "Reads file contents (first 3000 characters).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Absolute path to the file.",
                    }
                },
                "required": ["path"],
            },
        },
        handler=_read_file,
    ),
    ToolSpec(
        name="query_entity",
        connector="lumogis-memory",
        action_type="query_entity",
        is_write=False,
        definition={
            "name": "query_entity",
            "description": (
                "Look up everything Lumogis knows about a named person, "
                "organisation, project, or concept. Returns entity metadata "
                "(type, aliases, context tags, mention count) and a list of "
                "sessions and documents where the entity appeared. "
                "Use this when asked 'what do you know about [name]?'"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Name of the entity to look up.",
                    }
                },
                "required": ["name"],
            },
        },
        handler=_query_entity,
    ),
]

TOOLS = [spec.definition for spec in TOOL_SPECS]


# LUM-1013: what the loop tells a member about a tool call. Only labels Core wrote; a
# capability's own text never becomes a label (it is author-controlled).
# NOTE: capability-specific labels ("Used Calendar") need a trust rule first.
_STEP_LABELS = {
    "search_files": "Searched your files",
    "read_file": "Read a file",
    "query_entity": "Looked up what Lumogis knows",
}
# The label of a name neither Core nor a capability defines (the name is model text).
UNKNOWN_TOOL_LABEL = "Used a tool"


def tool_step(name: str) -> tuple[str, bool]:
    """(label, writes) for a tool call, for the "how Lumogis answered" step list.

    An unknown tool is ``("Used a tool", True)``: the loop cannot tell whether it writes,
    so it says it might (the safe side for a later "warn before regenerating a write").
    """
    spec = next((s for s in TOOL_SPECS if s.name == name), None)
    if spec is not None:
        return _STEP_LABELS.get(name, "Used a Lumogis tool"), bool(spec.is_write)
    from services.unified_tools import OOP_TOOL_ROUTES

    route = (OOP_TOOL_ROUTES.get() or {}).get(name)
    if route is not None:
        return "Used a connected tool", bool(route.is_write)
    return UNKNOWN_TOOL_LABEL, True


def _check_permission(connector: str, action_type: str, is_write: bool, *, user_id: str) -> bool:
    from permissions import check_permission

    return check_permission(connector, action_type, is_write, user_id=user_id)


def run_tool(
    name: str,
    input_: dict,
    *,
    user_id: str,
    auto_rag_point_ids: set[str] | None = None,
) -> str:
    """Look up ToolSpec, check permission, execute handler.

    ``user_id`` is keyword-only and **required** in Phase 3 — tool calls
    fan out to per-user data stores and must carry the caller's identity
    end-to-end. Callers that forget it raise :class:`TypeError` at the
    boundary instead of silently degrading to the legacy ``"default"``
    bucket.

    Every handler must accept keyword-only ``user_id`` (LUM-884); one that
    does not raises :class:`TypeError`. There is no single-argument fallback,
    because a handler that cannot see the caller cannot isolate their data.
    """
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("run_tool: user_id (keyword-only) is required")

    spec = next((s for s in TOOL_SPECS if s.name == name), None)
    if spec is None:
        from services.unified_tools import try_run_oop_capability_tool

        oop_out = try_run_oop_capability_tool(name, input_, user_id=user_id)
        if oop_out is not None:
            return guard_tool_result(oop_out, user_id=user_id, tool_name=name)
        return json.dumps({"error": f"Unknown tool: {name}"})

    if not _check_permission(spec.connector, spec.action_type, spec.is_write, user_id=user_id):
        return json.dumps(
            {
                "error": "Permission denied",
                "connector": spec.connector,
                "action": spec.action_type,
                "detail": f"Connector '{spec.connector}' is in ASK mode; writes blocked.",
            }
        )

    if spec.name == "search_files" and auto_rag_point_ids is not None:
        raw = spec.handler(input_, user_id=user_id, auto_rag_point_ids=auto_rag_point_ids)
    else:
        raw = spec.handler(input_, user_id=user_id)

    return guard_tool_result(raw, user_id=user_id, tool_name=name)


def _add_plugin_tool(spec: ToolSpec) -> None:
    """Listener for Event.TOOL_REGISTERED — plugins register tools via hooks."""
    if not isinstance(spec, ToolSpec):
        _log.error("TOOL_REGISTERED expects ToolSpec, got %s", type(spec).__name__)
        return
    TOOL_SPECS.append(spec)
    TOOLS.append(spec.definition)
    _log.info("Plugin tool registered: %s (connector=%s)", spec.name, spec.connector)


hooks.register(Event.TOOL_REGISTERED, _add_plugin_tool)
