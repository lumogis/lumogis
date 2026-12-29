# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""
Tool registry and executor for the Lumogis orchestrator.

TOOLS is a list[ToolSpec]. run_tool() looks up the spec by name,
calls check_permission() using the spec's safety metadata, then
executes the handler. Plugins register tools by firing
Event.TOOL_REGISTERED with a ToolSpec object.
"""

import ast
import json
import logging
from datetime import datetime
from datetime import timezone
from typing import TYPE_CHECKING

import hooks
from events import Event
from models.tool_spec import ToolSpec
from services.injection_sanitiser import ResolvedOrigin
from services.injection_sanitiser import redact_for_log
from services.injection_sanitiser import sanitize_attribute_source_token
from services.injection_sanitiser import wrap_retrieved_chunk
from services.invisible_text import strip_invisible
from services.speaker import is_speaker
from services.text_safety import open_text
from services.text_safety import storable
from services.tool_result_guard import guard_tool_result
from services.tool_result_scanner import log_scan_error
from services.tool_result_scanner import scan_chunk
from services.turn_taint import ToolSafety
from services.turn_taint import is_needs_approval_result
from services.turn_taint import needs_approval_result

if TYPE_CHECKING:
    from services.routing import ToolRouteGuard
    from services.unified_tools import OopCapabilityToolRoute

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


def _tool_body_from_chunk(
    chunk_text: str, metadata: dict | None, *, user_id: str, max_chars: int = 500
) -> str:
    """Truncate plaintext before escaping/wrapping + per-chunk context rescan (LUM-976).

    Hits only ever come from this chunk: a chunk with a phrasing-rule hit is replaced by a
    marker on its own, any other hit only flags it (``flagged='true'``, text kept). The
    result is JSON-encoded with ``ensure_ascii`` by the caller, which hides invisible
    characters from the whole-result guard, so they are stripped here, per chunk.
    """

    body_plain = chunk_text[:max_chars]

    if not config.is_injection_sanitiser_enabled():
        return body_plain

    body_plain = strip_invisible(body_plain).text
    resolved = _origin_from_search_metadata(metadata)

    if resolved.get("pre_wrapped"):
        return body_plain

    hits = list(resolved.get("pattern_hits") or ())

    if config.get_injection_context_rescan():
        try:
            outcome = scan_chunk(body_plain)
        except Exception as exc:
            log_scan_error(exc)
            return wrap_retrieved_chunk(body_plain, resolved, injection_flagged=True)
        body_plain = outcome.text
        if outcome.pattern_hits:
            hits = list(dict.fromkeys([*hits, *outcome.pattern_hits]))
            hooks.fire_background(
                Event.INJECTION_FLAGGED,
                user_id=user_id,
                source=resolved["source"],
                file_path="<tool_search_hit>",
                chunk_index=None,
                severity="medium",
                action="replace" if outcome.replaced else "flag",
                pattern_hits=outcome.pattern_hits,
                sanitised_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                stage="tool_result",
                text_probe=redact_for_log(body_plain),
            )
        if outcome.replaced:
            _log.info(
                "context rescan: passage left out (rules=%s, source=search_files)",
                ",".join(outcome.pattern_hits),
            )
        resolved = {**resolved, "pattern_hits": hits}

    return wrap_retrieved_chunk(body_plain, resolved, injection_flagged=bool(hits))


# How much of a document found by its name the model gets. A first hit with every word is the
# file that was asked for, and read_file cannot open uploads, so this text is all it can read;
# every other name match gets the second, shorter cut (LUM-173).
_NAMED_TEXT_CHARS = (3000, 500)


def _named_documents(query: str, *, user_id: str) -> list[dict]:
    """Up to two documents whose name matches ``query``, with their opening text.

    Mails stand under their subject and are often newer than a file of the same name, so
    they come after the other documents that match as many words.

    A document with every word scores 1.0, one with only some 0.0; the caller puts the
    latter after the content results. The name goes inside the text, so it is scanned and
    wrapped with it: for an email attachment it is the sender's words. Any failure is logged
    and gives no results.
    """
    try:
        from services.asked_documents import _LOOKUP_LIMIT
        from services.chat_attachments import library_text
        from services.document_names import find_by_name
        from services.document_names import name_words
        from services.documents import display_name_for
        from services.routing import DataClass
        from services.routing import classify_paths
        from services.search import _caller_context

        hits = find_by_name(
            _caller_context(user_id),
            name_words(query),
            limit=_LOOKUP_LIMIT,
            readable_only=True,
        )
        labels = classify_paths([h.file_path for h in hits], user_id=user_id)
        hits.sort(
            key=lambda h: (
                not h.all_words,
                0 if h.all_words else -h.whole_words,
                labels.get(h.file_path) == DataClass.email,
            )
        )
        results = []
        for i, doc in enumerate(hits[: len(_NAMED_TEXT_CHARS)]):
            cap = _NAMED_TEXT_CHARS[0 if i == 0 and doc.all_words else 1]
            name = display_name_for({"display_name": doc.display_name, "file_path": doc.file_path})
            text, _ = library_text(doc, max_chars=cap)
            body = _tool_body_from_chunk(
                f"File name: {name}\n{text or ''}",
                {"file_path": doc.file_path, "scope": doc.scope},
                user_id=user_id,
                max_chars=cap,
            )
            results.append(
                {
                    "path": doc.file_path,
                    "text": body,
                    "score": 1.0 if doc.all_words else 0.0,
                    "matched": "name",
                }
            )
        return results
    except Exception as exc:  # noqa: BLE001 - the content results still answer
        _log.warning("search_files: name lookup failed (%s)", type(exc).__name__)
        return []


def _search_files(
    input_: dict,
    *,
    user_id: str,
    auto_rag_point_ids: set[str] | None = None,
) -> str:
    query = input_.get("query", "")
    named = _named_documents(query, user_id=user_id)
    try:
        from services.search import semantic_search

        results = semantic_search(query, limit=5, user_id=user_id, name_fallback=False)
        filtered = []
        for r in results:
            if (
                auto_rag_point_ids is not None
                and r.point_id is not None
                and r.point_id in auto_rag_point_ids
            ):
                continue
            filtered.append(r)
        found = (
            [n for n in named if n["score"]]
            + [
                {
                    "path": r.file_path,
                    "text": _tool_body_from_chunk(r.chunk_text, r.metadata, user_id=user_id),
                    "score": r.score,
                }
                for r in filtered
            ]
            + [n for n in named if not n["score"]]
        )
        return json.dumps({"results": found, "count": len(found)})
    except Exception:
        _log.exception("Semantic search failed, falling back to filename search")
        if named:
            return json.dumps({"results": named, "count": len(named)})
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

        from services import entities as _entities

        ctx = UserContext(user_id=user_id)
        vis_clause, vis_params = visible_filter(ctx)
        # LUM-966: an entry the member hid (or deleted) is not found here.
        hidden_clause, hidden_params = not_hidden_sql(user_id)
        row = ms.fetch_one(
            "SELECT entity_id, name, entity_type, aliases, context_tags, mention_count "
            "FROM entities "
            f"WHERE {vis_clause} AND {hidden_clause} "
            "  AND (lower(name) = lower(%s) "
            "       OR lower(%s) = ANY(SELECT lower(a) FROM unnest(aliases) a)) "
            # LUM-968: after a split two entries answer to one name; pick one the same way
            # extraction does (exact name, then mentions, then id).
            + _entities.ENTRY_FOR_FORM_ORDER_SQL,
            (*vis_params, *hidden_params, name, name, name),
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


def _family_folder_root() -> list[str]:
    """The family folder, which may lie outside ``INGEST_PATHS`` (LUM-891)."""
    from services import family_folder

    try:
        settings = family_folder.get_settings()
    except Exception:
        _log.warning("read_file: family folder setting could not be read", exc_info=True)
        return []
    return [settings.path] if settings and settings.path else []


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
    if roots:
        roots = [*roots, *_family_folder_root()]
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
        # Only the start is read, so only the start decides the encoding.
        with open_text(resolved, look=65_536) as f:
            content = f.read(3000)
        truncated = len(content) >= 3000
        content = storable(content)  # no zero characters for the model
        return json.dumps({"content": content, "truncated": truncated, "path": path})
    except Exception as e:
        return json.dumps({"error": str(e), "path": path})


# --- LUM-908: read the house -----------------------------------------------------------
# The handlers are thin: services.house does every read, every cap and all the wording. A
# failure becomes a fixed string; no exception text, address or token reaches the model.

_ROOM_ARGUMENT = (
    "The room, when the person named one, for example 'living room'. 'house' for the whole home."
)

_HOUSE_NOTES = {
    "auth": "Home Assistant refused the saved token",
    "credential_unavailable": (
        "the saved Home Assistant details can't be read; an admin should save them again"
    ),
}


def _house_failure(exc: Exception) -> str:
    from services.house import BadWindow
    from services.house import HouseBusy
    from services.house import HouseNotConnected
    from services.house import HouseReadError

    if isinstance(exc, HouseNotConnected):
        return json.dumps({"error": "house_not_connected"})
    if isinstance(exc, HouseBusy):
        return json.dumps({"error": "house_busy"})
    if isinstance(exc, BadWindow):
        _log.debug("house tool: bad arguments")
        return json.dumps({"error": "bad_arguments", "detail": str(exc)})
    body: dict = {"error": "house_read_failed"}
    if isinstance(exc, HouseReadError):
        note = _HOUSE_NOTES.get(exc.code)
        if note:
            body["note"] = note
    _log.warning("house tool failed (%s)", type(exc).__name__)
    return json.dumps(body)


def _house_arg(input_: dict, key: str) -> str | None:
    value = input_.get(key)
    if value is None or isinstance(value, str):
        return value
    raise _BadHouseArgument(key)


class _BadHouseArgument(Exception):
    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _name_list(value: object) -> object:
    """``things`` as a list. Small models send one name, or the list written as text."""
    if value is None:
        return []
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text.startswith("["):
        try:
            return ast.literal_eval(text)  # reads ["garage"] and ['garage'] alike
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            return value
    return [text] if text else []


def _house_room(input_: dict) -> dict:
    """``room`` as the model gave it, and ``room_hint``: the speaker's room, never the model's."""
    from services.speaker.tools import current_area  # local: no speaker import at load

    room = _house_arg(input_, "room")
    if room is not None and len(room) > 60:
        raise _BadHouseArgument("room")
    given = {"room": room, "room_hint": current_area()}
    return {k: v for k, v in given.items() if v}


def _house_state(input_: dict, *, user_id: str) -> str:
    from services import house

    things = _name_list(input_.get("things"))
    if not isinstance(things, list) or not all(isinstance(t, str) for t in things):
        return json.dumps({"error": "bad_arguments", "detail": "things must be a list of names"})
    try:
        where = _house_room(input_)
    except _BadHouseArgument as bad:
        return json.dumps({"error": "bad_arguments", "detail": f"{bad.key} must be text"})
    try:
        speaker = is_speaker(user_id)
        view = {"speaker_view": True} if speaker else {}  # LUM-907: D-H4 allowlist
        result = house.read_state(things[:5], **where, **view)
        if speaker:
            _speaker_note_read(result.personal_only)
        return house.render_state(result)
    except Exception as exc:  # noqa: BLE001 — every failure becomes a fixed string
        return _house_failure(exc)


# Only said when this answer really has pictures: speakers and other surfaces never see it.
_PICTURES_NOTE = "Lumogis Web shows the camera picture, or a link to it, under this answer"


def _house_timeline(input_: dict, *, user_id: str) -> str:
    from services.house import pictures

    from services import house

    try:
        args = {k: _house_arg(input_, k) for k in ("window", "about", "start", "end")}
        where = _house_room(input_)
    except _BadHouseArgument as bad:
        return json.dumps({"error": "bad_arguments", "detail": f"{bad.key} must be text"})
    try:
        speaker = is_speaker(user_id)
        view = {"speaker_view": True} if speaker else {}
        result = house.timeline(**args, **where, **view)
        if speaker:
            _speaker_note_read(result.personal_only)
        elif pictures.offer(result):
            result.notes.append(_PICTURES_NOTE)
        return house.render_timeline(result)
    except Exception as exc:  # noqa: BLE001
        return _house_failure(exc)


def _house_available() -> bool:
    from services.house.connection import house_available

    return house_available()


HOUSE_UNAVAILABLE = "Home Assistant is not connected"


TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        name="search_files",
        connector="filesystem-mcp",
        action_type="search_files",
        is_write=False,
        definition={
            "name": "search_files",
            "description": (
                "Search the household's documents by content and by file name. Returns up "
                "to 2 documents whose name matches, with their opening text, and the top 5 "
                "matching text chunks, with file paths and relevance scores. "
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
    ToolSpec(
        name="house_state",
        connector="homeassistant",
        action_type="house_state",
        is_write=False,
        definition={
            "name": "house_state",
            "description": (
                "Current state of things in the home from Home Assistant: locks, doors, the "
                "garage, the alarm, lights, temperatures. Give the things you were asked about "
                "by name. "
                "With no names it returns the locks, doors, garage and alarm: do that for "
                "'did I lock up?' or 'is everything closed?'. Use names for questions like "
                "'is the garage open?' or 'is a window open in the living room?'. Call it for "
                "every question about now: what was said earlier is out of date."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "things": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 5,
                        "description": (
                            "Names or kinds of things, for example 'garage', 'front door' or "
                            "'window'. Leave empty for locks, doors, garage and alarm."
                        ),
                    },
                    "room": {"type": "string", "description": _ROOM_ARGUMENT},
                },
            },
        },
        handler=_house_state,
        available=_house_available,
        unavailable_reason=HOUSE_UNAVAILABLE,
    ),
    ToolSpec(
        name="house_timeline",
        connector="homeassistant",
        action_type="house_timeline",
        is_write=False,
        definition={
            "name": "house_timeline",
            "description": (
                "What happened at home in a period, from Home Assistant's logbook and the "
                "cameras, already summarised. One call answers 'what happened overnight?' "
                "or 'who came to the door this afternoon?'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "window": {
                        "type": "string",
                        "enum": [
                            "overnight",
                            "today",
                            "yesterday",
                            "this_morning",
                            "this_afternoon",
                            "this_evening",
                            "last_hour",
                            "last_24_hours",
                        ],
                        "description": (
                            "The period asked about. Default last_24_hours. "
                            "Ignored when start is given."
                        ),
                    },
                    "about": {
                        "type": "string",
                        "description": (
                            "Optional: one thing, camera, or kind of detection "
                            "(for example 'front door', 'driveway', 'person')."
                        ),
                    },
                    "room": {"type": "string", "description": _ROOM_ARGUMENT},
                    "start": {
                        "type": "string",
                        "description": (
                            "Optional local start time, YYYY-MM-DDTHH:MM. Overrides window."
                        ),
                    },
                    "end": {
                        "type": "string",
                        "description": "Optional local end time, YYYY-MM-DDTHH:MM. Default now.",
                    },
                },
            },
        },
        handler=_house_timeline,
        available=_house_available,
        unavailable_reason=HOUSE_UNAVAILABLE,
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
    "house_state": "Looked at the house",
    "house_timeline": "Read what happened at home",
    "house_act": "Operated a device",
    "ask_in_lumogis": "Said to ask in Lumogis",
    "recall_chats": "Looked at your earlier chats",
    # LUM-1201: the agent's own reading tools.
    "find_documents": "Searched your documents",
    "read_document": "Read a document",
    "find_notes": "Searched your notes",
    "read_note": "Read a note",
}
_SPEAKER_SURFACE = (
    "ha_endpoint"  # services.speaker.SURFACE, here so tools.py imports no speaker code
)
_AGENT_SURFACE = "agent"  # services.agent_tools.SURFACE, here so tools.py imports no agent code
# Surfaces that never try a capability route.
_CLOSED_SURFACES = frozenset({_SPEAKER_SURFACE, _AGENT_SURFACE})
# The label of a name neither Core nor a capability defines (the name is model text).
UNKNOWN_TOOL_LABEL = "Used a tool"


def _speaker_note_read(personal_only: bool) -> None:
    """Tell the speaker turn whether this house read found only personal things."""
    from services.speaker.tools import note_house_read  # local: no speaker import at load

    note_house_read(personal_only)


def _surface_specs(surface: str | None) -> tuple[ToolSpec, ...]:
    """The specs that exist on one surface only: a Home Assistant speaker turn (LUM-907) or
    an agent run (LUM-1201)."""
    if surface == _SPEAKER_SURFACE:
        from services.speaker.tools import SPEAKER_TOOL_SPECS

        return SPEAKER_TOOL_SPECS
    if surface == _AGENT_SURFACE:
        from services.agent_tools import AGENT_TOOL_SPECS

        return AGENT_TOOL_SPECS
    return ()


def _registry_specs(surface: str | None) -> list[ToolSpec]:
    """The shared registry (Core and plugin tools), which an agent run never sees: a tool a
    plugin appends there may write (LUM-1201)."""
    return [] if surface == _AGENT_SURFACE else TOOL_SPECS


def _lookup(name: str, surface: str | None = None) -> "ToolSpec | OopCapabilityToolRoute | None":
    """The in-process spec, else a spec of this surface only, else this request's capability
    route, else None. The speaker and agent surfaces have no capability routes."""
    spec = next((s for s in _registry_specs(surface) if s.name == name), None)
    if spec is not None:
        return spec
    spec = next((s for s in _surface_specs(surface) if s.name == name), None)
    if spec is not None:
        return spec
    if surface in _CLOSED_SURFACES:
        return None
    from services.unified_tools import OOP_TOOL_ROUTES

    return (OOP_TOOL_ROUTES.get() or {}).get(name)


def tool_safety(name: str, *, surface: str | None = None) -> ToolSafety | None:
    """What the chat taint check needs to know about *name* (LUM-976), or None if unknown."""
    found = _lookup(name, surface)
    if isinstance(found, ToolSpec):
        return ToolSafety(
            name=found.name,
            connector=found.connector,
            action_type=found.action_type,
            is_write=bool(found.is_write),
            egress=bool(found.egress),
            arg_policy=dict(found.arg_policy or {}),
        )
    if found is not None:
        return ToolSafety(
            name=found.tool_name,
            connector=found.connector,
            action_type=found.action_type,
            is_write=bool(found.is_write),
            egress=bool(found.external_endpoints),
            arg_policy={},
        )
    return None


def result_is_core_text(name: str, *, surface: str | None = None) -> bool:
    """Is the result of *name* Core's own words (LUM-907)? Never true for an unknown name."""
    found = _lookup(name, surface)
    return isinstance(found, ToolSpec) and bool(found.result_is_core_text)


