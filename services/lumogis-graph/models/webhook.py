# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# VENDORED FROM orchestrator/models/webhook.py — DO NOT EDIT BY HAND.
# Run `make sync-vendored` after changing the canonical Core copy.
"""Webhook + /context wire contracts shared by Core and the KG service.

This module is the canonical home of the contract. The KG service vendors
a byte-identical copy at `services/lumogis-graph/models/webhook.py` (one
extra SPDX header line) so the two processes cannot drift in dev. See the
`make sync-vendored` Make target for the copy step and the lumogis-graph
service extraction plan for the rationale.

Design notes:
    - The envelope's `payload` field is a raw `dict`, NOT a typed Union.
      Pydantic's discriminated-union story is heavy for a six-event closed
      set, and a dict + post-validation step (via `_PAYLOAD_BY_EVENT`) is
      both simpler and avoids the silent cross-coercion that a union would
      enable. The KG service's `routes/webhook.py` does this in two steps:
      (1) validate the envelope with `event` + raw `payload` as `dict`,
      (2) re-validate the payload against the class chosen via
      `_PAYLOAD_BY_EVENT[envelope.event]`.
    - `occurred_at` is an aware UTC datetime on the wire (ISO-8601 with a
      `Z` offset). Naive datetimes are rejected at validation time. This
      matches Postgres TIMESTAMPTZ semantics and prevents subtle
      timezone-drift bugs across the Core/KG boundary.
    - `schema_version` is `1` in this release. Bumping is a coordinated
      release: KG must accept the new version BEFORE Core starts emitting
      it, and old versions stay supported for at least one release cycle.
"""

from datetime import datetime
from datetime import timezone
from enum import Enum
from typing import Annotated
from typing import Literal

from pydantic import AfterValidator
from pydantic import BaseModel
from pydantic import Field


class WebhookEvent(str, Enum):
    """The closed set of events Core fires across the webhook to KG.

    Values are the canonical handler names (`on_*`) so that the KG side can
    use them directly to look up the matching `graph.writer.on_X` function
    without an extra mapping layer.
    """

    DOCUMENT_INGESTED = "on_document_ingested"
    ENTITY_CREATED = "on_entity_created"
    SESSION_ENDED = "on_session_ended"
    ENTITY_MERGED = "on_entity_merged"
    ENTITY_DELETED = "on_entity_deleted"
    NOTE_CAPTURED = "on_note_captured"
    AUDIO_TRANSCRIBED = "on_audio_transcribed"
    DOCUMENT_SHARED = "on_document_shared"
    ENTITY_UNSHARED = "on_entity_unshared"
    EVIDENCE_REMOVED = "on_evidence_removed"


class DocumentIngestedPayload(BaseModel):
    file_path: str
    chunk_count: int
    user_id: str
    ingestion_source_kind: Literal["filesystem", "external"] = "filesystem"


class EntityCreatedPayload(BaseModel):
    entity_id: str
    name: str
    entity_type: str
    evidence_id: str
    evidence_type: str
    user_id: str
    is_staged: bool = False


class SessionEndedPayload(BaseModel):
    session_id: str
    summary: str
    topics: list[str]
    entities: list[str]
    entity_ids: list[str] | None = None
    user_id: str = "default"


class EntityMergedPayload(BaseModel):
    winner_id: str
    loser_id: str
    user_id: str


class EntityDeletedPayload(BaseModel):
    """A member deleted an entry (LUM-966): remove its graph node and its household copy.

    Ids only — never names. ``projection_ids`` are the shared/system copies of
    the entry that the delete removed from Postgres.
    """

    entity_id: str
    user_id: str
    projection_ids: list[str] = []


class NoteCapturedPayload(BaseModel):
    # A capture id when "Learn from this note" fires it (see ``events.Event.NOTE_CAPTURED``).
    note_id: str
    user_id: str


class AudioTranscribedPayload(BaseModel):
    audio_id: str
    file_path: str
    duration_seconds: float = 0.0
    user_id: str


class SharedEntityRef(BaseModel):
    """One (personal source, shared projection) entity pair in a document share.

    ``src_entity_id`` is the owner's personal ``entities.entity_id`` (the graph
    node the KG service sweeps incident edges from); ``proj_entity_id`` is the
    deterministic uuid5 PK of the ``scope='shared'`` projection row (the shared
    graph node the KG service MERGEs). ``name`` / ``entity_type`` are advisory
    since LUM-1083: the KG side reads the shared row itself and writes the row's
    values, so a stale payload can never put an old name into the graph.
    """

    src_entity_id: str
    proj_entity_id: str
    name: str
    entity_type: str


