# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Event name constants for hook dispatch.

All hooks.fire(), hooks.register() calls use these constants
instead of raw strings to prevent silent typo bugs.
"""


class Event:
    DOCUMENT_INGESTED = "on_document_ingested"
    ENTITY_CREATED = "on_entity_created"
    # SESSION_ENDED may fire more than once for one ``session_id`` (LUM-994: a saved
    # chat is re-summarised as it grows). Consumers must be idempotent per session id.
    SESSION_ENDED = "on_session_ended"
    TOOL_REGISTERED = "on_tool_registered"
    # CONTEXT_BUILDING — synchronous hook from chat `_inject_context`.
    # Kwargs contract (normative):
    #   query: str — user question
    #   context_fragments: list[str] — mutated in place; subscribers append plaintext
    #   user_id: str — visibility scope for graph/entity paths (default "default")
    #
    # LUM-308: when auto-RAG is enabled, Core appends document-derived plaintext
    # lines before this hook fires; in-process graph subscribers may then append
    # `[Graph]` lines. Service-mode graph fragments are appended after the hook in
    # `routes/chat.py`.
    #
    # A ``[Graph]`` line is plain text that says which names are named in the same
    # sources, with no score, type or date (``services/lumogis-graph/graph/query.py``,
    # LUM-1174). Do not add parallel structured kwargs to ``hooks.fire``.
    CONTEXT_BUILDING = "on_context_building"

    # Fired by "Learn from this note", never by a save. ``note_id`` carries a **capture**
    # id then (the Learn evidence id). A producer for a ``notes`` row needs a new event
    # or a new field.
    NOTE_CAPTURED = "on_note_captured"
    AUDIO_TRANSCRIBED = "on_audio_transcribed"
    ENTITY_MERGED = "on_entity_merged"
    # LUM-966: fired (fire_background) after a member's delete of an entry commits,
    # and again by the retry sweep until both arms are cleared. Kwargs: entity_id,
    # user_id, projection_ids (ids only, never names). Subscribers: the Core
    # Qdrant listener (every graph mode) and the graph writer (inprocess) or the
    # webhook dispatcher (service).
    ENTITY_DELETED = "on_entity_deleted"

    # LUM-1083: fired (fire_background) after a shared/system entity row is deleted
    # and committed (a direct unshare, a document unshare or retraction, a purge).
    # Kwargs: user_id, target_scope, refs=[{src_entity_id, proj_entity_id}] (ids
    # only, never names). Subscribers: the graph writer (inprocess) or the webhook
    # dispatcher (service). The handler is remove-only: it re-reads the shared row
    # and deletes the node only when the row is gone.
    ENTITY_UNSHARED = "on_entity_unshared"

    # LUM-969 (ADR 412): fired (fire_background) after a document, chat or
    # note was deleted, or a note, audio memo or chat unshared, and committed. Kwargs: user_id,
    # refs=[{evidence_type, evidence_id}] (ids only, never names or content; a
    # document's id is its path). Subscribers: the graph writer (inprocess) or the
    # webhook dispatcher (service). The handler is remove-only: it re-reads the rows
    # and deletes the item's node and its household copies only when they are gone.
    EVIDENCE_REMOVED = "on_evidence_removed"

    # LUM-586: fired by the document-share entity cascade (off the request path,
    # from the share_document background job) once the Postgres+Qdrant shared
    # entity projections are committed. Carries the set of (source, projection)
    # entity ids so the KG service can MERGE the shared nodes and sweep incident
    # RELATES_TO edges. The graph writes the shared row's own name and kind; the
    # payload name/kind are advisory (LUM-1083). Only consumed when
    # GRAPH_MODE=service (the outbound webhook callback is wired by
    # services/graph_webhook_dispatcher); with no registered listener the fire is
    # a harmless no-op (in-process parity is a deferred follow-up).
    DOCUMENT_SHARED = "on_document_shared"

    SIGNAL_RECEIVED = "on_signal_received"
    FEEDBACK_RECEIVED = "on_feedback_received"
    ACTION_EXECUTED = "on_action_executed"
    ACTION_REGISTERED = "on_action_registered"
    ROUTINE_ELEVATION_READY = "on_routine_elevation_ready"

    # Injection / retrieval hardening — see services/injection_sanitiser (LUM-127).
    # INGEST_CHUNK_READY is deferred to LUM-132 PreIngest hooks.
    INJECTION_FLAGGED = "on_injection_flagged"
    TOOL_CHAIN_CAP_TRIPPED = "on_tool_chain_cap_tripped"
    # LUM-976: a sensitive chat tool call was escalated to Ask and not run.
    # Payload: user_id, tool (Core-known name or None), reason, arg_kinds, is_write.
    # No listener yet (a future approvals card, LUM-907): a no-op without one.
    TOOL_CALL_FORCED_ASK = "on_tool_call_forced_ask"