def specs_for_names(names: frozenset[str] | set[str], *, surface: str | None) -> list[ToolSpec]:
    """The available specs among *names*, in registry order (surface-only ones after Core's)."""
    pool = [*_registry_specs(surface), *_surface_specs(surface)]
    return [s for s in pool if s.name in names and spec_available(s)]


def tool_step(name: str, *, surface: str | None = None) -> tuple[str, bool]:
    """(label, writes) for a tool call, for the "how Lumogis answered" step list.

    An unknown tool is ``("Used a tool", True)``: the loop cannot tell whether it writes,
    so it says it might (the safe side for a later "warn before regenerating a write").
    """
    found = _lookup(name, surface)
    if isinstance(found, ToolSpec):
        return _STEP_LABELS.get(name, "Used a Lumogis tool"), bool(found.is_write)
    if found is not None:
        return "Used a connected tool", bool(found.is_write)
    return UNKNOWN_TOOL_LABEL, True


def spec_available(spec: ToolSpec) -> bool:
    """Is this tool usable right now? A spec with no ``available`` predicate always is."""
    if spec.available is None:
        return True
    try:
        return bool(spec.available())
    except Exception:  # noqa: BLE001 — a failing check hides the tool, never breaks a chat
        _log.warning("tool availability check failed for %s", spec.name, exc_info=True)
        return False