class DocumentSharedPayload(BaseModel):
    """Payload for :attr:`WebhookEvent.DOCUMENT_SHARED` (LUM-586).

    Fired once per share (batched for large documents) after the orchestrator
    commits the Postgres+Qdrant shared entity projections. The KG service
    MERGEs each shared node and sweeps incident ``RELATES_TO`` edges into the
    shared graph, then stamps ``graph_projected_at`` on the source rows.
    """

    file_path: str
    user_id: str
    target_scope: Literal["shared", "system"] = "shared"
    entities: list[SharedEntityRef]


class UnsharedEntityRef(BaseModel):
    """One shared/system entity row an unshare removed (LUM-1083). Ids only, never names."""

    src_entity_id: str  # the owner's personal entities.entity_id (published_from)
    proj_entity_id: str  # the deleted shared row's entity_id (= the :Entity node's lumogis_id)


class EntityUnsharedPayload(BaseModel):
    """A shared entity row was deleted and committed; make the shared node match (LUM-1083)."""

    user_id: str  # the shared row's user_id (the sharer)
    target_scope: Literal["shared", "system"] = "shared"
    refs: list[UnsharedEntityRef]


class RemovedEvidenceRef(BaseModel):
    """One item that was deleted or unshared (LUM-969). Ids only, never names."""

    evidence_type: Literal["DOCUMENT", "SESSION", "NOTE", "AUDIO"]
    evidence_id: str  # the source item's id; a document's is its file path


class EvidenceRemovedPayload(BaseModel):
    """An item or its household copy is gone; remove the nodes without a row (LUM-969)."""

    user_id: str  # the member who owns the item
    refs: list[RemovedEvidenceRef]


def _require_aware_utc(v: datetime) -> datetime:
    """Reject naive datetimes; normalise aware ones to UTC.

    Pydantic accepts both aware and naive ISO-8601 strings by default. We
    require the wire format to be aware (`Z` or `+00:00` offset) so that
    Postgres TIMESTAMPTZ comparisons across processes don't silently use
    the local server timezone.
    """
    if v.tzinfo is None:
        raise ValueError("occurred_at must be timezone-aware (UTC, ISO-8601 with Z offset)")
    return v.astimezone(timezone.utc)


AwareUTCDatetime = Annotated[datetime, AfterValidator(_require_aware_utc)]


class WebhookEnvelope(BaseModel):
    """The single envelope shape posted to KG `/webhook` for every event.

    `payload` is a raw dict. The KG side re-validates it against the class
    chosen by `_PAYLOAD_BY_EVENT[event]` after the envelope itself has
    parsed cleanly — see module docstring.
    """

    schema_version: int = 1
    event: WebhookEvent
    occurred_at: AwareUTCDatetime
    payload: dict


class ContextRequest(BaseModel):
    """Body for `POST /context` on the KG service (synchronous chat path)."""

    query: str
    user_id: str = "default"
    # Default matches historical clients; Core uses min(entity_budget, 20).
    max_fragments: int = Field(default=3, ge=1, le=20)


class ContextResponse(BaseModel):
    """Body returned by `POST /context` on the KG service.

    `fragments` is a list of `[Graph]`-prefixed strings ready to be
    appended to the chat context budget, in the same order the in-process
    `on_context_building` hook would have appended them.
    """

    fragments: list[str]


_PAYLOAD_BY_EVENT: dict[WebhookEvent, type[BaseModel]] = {
    WebhookEvent.DOCUMENT_INGESTED: DocumentIngestedPayload,
    WebhookEvent.ENTITY_CREATED: EntityCreatedPayload,
    WebhookEvent.SESSION_ENDED: SessionEndedPayload,
    WebhookEvent.ENTITY_MERGED: EntityMergedPayload,
    WebhookEvent.ENTITY_DELETED: EntityDeletedPayload,
    WebhookEvent.NOTE_CAPTURED: NoteCapturedPayload,
    WebhookEvent.AUDIO_TRANSCRIBED: AudioTranscribedPayload,
    WebhookEvent.DOCUMENT_SHARED: DocumentSharedPayload,
    WebhookEvent.ENTITY_UNSHARED: EntityUnsharedPayload,
    WebhookEvent.EVIDENCE_REMOVED: EvidenceRemovedPayload,
}
"""Single source of truth for envelope.payload validation.

Adding a new webhook event requires three coordinated edits:
    1. New `*Payload(BaseModel)` class above.
    2. New entry in `WebhookEvent`.
    3. New entry in `_PAYLOAD_BY_EVENT`.
The contract test `test_payload_dispatch_covers_every_event` enforces
that every `WebhookEvent` member has a `_PAYLOAD_BY_EVENT` entry so the
implementer cannot land a partial update.
"""


SUPPORTED_SCHEMA_VERSIONS: list[int] = [1]
"""Schema versions the KG service accepts on `/webhook`.

When bumping the contract: append the new version here in the SAME PR
that teaches KG to handle the new payload shape; let that PR ride out at
least one release before any PR teaches Core to emit the new version.
This guarantees KG accepts the new envelope BEFORE Core can possibly
send it, eliminating the rolling-deploy race.
"""