def offered_tool_specs(user_id: str | None = None) -> list[ToolSpec]:
    """The in-process specs the model may be offered now (``user_id`` is reserved)."""
    del user_id
    return [s for s in TOOL_SPECS if spec_available(s)]


def offered_tool_definitions(user_id: str | None = None) -> list[dict]:
    """:data:`TOOLS` itself when every tool is available, else a filtered copy."""
    specs = offered_tool_specs(user_id)
    if len(specs) == len(TOOL_SPECS):
        return TOOLS
    return [s.definition for s in specs]


def unconditional_tool_definitions() -> list[dict]:
    """The tools with no ``available`` check: the fail-closed list when the check itself
    could not run, so a gated tool (the house tools) is never offered unchecked."""
    return [s.definition for s in TOOL_SPECS if s.available is None]


def _check_permission(
    connector: str, action_type: str, is_write: bool, *, user_id: str, force_ask: bool = False
) -> bool:
    from permissions import check_permission

    if force_ask:
        return check_permission(connector, action_type, is_write, user_id=user_id, force_ask=True)
    return check_permission(connector, action_type, is_write, user_id=user_id)


def run_tool(
    name: str,
    input_: dict,
    *,
    user_id: str,
    auto_rag_point_ids: set[str] | None = None,
    route_guard: "ToolRouteGuard | None" = None,
    force_ask_reason: str | None = None,
    surface: str | None = None,
) -> str:
    """Look up ToolSpec, check permission, execute handler.

    ``surface`` (LUM-907, keyword-only): ``"ha_endpoint"`` on a Home Assistant speaker turn,
    where the speaker-only tools are found and **no capability route is ever tried**. With no
    surface (Lumogis Web, MCP, the legacy route) this is today's code path, unchanged.
    ``"agent"`` (LUM-1201) finds the agent's reading tools only, and nothing else.

    ``force_ask_reason`` (LUM-976, keyword-only): the chat taint check escalated this
    sensitive call to Ask. It is **never run** in v1, whatever the permission check
    answers: the check is made as a write (``is_write=True, force_ask=True``, so the
    ``action_log`` row exists even for an egress read) and the result is the fixed
    ``needs_approval`` payload, without the guards (Core text). An approval path comes with
    a later explicit parameter, not with a permissive check answer.

    ``route_guard`` (LUM-878, keyword-only) is the chat router's per-request guard: it
    runs after ``guard_tool_result`` at both return sites and labels the result (and,
    for an Auto request that went online, withholds a kept-local one). ``None`` leaves
    the result as it was.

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

    spec = next((s for s in _registry_specs(surface) if s.name == name), None)
    if spec is None:
        spec = next((s for s in _surface_specs(surface) if s.name == name), None)
    if spec is None and surface in _CLOSED_SURFACES:
        return json.dumps({"error": f"Unknown tool: {name}"})
    if spec is None:
        from services.unified_tools import try_run_oop_capability_tool

        oop_kw = {"force_ask_reason": force_ask_reason} if force_ask_reason is not None else {}
        oop_out = try_run_oop_capability_tool(name, input_, user_id=user_id, **oop_kw)
        if oop_out is not None:
            if force_ask_reason is not None and is_needs_approval_result(oop_out):
                return oop_out
            guarded = guard_tool_result(oop_out, user_id=user_id, tool_name=name)
            if route_guard is not None:
                guarded = route_guard.apply(name, guarded, user_id=user_id)
            return guarded
        return json.dumps({"error": f"Unknown tool: {name}"})

    if not spec_available(spec):
        # A model that names the tool from history must not reach the network (LUM-908).
        return json.dumps({"error": "tool_unavailable", "detail": spec.unavailable_reason})
    if spec.runs_as is not None:
        user_id = spec.runs_as
    if force_ask_reason is not None:
        try:
            _check_permission(
                spec.connector, spec.action_type, True, user_id=user_id, force_ask=True
            )
        except Exception as exc:  # noqa: BLE001 - only the audit row is lost; the call stays unrun
            _log.warning("forced permission check failed: %s", type(exc).__name__)
        return needs_approval_result(spec.name, force_ask_reason)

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

    # LUM-976: search_files scans each chunk itself (same switch condition as
    # _tool_body_from_chunk), so a chunk that is merely flagged must not blank the result.
    # Known limit: a pre_wrapped chunk and the filename fallback skip that scan yet count as
    # scanned here; ingest never sets pre_wrapped.
    # LUM-1201: the agent's tools clean every field themselves, under the same switches. Their
    # text is a member's mail and notes, so a flagged result never goes into the audit row.
    agent = surface == _AGENT_SURFACE
    prescanned = (
        (spec.name == "search_files" or agent)
        and config.is_injection_sanitiser_enabled()
        and config.get_injection_context_rescan()
    )
    guarded = guard_tool_result(
        raw,
        user_id=user_id,
        tool_name=name,
        prescanned=prescanned,
        **({"audit_text": False} if agent else {}),
    )
    if route_guard is not None:
        guarded = route_guard.apply(name, guarded, user_id=user_id)
    return guarded


def _add_plugin_tool(spec: ToolSpec) -> None:
    """Listener for Event.TOOL_REGISTERED — plugins register tools via hooks."""
    if not isinstance(spec, ToolSpec):
        _log.error("TOOL_REGISTERED expects ToolSpec, got %s", type(spec).__name__)
        return
    TOOL_SPECS.append(spec)
    TOOLS.append(spec.definition)
    _log.info("Plugin tool registered: %s (connector=%s)", spec.name, spec.connector)


hooks.register(Event.TOOL_REGISTERED, _add_plugin_tool)
