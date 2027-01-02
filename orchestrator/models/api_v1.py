# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Pydantic DTOs for the v1 web-client façade.

Stable wire contract consumed by ``clients/lumogis-web`` (and any other
first-party client). Two configuration profiles:

* Request DTOs use ``extra="forbid"`` so unknown fields surface as 422
  during development — codegen drift is loud, not silent.
* Response DTOs use ``extra="ignore"`` so the server can add new fields
  without breaking older clients.

Auth DTOs are **re-exported** from :mod:`orchestrator.models.auth` so
codegen consumes a single source of truth (see plan
``cross_device_lumogis_web`` §Pydantic models / SELF-REVIEW R3 — earlier
plan rounds defined a parallel `LoginRequest`/`LoginResponse`/`UserDTO`
that drifted from the shipped models).

The audit list reuses the actual DB shape returned by
:func:`orchestrator.actions.audit.get_audit` (a row-per-`audit_log`-row
dict). A dedicated :class:`AuditEntryDTO` Pydantic model is exposed so
the OpenAPI snapshot has a stable schema component named ``AuditEntry``
(per plan §Data contracts → ``AuditListResponse``).
"""

from __future__ import annotations

from datetime import date
from datetime import datetime
from enum import Enum
from typing import Annotated
from typing import Any
from typing import Dict
from typing import List
from typing import Literal
from typing import Optional
from typing import Union
from uuid import UUID

from models.auth import AckOk as AckOk  # noqa: F401 — re-export
from models.auth import AdminUserPasswordResetRequest as AdminUserPasswordResetRequest  # noqa: F401
from models.auth import LoginRequest as LoginRequest  # noqa: F401 — re-export
from models.auth import LoginResponse as LoginResponse  # noqa: F401 — re-export
from models.auth import MePasswordChangeRequest as MePasswordChangeRequest  # noqa: F401
from models.auth import UserPublic as UserDTO  # noqa: F401 — re-export under SPA-friendly alias
from models.browser import ActiveSearch
from models.chat_actions import Proposal
from models.facts import FactRefDTO
from models.research import ActiveResearch
from pydantic import AnyHttpUrl
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import field_validator
from pydantic import model_validator

# Base configs — see module docstring.
_REQ = ConfigDict(extra="forbid", str_strip_whitespace=True)
_RES = ConfigDict(extra="ignore")


# ── Chat ─────────────────────────────────────────────────────────────


class ChatMessageDTO(BaseModel):
    model_config = _REQ
    role: Literal["system", "user", "assistant"]
    content: str = Field(max_length=64_000)


class DocumentCitationDTO(BaseModel):
    model_config = _RES
    chunk_index: int | None = None
    file_path: str
    score: float
    score_kind: str
    # LUM-1015: the library document this caller may open (None = cannot open), and the
    # opening text of the cited chunk (None whenever document_id is None).
    document_id: int | None = None
    snippet: str | None = None
    # LUM-972: the page(s) the cited chunk came from (1-based; absent when unknown).
    page_start: int | None = None
    page_end: int | None = None
    # LUM-1037: whose file this is, for the reader; never stored. None = not counted.
    whose: Literal["yours", "household"] | None = None


ChatRouteReason = Literal[
    "local_first",
    "too_long_for_local",
    "kept_local:email",
    "kept_local:photo",
    "kept_local:history",
    "kept_local:memory",
    "kept_local:unlabelled",
    "kept_local:money",
    "kept_local:id_document",
    "ask_online",
    "named_model",
    "local_only_policy",
    "no_cloud_model",
    "privacy_fallback",
    "approved_cleaned",
    "no_local_model",
]


class ChatRouteDTO(BaseModel):
    """LUM-878: where an answer was made. No text, paths or ids."""

    model_config = _RES
    # ``cleaned`` (LUM-1126): online, as text with names and numbers hidden that was approved.
    path: Literal["local", "cloud", "cleaned"]
    # True when the member chose Auto (``model`` is then the model Auto used).
    auto: bool
    # The model that answered (after any privacy fallback).
    model: str
    reasons: List[ChatRouteReason]
    # A piece Auto keeps on this computer (a filed email, a photo, ...) went online raw,
    # by the member's own choice of model.
    kept_local_sent: bool
    # LUM-1126: names and numbers hidden in the text that was sent (``cleaned`` only).
    hidden_items: int = 0


class EntryRefDTO(BaseModel):
    """LUM-1037: a name in an answer that links to an entry the reader can open."""

    model_config = _RES
    entity_id: str
    text: str = Field(max_length=200)


class WebSourceDTO(BaseModel):
    """A web page whose text reached the model on a searched turn (LUM-56)."""

    model_config = _RES
    url: str = Field(max_length=2048)
    title: str = Field(max_length=200)
    host: str = Field(max_length=253)


class LumogisChatExtensions(BaseModel):
    model_config = _RES
    context_citations: List[DocumentCitationDTO] = []
    privacy: dict | None = None
    # LUM-994: ids of the saved turn (non-stream responses; the SSE first chunk carries
    # the same object) when the request named a ``conversation_id``.
    conversation: dict | None = None
    # LUM-1017: what this turn did with each attachment it carried (current turn only).
    attachments: List[ChatAttachmentTurnInfo] | None = None
    # LUM-878: where this answer was made (Lumogis Web route; the SSE first chunk carries
    # the same object).
    route: ChatRouteDTO | None = None
    # LUM-1037: names of entries the asker can see, found in the finished answer (non-stream
    # responses of a saved turn; the SSE sends the same list on its last model-side chunk).
    entities: List[EntryRefDTO] | None = None
    # LUM-56: the web pages whose text reached the model (a searched turn only; ``None``
    # when empty). The SSE first chunk carries the same list.
    web_sources: List[WebSourceDTO] | None = None


class ChatCompletionRequest(BaseModel):
    model_config = _REQ
    model: str = Field(default="claude", max_length=64)
    messages: List[ChatMessageDTO] = Field(min_length=1, max_length=200)
    stream: bool = True
    document_id: int | None = Field(
        default=None,
        description=(
            "Retired. A request that sets it is refused with 422 document_chat_removed; "
            "attach the document with POST /api/v1/chat/attachments/library and send its "
            "attachment id instead."
        ),
    )
    # LUM-994 — save this turn in the chat ``conversation_id``. UUID strings, the
    # route validates them. ``user_message_id`` is required with ``conversation_id``;
    # ``after_message_id`` (the last saved message the client had) is the stale-view
    # guard and is only valid with them. Without ``conversation_id`` nothing is saved.
    conversation_id: str | None = Field(default=None, max_length=36)
    user_message_id: str | None = Field(default=None, max_length=36)
    after_message_id: str | None = Field(default=None, max_length=36)
    # LUM-1015 — the saved *user* message this turn replaces (regenerate, edit and
    # resend, Retry of a saved question). Core deletes it and every later row of the
    # chat, then saves this turn's question and answer. Needs conversation_id,
    # user_message_id and after_message_id, and a streamed response. LUM-1014 will turn
    # this into a sibling.
    replaces_message_id: str | None = Field(default=None, max_length=36)
    # LUM-1017 — files and photos attached in this chat (ids from ``POST
    # /chat/attachments``). Needs ``conversation_id``; each item is a UUID, and the route
    # validates them and rejects duplicates.
    attachment_ids: list[str] = Field(default_factory=list, max_length=10)
    # LUM-878 — "Ask online": answer this Auto turn through the online model. Only with
    # ``model: "auto"`` (422 ``route_hint_requires_auto`` otherwise); ignored when the
    # member or the household is local only.
    route_hint: Literal["cloud"] | None = None
    # An unsaved chat holds an answer a model on this computer wrote. Then Auto does not
    # go online when the home has no local model any more.
    history_from_home: bool | None = Field(default=None, strict=True)
    # LUM-1040 — file a NEW saved chat in this project (a UUID of a project the member can
    # see). Needs ``conversation_id``; an existing chat keeps its stored project.
    project_id: str | None = Field(default=None, max_length=36)
    # LUM-56 — search the web for this message. Per message sent while the chat's toggle is
    # on; ignored when web search is off or the member's privacy level does not allow online
    # lookups (the answer then shows a not-run step), never a 4xx because of web search's
    # state. A real boolean: "yes" and 1 are refused (422), like the other consent flags.
    web_search: bool = Field(default=False, strict=True)
    # LUM-1042 — the member is talking (voice mode): Core asks for a short spoken-style answer.
    # Saved like any turn. A real boolean: "yes" and 1 are refused (422).
    voice: bool = Field(default=False, strict=True)
    # LUM-1211 — "Answer at home": Core starts no price check in the member's browser for this
    # turn. A real boolean: "yes" and 1 are refused (422).
    # LUM-1229: no online model answers this turn, and Auto keeps the chat at home afterwards.
    stay_home: bool = Field(default=False, strict=True)
    # LUM-48 — research this message on the web and write a report. Core answers itself;
    # no model online takes part. Ignored with ``stay_home``.
    research: bool = Field(default=False, strict=True)


class ChatCompletionResponse(BaseModel):
    """Non-streaming response shape for ``POST /api/v1/chat/completions``."""

    model_config = _RES
    id: str
    model: str
    message: ChatMessageDTO
    finished_at: datetime
    lumogis: LumogisChatExtensions | None = None


CleanedStayHomeReason = Literal[
    "health",
    "money_paper",
    "id_document",
    "too_long",
    "no_online_model",
    "cleaner_off",
    "cleaner_unavailable",
    "cleaner_busy",
    "names_unavailable",
    "labels_unavailable",
    "check_failed",
]


class CleanedQuestionRequest(BaseModel):
    """LUM-1126: ask for a preview of a question with names and numbers hidden.

    Exactly one of ``question`` (a new one) and ``question_message_id`` (a saved question of
    ``conversation_id``, asked again online). For a chat that is not saved send its turns in
    ``history`` and one ``temporary_chat_id`` (a UUID) for the whole chat, so that a person
    keeps the same label. For a saved chat Core reads the turns itself.
    """

    model_config = _REQ
    model: str = Field(default="auto", max_length=64)
    question: str | None = Field(default=None, min_length=1, max_length=100_000)
    question_message_id: str | None = Field(default=None, max_length=36)
    conversation_id: str | None = Field(default=None, max_length=36)
    temporary_chat_id: str | None = Field(default=None, max_length=36)
    history: List[ChatMessageDTO] = Field(default_factory=list, max_length=200)
    attachment_ids: list[str] = Field(default_factory=list, max_length=10)


class CleanedPart(BaseModel):
    """One part of the text, as it would be sent. ``source`` is shown to the member only."""

    model_config = _RES
    id: str
    kind: Literal["earlier", "extract", "question"]
    role: Literal["user", "assistant"]
    source: str | None = None
    text: str


class CleanedItem(BaseModel):
    """A hidden (or shown again) name or number and what is behind it."""

    model_config = _RES
    label: str
    value: str
    type: str
    # Hidden only to be safe.
    unsure: bool
    # False for ID, bank and card numbers: they never go online.
    can_show: bool
    shown: bool


class CleanedLeftOut(BaseModel):
    """An earlier turn or a passage that stays at home, and why."""

    model_config = _RES
    kind: Literal["earlier", "extract"]
    reason: Literal["health", "money_paper", "id_document", "photo", "unsure"]
    source: str | None = None


class CleanedPreview(BaseModel):
    """Exactly what would be sent (``system`` and ``text``). ``digest`` approves it."""

    model_config = _RES
    id: str
    model: str
    digest: str
    system: str
    text: str
    hidden_items: int
    expires_in_s: int
    parts: list[CleanedPart]
    items: list[CleanedItem]


class CleanedQuestionResponse(BaseModel):
    """``ready`` with a preview, ``stays_home`` with a reason, or ``core_command``."""

    model_config = _RES
    # "core_command" (LUM-1211): Core answers the question itself; send it the ordinary way.
    state: Literal["ready", "stays_home", "core_command"]
    reason: CleanedStayHomeReason | None = None
    left_out: list[CleanedLeftOut] = Field(default_factory=list)
    preview: CleanedPreview | None = None


class CleanedChange(BaseModel):
    """The member's choices, always the whole wanted state (an empty list undoes)."""

    model_config = _REQ
    show: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=500)
    hide: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=200
    )
    remove: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=50)


class CleanedSend(BaseModel):
    """Approve the preview with this ``digest`` and send it.

    A saved chat needs a new ``user_message_id`` and, once it has messages,
    ``after_message_id``, like ``POST /chat/completions``.
    """

    model_config = _REQ
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    user_message_id: str | None = Field(default=None, max_length=36)
    after_message_id: str | None = Field(default=None, max_length=36)


class CleanedSentItem(BaseModel):
    model_config = _RES
    label: str
    value: str
    type: str


class CleanedSentResponse(BaseModel):
    """What one answer sent online, for its owner only."""

    model_config = _RES
    model: str
    sent_at: datetime
    system: str
    text: str
    items: list[CleanedSentItem]


class HiddenNames(BaseModel):
    """``GET`` and ``PUT /api/v1/hidden-names``: one person per line, other names after commas."""

    model_config = _REQ
    names: list[str]


class ChatFollowUpsRequest(BaseModel):
    """LUM-1041 — the latest answer's model, question and answer, from this member's browser."""

    model_config = _REQ
    model: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=1, max_length=8_000)
    answer: str = Field(min_length=1, max_length=32_000)


class ChatFollowUpsResponse(BaseModel):
    """LUM-1041 — at most three follow-up questions; empty on any failure. Never stored.

    ``skipped: "slow_model"`` is reserved: Core sends it only while the slow-model rule
    is on.
    """

    model_config = _RES
    suggestions: list[str] = Field(default_factory=list, max_length=3)
    skipped: Literal["slow_model", "rate_limited"] | None = None


# LUM-881. The only Python declaration of the vocabulary; ``config.py`` imports
# it under ``TYPE_CHECKING`` and the Web mirrors it in ``api/models.ts``
# (``MODEL_DISABLED_REASONS``), tied to the OpenAPI snapshot by a Vitest.
ModelDisabledReason = Literal["privacy_mode", "optional_disabled", "no_credentials"]


class ModelDescriptor(BaseModel):
    model_config = _RES
    id: str
    label: str
    is_local: bool
    enabled: bool
    provider: str  # "anthropic" | "openai" | "ollama" | ...
    # LUM-881. ``None`` iff ``enabled``. ``"privacy_mode"`` only when the model
    # would otherwise be usable — a model with no key reads ``"no_credentials"``
    # whatever the privacy mode (see ``config.model_disabled_reason``).
    # Consumers (LUM-877 task slots, LUM-169) should read this rather than
    # re-derive it. ``"no_credentials"`` also covers auth-on with no user and an
    # ``api_key_env`` with no registered ``llm_*`` connector
    # (``connector_for_api_key_env`` -> ``None``), which no key form can fix.
    disabled_reason: Optional[ModelDisabledReason] = None
    # LUM-1017. True when Core can send this model an image (``models.yaml`` ``vision`` key, or
    # Ollama's own ``capabilities`` for a pulled model). Lumogis Web may offer photos on it.
    accepts_images: bool = False
    # LUM-1047. ``models.yaml`` ``subscription: true``: reached through a subscription plan, not
    # per-token. Lumogis Web groups it under "Subscription". Display only; not an availability or
    # privacy signal.
    subscription: bool = False
    # A downloaded copy of the former small model. A person may pick it; no page does.
    retired: bool = False


class ModelsResponse(BaseModel):
    model_config = _RES
    models: List[ModelDescriptor]
    # LUM-1061. The one answer to "which model does a new chat start with". A
    # configured model, not necessarily usable by this caller (keys are per person):
    # the client starts on it only when its descriptor is ``enabled``.
    default_model_id: Optional[str] = Field(
        default=None,
        description="The household default model for new chats; null when no model is configured.",
    )
    # LUM-878: "Ask online" can be offered under a local Auto answer (cloud allowed for
    # this member and an online model usable).
    auto_can_go_online: bool = False
    # Auto works, but only online: this home has no local model.
    auto_online_only: bool = False
    # "none": this member has no chat model at all. "slow" (admins): this computer no
    # longer has what the standard model needs.
    model_notice: Literal["none", "slow"] | None = None
    # LUM-1126: online models that can be asked with a preview (names and numbers hidden, text
    # approved). Empty when that is switched off, not allowed at the member's level, or the
    # text cleaner is off.
    cleaned_models: List[str] = Field(default_factory=list)


class HouseholdDefaultModelRequest(BaseModel):
    model_config = _REQ
    model_id: str = Field(min_length=1, max_length=200)


class HouseholdDefaultModelResponse(BaseModel):
    model_config = _RES
    default_model_id: str


# ── Memory / search ──────────────────────────────────────────────────


class TextSpan(BaseModel):
    """A highlighted part of a text: Unicode code-point offsets, end exclusive."""

    model_config = _RES
    # The descriptions land in the OpenAPI document, so other clients see the unit.
    start: int = Field(ge=0, description="Unicode code-point offset (not UTF-16 units), inclusive.")
    end: int = Field(ge=0, description="Unicode code-point offset (not UTF-16 units), exclusive.")


class MemorySearchHit(BaseModel):
    model_config = _RES
    id: str
    score: float
    title: Optional[str] = None
    # Raw passage text (Markdown kept), at most 2,000 characters. Clients show `excerpt`
    # and keep `snippet` for the full passage.
    snippet: str = Field(max_length=2_000)
    source: Optional[str] = None
    created_at: Optional[datetime] = None
    scope: Literal["personal", "shared", "system"] = "personal"
    owner_user_id: Optional[str] = None
    excerpt: str = Field(
        default="",
        description=(
            "Plain text (Markdown removed): a window of snippet around the searched words, "
            "at most 160 code points plus a leading and trailing '…' when cut. Empty when "
            "the server could not make one."
        ),
    )
    highlights: list[TextSpan] = Field(
        default_factory=list, description="Where the searched words are in excerpt."
    )


class MemorySearchResponse(BaseModel):
    model_config = _RES
    hits: List[MemorySearchHit]
    degraded: bool = False
    reason: Optional[str] = None  # e.g. "embedder_not_ready", "vector_store_unavailable"


class RecentSession(BaseModel):
    model_config = _RES
    session_id: str
    summary: str
    ended_at: datetime


class RecentSessionsResponse(BaseModel):
    model_config = _RES
    sessions: List[RecentSession]


# ── KG ───────────────────────────────────────────────────────────────


class EntityCard(BaseModel):
    model_config = _RES
    entity_id: str
    name: str
    type: Optional[str] = None
    aliases: List[str] = []
    summary: Optional[str] = None
    sources: List[str] = []
    scope: Literal["personal", "shared", "system"] = "personal"
    owner_user_id: Optional[str] = None
    # LUM-581 — household entity sharing. Additive + defaulted (non-breaking).
    # Mirrors the LUM-157 cross-resource share contract so one share UI works
    # uniformly across resources, but entity publish is synchronous (single
    # Qdrant point, no background job) — only ``personal``/``shared`` occur, no
    # transient ``sharing``/``unsharing``/``partial`` states. ``is_shared`` is a
    # derived convenience; ``is_owner`` gates the interactive toggle (the server
    # fetch guard on the publish route is the real boundary).
    share_status: Literal["personal", "shared"] = "personal"
    is_owner: bool = True
    # LUM-161 — optimistic-concurrency token for ``PATCH /kg/entities/{id}``.
    # Additive; ``None`` only where a row has no ``version`` column value.
    version: Optional[int] = None
    # LUM-966 — the caller hid this (another member's shared) entry from her own
    # view. Only the full card (``GET /kg/entities/{id}``) is authoritative;
    # search stubs never carry it.
    hidden: bool = False

    @property
    def is_shared(self) -> bool:
        return self.share_status == "shared"


class EntitySearchResponse(BaseModel):
    model_config = _RES
    entities: List[EntityCard]


# ── KG: "What Lumogis knows" browser (LUM-161) ───────────────────────

EntityKind = Literal["person", "org", "project", "concept", "other"]


class EntityListItem(BaseModel):
    model_config = _RES
    entity_id: str
    name: str
    type: Optional[str] = None  # raw entity_type
    kind: EntityKind
    aliases: List[str] = []  # first 5 stored aliases (the list shows up to 3)
    alias_count: int = 0  # total stored aliases
    scope: Literal["personal", "shared", "system"] = "personal"
    share_status: Literal["personal", "shared"] = "personal"
    is_owner: bool = True
    # Items that mention the entry and still exist (not the extraction-pass
    # column ``entities.mention_count``). ``None`` unless the caller owns the row:
    # another member's counts and dates are not exposed (LUM-161 Decision 7).
    mention_count: Optional[int] = None
    last_mentioned_at: Optional[datetime] = None


class EntityKindCounts(BaseModel):
    model_config = _RES
    person: int = 0
    org: int = 0
    project: int = 0
    concept: int = 0
    other: int = 0


class EntityListResponse(BaseModel):
    model_config = _RES
    entities: List[EntityListItem]
    counts: EntityKindCounts  # all filters except ``kind``
    total: int  # all filters incl. ``kind`` (for paging)


# Only kinds a shipping writer of ``entity_relations`` produces (DOCUMENT from
# ingest, SESSION from session end, MEMORY from the MCP write tools, NOTE from
# "Learn from this note"). Add a voice-memo kind here when a writer emits AUDIO
# evidence — considered, not filed (LUM-161).
MentionKind = Literal["document", "chat", "ai_tool", "note"]


class EntityMention(BaseModel):
    model_config = _RES
    kind: MentionKind
    ref_id: str  # file_index.id / session_id the VIEWER can open; evidence_id for ai_tool
    title: str  # <= 120 chars
    mentioned_at: datetime  # entity_relations.created_at


class EntityMentionCounts(BaseModel):
    model_config = _RES
    document: int = 0
    chat: int = 0
    ai_tool: int = 0
    note: int = 0


class EntityMentionsResponse(BaseModel):
    model_config = _RES
    mentions: List[EntityMention]
    counts: EntityMentionCounts
    total: int


# Kinds of item that can connect two entries. AI-tool additions are not items a
# member can open, so they never connect entries (LUM-196).
ConnectionItemKind = Literal["document", "chat", "note"]


class EntityConnectionCounts(BaseModel):
    model_config = _RES
    document: int = 0
    chat: int = 0
    # Notes are owner-only items, and both entries' relations on a note belong to
    # the note's owner, so this is 0 unless the viewer owns the head entry.
    note: int = 0


class EntityConnectionExample(BaseModel):
    model_config = _RES
    kind: ConnectionItemKind
    ref_id: str  # file_index.id / session_id / captures.id the VIEWER can open
    title: str  # <= 120 chars, same as "Mentioned in"
    # When Lumogis recorded both entries on this item: the later of the two
    # entity_relations.created_at. Not the item's own date (a re-import moves it).
    shared_at: datetime


class EntityConnection(BaseModel):
    model_config = _RES
    # The row the viewer sees and Web links to: for the owner, their own source
    # row even when a household copy exists; for anyone else, the household copy.
    entity_id: str
    name: str
    type: Optional[str] = None  # raw entity_type
    kind: EntityKind
    shared: EntityConnectionCounts
    total_shared: int  # distinct items, = sum of shared
    last_shared_at: Optional[datetime] = None  # max(shared_at) over the shared items
    examples: List[EntityConnectionExample]  # <= 3, by shared_at newest first


class EntityConnectionsResponse(BaseModel):
    model_config = _RES
    connections: List[EntityConnection]
    total: int  # connections before the cap
    truncated: bool  # total > len(connections)


# ── KG: the map of entries ───────────────────────────────────────────

MapItemKind = Literal["document", "chat", "note"]


class MapEntry(BaseModel):
    model_config = _RES
    id: str
    name: str
    kind: EntityKind
    aliases: List[str] = Field(default_factory=list)  # first five, as in the list
    x: Optional[int] = None  # None until a place is saved
    y: Optional[int] = None


class MapItem(BaseModel):
    model_config = _RES
    kind: MapItemKind
    ref_id: str  # file_index.id / session_id / captures.id the VIEWER can open
    title: str  # <= 120 chars, same as "Mentioned in"
    read_at: datetime  # when Lumogis read it (latest relation), not a date in the item
    entries: List[int]  # positions in KnowledgeMapResponse.entries, ascending, never empty


class KnowledgeMapResponse(BaseModel):
    model_config = _RES
    entries: List[MapEntry]  # most mentioned first
    items: List[MapItem]  # newest first
    entries_total: int  # entries with at least one item the viewer can open
    items_total: int


class NewEntry(BaseModel):
    model_config = _RES
    id: str  # the row the viewer sees, as MapEntry.id
    name: str
    kind: EntityKind
    items: int  # documents, chats and notes the viewer can open that mention it
    source_kind: MapItemKind
    # The item it was first found in, <= 120 chars; None: an untitled chat or note.
    source_title: Optional[str] = None
    found_at: datetime  # when Lumogis read that item, not a date in it


class NewEntryCompanion(BaseModel):
    model_config = _RES
    id: str
    name: str


class NewEntriesResponse(BaseModel):
    model_config = _RES
    total: int
    counts: EntityKindCounts
    entries: List[NewEntry]  # at most 20, the highlight first
    appears_with: List[NewEntryCompanion]  # up to 3 entries found with the first one


class MapPlace(BaseModel):
    model_config = _REQ
    id: UUID
    x: int = Field(ge=-1_000_000, le=1_000_000)
    y: int = Field(ge=-1_000_000, le=1_000_000)


class MapPlacesRequest(BaseModel):
    """``PUT /api/v1/kg/map/places``. ``replace`` forgets the caller's places first."""

    model_config = _REQ
    places: List[MapPlace] = Field(max_length=3000)
    replace: bool = False


_EntityAlias = Annotated[str, Field(min_length=1, max_length=256)]


class EntityEditRequest(BaseModel):
    """``PATCH /api/v1/kg/entities/{id}`` — rename + other-name deltas (LUM-161), or kind (LUM-967).

    One change at a time: ``entity_type`` alone, or the name / other-name fields.
    ``entity_type`` is validated in the service (PERSON|ORG|PROJECT|CONCEPT,
    case-insensitive) so every domain 422 keeps the same body shape.

    Alias changes are *deltas* applied to the locked row, never a replacement
    list (an alias added by extraction while the dialog was open survives).
    "Nothing to change" is checked in the route, so every domain 422 has the
    same ``{"detail": {"error", "code"}}`` body shape.
    """

    model_config = _REQ
    name: Optional[str] = Field(default=None, min_length=1, max_length=256)
    aliases_add: List[_EntityAlias] = Field(default_factory=list, max_length=50)
    # Removals are bounded by what is stored; an entry can hold more than 50 other
    # names after a merge (LUM-1024).
    aliases_remove: List[_EntityAlias] = Field(default_factory=list, max_length=1000)
    entity_type: Optional[str] = Field(default=None, min_length=1, max_length=32)
    version: int = Field(ge=1)


# ── Approvals ────────────────────────────────────────────────────────


class RiskTier(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"
    hard_limit = "hard_limit"


class DeniedActionItem(BaseModel):
    """Surfaced from ``action_log WHERE allowed=false``."""

    model_config = _RES
    kind: Literal["denied_action"] = "denied_action"
    action_log_id: int
    connector: str
    action_type: str
    risk_tier: RiskTier
    input_summary: Optional[str] = None
    occurred_at: datetime
    elevation_eligible: bool
    suggested_action: Literal[
        "set_connector_do",
        "elevate_action_type",
        "explain_only",
    ]


class ElevationCandidateItem(BaseModel):
    """Surfaced from ``routine_do_tracking`` rows that have hit the threshold."""

    model_config = _RES
    kind: Literal["elevation_candidate"] = "elevation_candidate"
    connector: str
    action_type: str
    approval_count: int
    risk_tier: RiskTier
    elevation_eligible: bool


PendingApprovalItem = Annotated[
    Union[DeniedActionItem, ElevationCandidateItem],
    Field(discriminator="kind"),
]


class PendingApprovalsResponse(BaseModel):
    model_config = _RES
    pending: List[PendingApprovalItem]


class ConnectorModeRequest(BaseModel):
    model_config = _REQ
    mode: Literal["ASK", "DO"]


class ConnectorModeResponse(BaseModel):
    model_config = _RES
    connector: str
    mode: Literal["ASK", "DO"]


class ElevateRequest(BaseModel):
    model_config = _REQ
    connector: str = Field(min_length=1, max_length=128)
    action_type: str = Field(min_length=1, max_length=128)


class ElevateResponse(BaseModel):
    model_config = _RES
    connector: str
    action_type: str
    elevated: Literal[True] = True


class ProposalExecuteWireResponse(BaseModel):
    """Wire shape aligned with ``ActionResult`` for proposal execute."""

    model_config = _RES
    success: bool
    output: str
    error: Optional[str] = None
    reverse_token: Optional[str] = None
    # Machine failure token (e.g. "no_drafts_folder") so a client can branch on
    # the failure kind without matching the human ``error`` string (LUM-652).
    code: Optional[str] = None


# ── Proposal producer (Ask/Do create + approve, LUM-623) ─────────────


class ProposalCreateRequest(BaseModel):
    """Create an Ask/Do proposal. ``payload`` is validated against the action's
    own ``input_model`` server-side (per-action, ``extra="forbid"``)."""

    model_config = _REQ
    action_name: str
    payload: dict = {}


class ProposalCreateResponse(BaseModel):
    model_config = _RES
    proposal_id: int
    status: str
    # Display-only, non-authoritative: lets a confirm card badge a first-contact
    # send immediately after create. The executor gate (_resolve_force_ask) is the
    # security truth — this is only the UI hint (LUM-652).
    first_contact: bool = False


class ProposalApproveResponse(BaseModel):
    model_config = _RES
    proposal_id: int
    status: str


class ProposalCancelResponse(BaseModel):
    """A user-abandoned proposal moved ``pending → rejected`` (LUM-682)."""

    model_config = _RES
    proposal_id: int
    status: str


class PendingProposalItem(BaseModel):
    model_config = _RES
    proposal_id: int
    action_name: str
    payload: dict = {}
    status: str
    created_at: Optional[datetime] = None
    # Display-only first-contact hint (LUM-652); fails closed at the mapping layer.
    first_contact: bool = False


class PendingProposalsResponse(BaseModel):
    model_config = _RES
    proposals: list[PendingProposalItem] = []


# ── Failed-send recovery (LUM-793) ───────────────────────────────────


class RecoverableAttachments(BaseModel):
    """What the recovery row may truthfully say about attachments.

    ``count`` is read from ``email_attachment_staged``, **never** from the
    payload: the payload records what was attached at compose time and never
    changes, while the sweep deletes files behind it. ``expires_at`` is when the
    grace period ends, so the UI can say "available until Sat" rather than
    implying the files are permanent.
    """

    model_config = _RES
    count: int = 0
    available: bool = False
    expires_at: Optional[datetime] = None


class RecoverableSendItem(BaseModel):
    model_config = _RES
    proposal_id: int
    action_name: str
    to: list[str] = []
    subject: str = ""
    body: str = ""
    failed_at: Optional[datetime] = None
    error: Optional[str] = None
    # 'sent' | 'partially_sent' | 'not_sent' | 'unknown'. A plain str rather than
    # an enum to match the rest of this façade, and because the resolver is the
    # single writer of these values.
    outcome: str = "unknown"
    sent_at: Optional[datetime] = None
    delivered_to: list[str] = []
    refused: list[str] = []
    attachments: RecoverableAttachments = RecoverableAttachments()


class RecoverableSendsResponse(BaseModel):
    model_config = _RES
    items: list[RecoverableSendItem] = []


class RecoverySaveDraftResponse(BaseModel):
    model_config = _RES
    proposal_id: int
    success: bool
    error: Optional[str] = None
    code: Optional[str] = None
    # Staged ids stripped because their files were swept. A draft is recoverable
    # by definition, so recovery writes it and SAYS what was dropped rather than
    # refusing — the all-or-nothing rule that governs a *send* does not transfer.
    attachments_dropped: int = 0


class RecoveryDismissResponse(BaseModel):
    model_config = _RES
    proposal_id: int
    status: str


# ── Audit ────────────────────────────────────────────────────────────


class AuditEntryDTO(BaseModel):
    """Wire shape for one row of ``audit_log``.

    Mirrors the dict returned by
    :func:`orchestrator.actions.audit.get_audit` (see migration 016 +
    shipped column set: ``id, action_name, connector, mode, input_summary,
    result_summary, reverse_token, reverse_action, executed_at,
    reversed_at``). Schema component is named ``AuditEntry`` so the
    OpenAPI snapshot remains stable for codegen — plan
    `cross_device_lumogis_web` §Data contracts → AuditListResponse.
    """

    model_config = ConfigDict(extra="ignore", from_attributes=True)
    # `from_attributes=True` lets handlers build via `AuditEntryDTO.model_validate(row)`
    # whether `row` is a dict (psycopg RealDictRow) or a dataclass instance.
    id: int
    action_name: str
    connector: str
    mode: str
    input_summary: Optional[str] = None
    result_summary: Optional[str] = None
    reverse_token: Optional[str] = None
    reverse_action: Optional[Any] = None
    executed_at: Optional[datetime] = None
    reversed_at: Optional[datetime] = None
    event_type: str = "audit.unknown"
    scope: str = "personal"
    source: Optional[str] = None
    description: Optional[str] = None


# Expose the schema under the bare name "AuditEntry" so the OpenAPI
# component matches the plan's contract wording without dragging the
# dataclass from `models.actions` (which is server-internal and lacks
# the DB-side fields like `id` and `reversed_at`).
AuditEntry = AuditEntryDTO


class AuditListResponse(BaseModel):
    model_config = _RES
    audit: List[AuditEntryDTO]
    total: int
    limit: int
    offset: int


class AuditReverseResponse(BaseModel):
    model_config = _RES
    status: Literal["reversed"] = "reversed"
    reverse_token: str


# ── Admin household-sharing governance (LUM-584) ─────────────────────


class AdminSharedItem(BaseModel):
    """One household shared item, admin view (LUM-584).

    ``resource_id`` is the **source** pk (``published_from``) the admin
    unshare route needs — admin-only provenance, never exposed on a
    non-admin route. ``source_owner_id`` names the sharing member.
    """

    model_config = _RES
    resource_type: Literal[
        "notes", "audio_memos", "sessions", "files", "entities", "signals", "projects"
    ]
    resource_id: str
    source_owner_id: Optional[str] = None
    label: Optional[str] = None
    #: The member who shared it was deleted (LUM-188): there is no private original, so
    #: unsharing deletes the item for good.
    owner_deleted: bool = False
    #: An admin can give the item to another member (only items of a deleted member).
    can_transfer: bool = False


class AdminSharedItemsResponse(BaseModel):
    model_config = _RES
    items: List[AdminSharedItem]


class AdminTransferRequest(BaseModel):
    """The member who gets a deleted member's shared item (LUM-188)."""

    model_config = ConfigDict(extra="forbid")
    user_id: str = Field(min_length=1, max_length=200)


class AdminTransferResult(BaseModel):
    model_config = _RES
    resource_type: str
    resource_id: str
    new_owner_id: str


class AdminUnshareResult(BaseModel):
    """Result of an admin retracting another member's share (LUM-584)."""

    model_config = _RES
    resource_type: str
    resource_id: str
    source_owner_id: Optional[str] = None
    unshared: bool = True


# ── Member's own shared items (LUM-583) ──────────────────────────────


class SharedItem(BaseModel):
    """One item the calling member has shared with the household (LUM-583).

    ``resource_type`` is the route segment for the unshare call, and
    ``resource_id`` is the source publish pk (``published_from``) the
    ``DELETE /api/v1/{resource_type}/{resource_id}/publish`` route expects.
    """

    model_config = _RES
    resource_type: Literal["notes", "audio_memos", "sessions", "files", "entities", "signals"]
    resource_id: str
    label: Optional[str] = None
    shared_at: Optional[datetime] = None


class SharedItemsResponse(BaseModel):
    model_config = _RES
    items: List[SharedItem]


# ── Notifications ────────────────────────────────────────────────────


class WebPushKeys(BaseModel):
    model_config = _REQ
    p256dh: str = Field(min_length=1, max_length=256)
    auth: str = Field(min_length=1, max_length=256)


class WebPushSubscriptionInput(BaseModel):
    model_config = _REQ
    endpoint: AnyHttpUrl
    keys: WebPushKeys
    user_agent: Optional[str] = Field(default=None, max_length=256)
    notify_on_signals: Optional[bool] = Field(
        default=None,
        description="Optional; omit to use defaults (false/new insert, unchanged on duplicate).",
    )
    notify_on_shared_scope: Optional[bool] = Field(
        default=None,
        description="Optional; omit to use defaults (true/new insert).",
    )


class WebPushSubscriptionEndpoint(BaseModel):
    """``DELETE …/notifications/subscriptions`` — the browser's own endpoint.

    In the body, never the address: the endpoint is a delivery secret and would
    end up in access logs. Same type as ``subscribe``, so both normalise alike.
    """

    model_config = _REQ
    endpoint: AnyHttpUrl


class WebPushSubscriptionCreated(BaseModel):
    model_config = _RES
    id: int
    already_existed: bool


class VapidPublicKeyResponse(BaseModel):
    model_config = _RES
    public_key: str


class WebPushSubscriptionPrefsPatch(BaseModel):
    """``PATCH …/notifications/subscriptions/{id}`` — at least one field required."""

    model_config = _REQ
    notify_on_signals: Optional[bool] = None
    notify_on_shared_scope: Optional[bool] = None

    @model_validator(mode="after")
    def _at_least_one(self) -> WebPushSubscriptionPrefsPatch:
        if self.notify_on_signals is None and self.notify_on_shared_scope is None:
            raise ValueError("at least one of notify_on_signals, notify_on_shared_scope required")
        return self


class WebPushSubscriptionRedacted(BaseModel):
    """Non-secret web push subscription row (GET / PATCH responses)."""

    model_config = _RES
    id: int
    endpoint_origin: str = Field(description="scheme + authority only — no path or secrets.")
    created_at: datetime
    last_seen_at: datetime
    last_error: Optional[str] = Field(default=None, max_length=520)
    user_agent: Optional[str] = Field(default=None, max_length=256)
    notify_on_signals: bool
    notify_on_shared_scope: bool


class WebPushSubscriptionsListResponse(BaseModel):
    model_config = _RES
    subscriptions: List[WebPushSubscriptionRedacted]


# ── Captures (Phase 5) ───────────────────────────────────────────────

# Shared tag constraint used by both create models.
_TagList = Annotated[
    Optional[List[Annotated[str, Field(min_length=1, max_length=64)]]],
    Field(default=None, description="At most 20 tags; each 1–64 chars."),
]


class CaptureTextRequest(BaseModel):
    """Backward-compatible alias body for ``POST /api/v1/captures/text``.

    The canonical create route (``POST /api/v1/captures``) accepts
    ``CaptureCreateRequest`` which also allows ``url`` and ``client_id``.
    Both routes share the same handler and response model (plan §12.4).
    """

    model_config = _REQ
    text: str = Field(min_length=1, max_length=32_000)
    title: Optional[str] = Field(default=None, max_length=256)
    scope: Literal["personal", "shared"] = "personal"
    tags: _TagList = None

    @model_validator(mode="after")
    def _cap_tag_count(self) -> "CaptureTextRequest":
        if self.tags is not None and len(self.tags) > 20:
            raise ValueError("at most 20 tags")
        return self


class CaptureCreateRequest(BaseModel):
    """Canonical body for ``POST /api/v1/captures``.

    Every field is optional: an empty note is valid (a photo or recording is
    attached before there are words). ``client_id`` is the wire name for the
    client-generated UUID stored as ``local_client_id`` in the DB —
    used for idempotent replay (plan §7, MVP freeze 2026-04-29).
    """

    model_config = _REQ
    text: Optional[str] = Field(default=None, max_length=32_000)
    title: Optional[str] = Field(default=None, max_length=256)
    url: Optional[str] = Field(default=None, max_length=2048)
    client_id: Optional[str] = Field(
        default=None,
        description="Client-generated UUID for idempotent replay (local_capture_id).",
    )
    tags: _TagList = None
    destination: Literal["personal", "family"] = Field(
        default="personal",
        description="'family' shares the note with the household as soon as it has words. "
        "Ignored when the request replays an earlier create.",
    )

    @model_validator(mode="after")
    def _cap_tag_count(self) -> "CaptureCreateRequest":
        if self.tags is not None and len(self.tags) > 20:
            raise ValueError("at most 20 tags")
        return self


class CapturePatchRequest(BaseModel):
    """Body for ``PATCH /api/v1/captures/{id}``.

    Any capture. ``in_chat`` switches the note in or out of chat and ``pinned``
    pins or unpins it; leave either out to keep it as it is (``null`` is
    rejected).
    """

    model_config = _REQ
    text: Optional[str] = Field(default=None, max_length=32_000)
    title: Optional[str] = Field(default=None, max_length=256)
    url: Optional[str] = Field(default=None, max_length=2048)
    tags: _TagList = None
    in_chat: Optional[bool] = None
    pinned: Optional[bool] = None

    @model_validator(mode="after")
    def _switches_are_never_null(self) -> "CapturePatchRequest":
        for name in ("in_chat", "pinned"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"'{name}' must be true or false")
        return self


class CaptureCreated(BaseModel):
    """Success response for capture create (``201 Created``).

    ``status`` is legacy: a new capture is ``indexed``. A replay reports the
    existing row's status.
    """

    model_config = _RES
    capture_id: str
    status: Literal["pending", "indexed"]


class CaptureAttachmentSummary(BaseModel):
    """Attachment metadata row — used in both list and detail responses."""

    model_config = _RES
    id: str
    attachment_type: Literal["image", "audio"]
    mime_type: str
    size_bytes: int
    original_filename: Optional[str] = None
    processing_status: Literal["stored", "failed"]
    created_at: datetime


class CaptureTranscriptSummary(BaseModel):
    """Transcript metadata row — attached to the detail view of a capture."""

    model_config = _RES
    id: str
    attachment_id: str
    transcript_status: Literal["pending", "processing", "complete", "failed", "unavailable"]
    transcript_text: Optional[str] = None
    transcript_provenance: Literal["server_stt", "mobile_local_stt", "mobile_direct_provider_stt"]
    language: Optional[str] = None
    confidence: Optional[float] = None
    created_at: datetime
    updated_at: datetime


LearnStatus = Literal["never", "learning", "learned", "changed", "failed"]


LinkState = Literal["waiting", "read", "not_read"]
# One vocabulary, six copies (page_quality.Reason, link_reader.ReadReason, this Literal, the
# SQL CHECK in 106-capture-links.sql, noteLinkWords.reasonSentence keys, and captures.RETRYABLE
# a subset of it): test_reason_vocabulary_parity keeps them equal.
LinkReason = Literal[
    "privacy_level",
    "refused",
    "unreachable",
    "too_large",
    "not_a_page",
    "bot_challenge",
    "login_wall",
    "cookie_wall",
    "error_page",
    "needs_javascript",
    "too_little_text",
    "busy",
    "failed",
    "private_link",
]


class CaptureLinkSummary(BaseModel):
    """One link saved in a note and what Core made of the page behind it (LUM-1102).

    ``can_retry`` is computed by the server; clients show "Read the page" only when it
    is true and must not work it out themselves. Page text is never in an API response.
    """

    model_config = _RES
    id: str
    url: str = Field(max_length=2048)
    state: LinkState
    reason: Optional[LinkReason] = None  # set only when state == "not_read"
    page_title: Optional[str] = Field(default=None, max_length=300)
    page_site: Optional[str] = Field(default=None, max_length=200)
    page_published: Optional[date] = None
    can_retry: bool = False


class CaptureLinksReadResponse(BaseModel):
    """Answer to ``POST /api/v1/captures/{id}/links/{link_id}/read``."""

    model_config = _RES
    status: Literal["queued", "nothing_to_read", "privacy_level"]


class CaptureDetail(BaseModel):
    """Full capture row with nested attachment and transcript summaries.

    Returned by ``GET /api/v1/captures/{id}``, ``PATCH …``, and
    ``POST …/index`` (plan §12.4).

    ``status`` is legacy: every capture is ``indexed`` since LUM-977 step 2a.
    ``in_chat`` says whether chat may use the note; ``recall_state`` is
    ``catching_up`` while chat does not yet match the saved note.
    ``learn_status`` is "Learn from this note": the server computes it, and clients
    must not work out "changed" themselves (it covers transcripts and the URL).
    """

    model_config = _RES
    id: str
    status: Literal["pending", "failed", "indexed"]
    capture_type: Literal["text", "url", "photo", "voice", "mixed"]
    title: Optional[str] = None
    text: Optional[str] = None
    url: Optional[str] = None
    tags: Optional[List[str]] = None
    note_id: Optional[str] = None
    source_channel: str
    last_error: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    captured_at: Optional[datetime] = None
    indexed_at: Optional[datetime] = None
    in_chat: bool = True
    recall_state: Literal["current", "catching_up"] = "current"
    pinned: bool = False
    learn_status: LearnStatus = "never"
    learned_at: Optional[datetime] = None  # last successful Learn
    attachments: List[CaptureAttachmentSummary] = []
    transcripts: List[CaptureTranscriptSummary] = []
    # LUM-1102: the links the note holds (at most three) and what became of their pages.
    links: List[CaptureLinkSummary] = []
    # A ``note_links`` job for this note is pending or running; clients poll on it.
    links_pending: bool = False


class CaptureListItem(BaseModel):
    """Summary row for ``GET /api/v1/captures`` list (no nested children)."""

    model_config = _RES
    id: str
    status: Literal["pending", "failed", "indexed"]
    capture_type: Literal["text", "url", "photo", "voice", "mixed"]
    title: Optional[str] = None
    text: Optional[str] = None
    url: Optional[str] = None
    # LUM-606: surfaced so the inbox can show why a failed capture failed
    last_error: Optional[str] = None
    in_chat: bool = True
    recall_state: Literal["current", "catching_up"] = "current"
    pinned: bool = False
    learned: bool = False  # learned at least once; "changed" shows on the note only
    attachment_count: int = 0
    transcript_count: int = 0
    # LUM-1102: the first read link's page title, and a quiet mark when no link was read
    # and one failed for a reason other than the privacy level.
    link_page_title: Optional[str] = None
    link_not_read: bool = False
    created_at: datetime
    updated_at: datetime


class NoteLearnResponse(BaseModel):
    """Answer to ``POST /api/v1/captures/{id}/learn``.

    ``unavailable`` = no model may read the member's notes; clients say Learn is not
    available, it is not an error.
    """

    model_config = _RES
    status: Literal["queued", "pending", "up_to_date", "empty", "unavailable"]


class CaptureListResponse(BaseModel):
    """Paginated list response for ``GET /api/v1/captures``."""

    model_config = _RES
    captures: List[CaptureListItem]
    total: int
    limit: int
    offset: int


class OlderNotesOffer(BaseModel):
    """Notes from before notes went into chat by themselves.

    ``GET``: how many are still on offer. ``POST``: how many the answer changed.
    """

    model_config = _RES
    count: int


class OlderNotesAnswer(BaseModel):
    """The member's one-time answer to the older-notes offer."""

    model_config = _REQ
    use_in_chat: bool


class CaptureTranscribeRequest(BaseModel):
    """Body for ``POST /api/v1/captures/{id}/transcribe``.

    ``attachment_id`` targets a specific audio attachment; omit to
    transcribe all pending audio attachments on the capture (plan §12.4).
    """

    model_config = _REQ
    attachment_id: Optional[str] = Field(
        default=None,
        description="UUID of the audio attachment to transcribe. Omit for all pending audio.",
    )


# ── Me / tools catalog (read-only façade) ───────────────────────────


class MeToolsSummary(BaseModel):
    """Aggregate counts for ``GET /api/v1/me/tools``."""

    model_config = _RES
    total: int = Field(ge=0)
    available: int = Field(ge=0)
    unavailable: int = Field(ge=0)
    by_source: dict[str, int] = Field(
        description="Count of catalog rows per ``source`` (core, plugin, mcp, …).",
    )


class MeToolsItem(BaseModel):
    """One user-safe tool row — observational only; not an execution contract."""

    model_config = _RES
    name: str
    label: str = Field(description="Short UI label derived from description or tool name.")
    description: str = Field(
        default="",
        description="Plain-text summary only; never a JSON Schema blob.",
    )
    source: str
    transport: str
    origin_tier: str
    available: bool
    why_not_available: Optional[str] = None
    capability_id: Optional[str] = None
    connector: Optional[str] = None
    action_type: Optional[str] = None
    permission_mode: str
    requires_credentials: bool = False
    is_community: bool = Field(
        default=False,
        description="LUM-613 trust class for capability-backed rows (observational).",
    )
    external_endpoints: List[str] = Field(
        default_factory=list,
        description="Declared egress hosts for capability-backed rows (LUM-613).",
    )


class MeToolsResponse(BaseModel):
    """Response for ``GET /api/v1/me/tools`` — unified read-only tool catalog view."""

    model_config = _RES
    tools: List[MeToolsItem]
    summary: MeToolsSummary


# ── Me / LLM providers (read-only façade) ───────────────────────────


class MeLlmProviderItem(BaseModel):
    """One cloud LLM vendor row — observational metadata only."""

    model_config = _RES
    connector: str = Field(description="Registered connector id (e.g. ``llm_openai``).")
    label: str = Field(description="Short UI label (e.g. ``OpenAI``).")
    description: str = Field(
        default="",
        description="Registry-derived blurb without payload/key material.",
    )
    configured: bool = Field(
        description="True if a tier or env fallback may supply this connector.",
    )
    active_tier: Literal["user", "household", "system", "env", "none"] = Field(
        description="First tier with a stored row, else env if fallback applies, else none.",
    )
    user_credential_present: bool = False
    household_credential_available: bool = False
    system_credential_available: bool = False
    env_fallback_available: bool = False
    updated_at: Optional[datetime] = Field(
        default=None,
        description="Last update time for the winning metadata row, if any.",
    )
    key_version: Optional[int] = Field(
        default=None,
        description="Encryption key version for the winning metadata row, if any.",
    )
    status: Literal["configured", "not_configured"]
    why_not_available: Optional[str] = Field(
        default=None,
        description="Human hint when not configured; never contains secrets.",
    )


class MeLlmProvidersSummary(BaseModel):
    """Aggregate counts for ``GET /api/v1/me/llm-providers``."""

    model_config = _RES
    total: int = Field(ge=0)
    configured: int = Field(ge=0)
    not_configured: int = Field(ge=0)
    by_active_tier: dict[str, int] = Field(
        description="Counts per ``active_tier`` value (``user``, ``household``, …).",
    )


class MeLlmProvidersResponse(BaseModel):
    """Response for ``GET /api/v1/me/llm-providers`` — curated LLM credential status."""

    model_config = _RES
    providers: List[MeLlmProviderItem]
    summary: MeLlmProvidersSummary


# ── Me / notifications (read-only façade) ───────────────────────────


class MeNotificationChannelItem(BaseModel):
    """One notification channel — observational metadata only."""

    model_config = _RES
    connector: str = Field(
        description="Registry connector id (e.g. ``ntfy``) or façade id ``web_push``.",
    )
    label: str
    description: str = Field(default="", description="Safe UI copy; no secrets.")
    configured: bool = Field(
        description="True when the channel can be considered active for this user.",
    )
    active_tier: Literal["user", "household", "system", "env", "none"] = Field(
        description="Credential tier for ntfy; ``user``/``none`` for web push rows.",
    )
    user_credential_present: bool = False
    household_credential_available: bool = False
    system_credential_available: bool = False
    env_fallback_available: bool = False
    url: Optional[str] = Field(
        default=None,
        description="Deployment ntfy base URL when derived from env fallback only.",
    )
    url_configured: Optional[bool] = Field(
        default=None,
        description="Unknown (null) when credentials are encrypted at rest.",
    )
    topic_configured: Optional[bool] = Field(
        default=None,
        description="Unknown (null) when credentials are encrypted at rest.",
    )
    token_configured: Optional[bool] = Field(
        default=None,
        description="Whether an auth token is set — boolean only, never the value.",
    )
    updated_at: Optional[datetime] = None
    key_version: Optional[int] = None
    subscription_count: Optional[int] = Field(
        default=None,
        description="Web Push: number of browser subscriptions for this user.",
    )
    push_service_configured: Optional[bool] = Field(
        default=None,
        description="Web Push: whether VAPID keys are set on the server.",
    )
    status: Literal["configured", "not_configured", "paused"]
    why_not_available: Optional[str] = Field(
        default=None,
        description="Hint when not configured; never contains secrets.",
    )


class MeNotificationsSummary(BaseModel):
    """Aggregate counts for ``GET /api/v1/me/notifications``."""

    model_config = _RES
    total: int = Field(ge=0)
    configured: int = Field(
        ge=0,
        description="Channels fully active (``status=configured`` only — excludes paused).",
    )
    not_configured: int = Field(ge=0)
    paused: int = Field(
        ge=0,
        description="Channels with ``status=paused`` (credential present, delivery blocked).",
    )
    by_active_tier: dict[str, int] = Field(
        description="Counts per ``active_tier`` value.",
    )


class MeNotificationsResponse(BaseModel):
    """Response for ``GET /api/v1/me/notifications`` — curated notification status."""

    model_config = _RES
    channels: List[MeNotificationChannelItem]
    summary: MeNotificationsSummary


# LUM-93 — preference matrix DTOs re-exported here (single source: models.notifications).
# E402: intentional mid-module imports. F401: re-export surface (imported, not used here).
from models.notifications import NotificationPreferenceCell  # noqa: E402,F401
from models.notifications import NotificationPreferencePatchItem  # noqa: E402,F401
from models.notifications import NotificationPreferencesPatch  # noqa: E402,F401
from models.notifications import NotificationPreferencesResponse  # noqa: E402,F401
from models.notifications import NotificationTierPolicyPatch  # noqa: E402,F401
from models.notifications import NotificationTierPolicyRow  # noqa: E402,F401
from models.notifications import NotificationTypePrefsRow  # noqa: E402,F401

# ── Me / onboarding (LUM-165) ─────────────────────────────────────────


class MeOnboardingResponse(BaseModel):
    """First-run onboarding completion state for the authenticated user."""

    model_config = _RES
    completed_at: Optional[datetime] = Field(
        default=None,
        description="UTC instant when onboarding was completed; null means show the gate.",
    )


class MeOnboardingPatchRequest(BaseModel):
    """Body for ``PATCH /api/v1/me/onboarding`` — v1 only records completion."""

    model_config = _REQ
    completed: Literal[True]


# ── Me / wow moment (LUM-216) ─────────────────────────────────────────


class WowTopEntity(BaseModel):
    """Top entity row for the wow discovery card."""

    model_config = _RES
    entity_id: str = Field(
        description=(
            "UUID PK — wire for LUM-161 row keys / future detail links; "
            "slice-1 UI uses name for askAboutEntity only"
        ),
    )
    name: str
    entity_type: str
    mention_count: int = Field(ge=0)
    scope: Literal["personal", "shared", "system"]


class MeWowStateResponse(BaseModel):
    """Wow-moment readiness and dismissal state for the authenticated user."""

    model_config = _RES
    entities_ready: bool
    top_entities: list[WowTopEntity] = Field(default_factory=list, max_length=5)
    wow_dismissed_at: Optional[datetime] = None
    onboarding_completed_at: Optional[datetime] = None


class MeWowPatchRequest(BaseModel):
    """Body for ``PATCH /api/v1/me/wow-state`` — v1 only records dismissal."""

    model_config = _REQ
    dismissed: Literal[True]


# ── Admin / diagnostics (read-only façade) ───────────────────────────


class AdminDiagnosticsCore(BaseModel):
    """Core instance flags for ``GET /api/v1/admin/diagnostics``."""

    model_config = _RES
    auth_enabled: bool = Field(description="Whether JWT auth is enforced (``AUTH_ENABLED``).")
    tool_catalog_enabled: bool = Field(
        description=(
            "Whether unified tool catalog merge for LLM is on (``LUMOGIS_TOOL_CATALOG_ENABLED``)."
        ),
    )
    core_version: str = Field(description="Running Core semver string.")
    mcp_enabled: bool = Field(
        description="Whether AI apps can connect: the MCP server is installed and switched on."
    )
    mcp_auth_required: bool = Field(
        description="Whether ``MCP_AUTH_TOKEN`` is set (clients must send a bearer token).",
    )


class AdminDiagnosticsStoreItem(BaseModel):
    """Backend store reachability (ping-only; no connection strings)."""

    model_config = _RES
    name: str
    status: Literal["ok", "unreachable", "unknown", "not_configured"] = Field(
        description="``not_configured`` when optional backend (e.g. graph) is disabled.",
    )
    message: Optional[str] = Field(
        default=None,
        description="Short operator hint only; never secrets or stack traces.",
    )


class AdminDiagnosticsCapabilityService(BaseModel):
    """One registered out-of-process capability service (manifest metadata only)."""

    model_config = _RES
    id: str = Field(description="Manifest ``id``.")
    status: Literal["healthy", "unhealthy"] = Field(
        description="Derived from last registry health probe state.",
    )
    healthy: bool
    version: str
    last_seen: Optional[datetime] = Field(
        default=None,
        description="UTC timestamp of last successful health probe.",
    )
    tools: int = Field(ge=0, description="Tool count from manifest.")
    is_community: bool = Field(
        default=False,
        description="LUM-613 trust class — True when the service is community/untrusted.",
    )
    external_endpoints: List[str] = Field(
        default_factory=list,
        description="Declared egress hosts from the manifest (LUM-613).",
    )


class AdminDiagnosticsCapabilities(BaseModel):
    """Capability registry summary."""

    model_config = _RES
    total: int = Field(ge=0)
    healthy: int = Field(ge=0)
    unhealthy: int = Field(ge=0)
    services: List[AdminDiagnosticsCapabilityService] = Field(
        description="Sorted by ``id`` for stable JSON.",
    )


class AdminDiagnosticsTools(BaseModel):
    """Unified tool catalog counts (same semantics as ``GET /api/v1/me/tools`` summary)."""

    model_config = _RES
    total: int = Field(ge=0)
    available: int = Field(ge=0)
    unavailable: int = Field(ge=0)
    by_source: dict[str, int] = Field(description="Counts keyed by ``ToolCatalogEntry.source``.")


class AdminDiagnosticsFoundationToolCatalog(BaseModel):
    """Extra read-only tool-catalog aggregates for operators (ADR 034 — diagnostics)."""

    model_config = _RES
    total_entries: int = Field(
        ge=0,
        description="Tool catalog rows for the sampled admin user_id.",
    )
    entries_by_transport: dict[str, int] = Field(
        description="Counts per transport; keys sorted lexically.",
    )
    unavailable_entries_by_source: dict[str, int] = Field(
        description="Unavailable row counts per ``source`` (omits sources with zero).",
    )
    unavailable_capability_catalog_entries: int = Field(
        ge=0,
        description=("Capability-source catalog rows marked unavailable (often health/auth)."),
    )
    catalog_only_transport_entries: int = Field(
        ge=0,
        description="Rows with catalog_only transport.",
    )


class AdminDiagnosticsFoundationPermissions(BaseModel):
    """Read-only Ask/Do / connector metadata sanity (no policy changes)."""

    model_config = _RES
    ask_do_module_import_ok: bool
    connector_mode_metadata_lookup_ok: bool
    catalog_rows_with_connector_but_unknown_permission_mode: int = Field(
        ge=0,
        description=(
            "Rows with connector set but permission_mode=unknown (possible resolver errors)."
        ),
    )


class AdminDiagnosticsFoundationCapabilityRegistry(BaseModel):
    """Capability discovery summary mirrored for the foundation_signals block."""

    model_config = _RES
    registered_services_total: int = Field(ge=0)
    registered_services_unhealthy: int = Field(ge=0)


class AdminDiagnosticsFoundationSignals(BaseModel):
    """Agent Harness Foundation diagnostics slice (ADR 034) — observability only."""

    model_config = _RES
    tool_catalog: AdminDiagnosticsFoundationToolCatalog
    permissions: AdminDiagnosticsFoundationPermissions
    capability_registry: AdminDiagnosticsFoundationCapabilityRegistry


class AdminDiagnosticsWarning(BaseModel):
    """Safe operator warning (no raw exceptions)."""

    model_config = _RES
    code: str
    message: str


SpeechModelStateLiteral = Literal[
    "not_applicable",
    "unknown",
    "installing",
    "ready",
    "unreachable",
    "unknown_model",
    "failed",
]


class AdminDiagnosticsSpeechToText(BaseModel):
    """Speech-to-text readiness slice (foundation STT — see ``speech_to_text`` ADR chunk)."""

    # ``model_state`` would otherwise trip pydantic's protected ``model_`` namespace.
    model_config = ConfigDict(extra="ignore", protected_namespaces=())
    backend: Literal["none", "fake_stt", "whisper_sidecar"]
    transcribe_available: bool
    max_audio_bytes: int
    max_duration_sec: int
    endpoint: str = Field(default="/api/v1/voice/transcribe")
    model: Optional[str] = Field(
        default=None, description="The configured ``STT_MODEL`` (a model id, not a secret)."
    )
    model_state: Optional[SpeechModelStateLiteral] = Field(
        default=None,
        description=(
            "Whether the engine has the speech model: ``ready`` once installed. "
            "``None`` when STT is off."
        ),
    )


class AdminDiagnosticsTextToSpeech(BaseModel):
    """Text-to-speech readiness slice (LUM-1042): the home voice used by voice mode."""

    model_config = ConfigDict(extra="ignore", protected_namespaces=())
    backend: Literal["none", "fake_tts", "speaches"]
    speak_available: bool
    endpoint: str = Field(default="/api/v1/voice/speak")
    model: Optional[str] = Field(default=None, description="The configured ``TTS_MODEL``.")
    voice: Optional[str] = Field(default=None, description="The configured ``TTS_VOICE``.")
    model_state: Optional[SpeechModelStateLiteral] = Field(
        default=None,
        description=(
            "Whether the engine has the voice model (the same states as speech-to-text). "
            "``failed`` also covers an invalid ``TTS_*`` setting. ``None`` when the "
            "home voice is off."
        ),
    )


class AdminDiagnosticsInbox(BaseModel):
    """Inbox watcher/poll operator slice (LUM-330)."""

    model_config = _RES
    inbox_mode: str = Field(description="``event`` | ``poll`` | ``off``")
    inbox_watcher: str = Field(description="``ok`` | ``degraded`` | ``disabled``")
    inbox_path: str = Field(description="Resolved absolute inbox directory.")
    inbox_poll_last_scan: Optional[str] = Field(
        default=None,
        description="ISO-8601 UTC last poll scan (poll mode only).",
    )


AdminDiagnosticsTaskSkipReason = Literal[
    "unknown",
    "not_on_box",
    "no_tools",
    "no_credentials",
    "optional_disabled",
    "privacy_mode",
    "error",
]


class AdminDiagnosticsTaskEntry(BaseModel):
    """One configured model of a background task, with why it would be skipped (LUM-877)."""

    model_config = _RES
    model: str
    skip_reason: Optional[AdminDiagnosticsTaskSkipReason] = Field(
        default=None, description="``None`` means this entry is usable now."
    )


class AdminDiagnosticsStructuredCount(BaseModel):
    """How often one model's answers to one task were usable, since Core started (LUM-975).

    Counts only: no user id, no content. ``outcome`` is the terminal outcome of a call; clients
    must tolerate an outcome value they do not know.
    """

    model_config = _RES
    model: str
    outcome: Literal[
        "ok", "invalid_json", "schema_mismatch", "truncated", "timeout", "unavailable", "error"
    ]
    count: int
    retried: int = Field(description="Of ``count``, how many came after a second attempt.")
    schema_rejected: int = Field(
        description="Of ``count``, how many came after the server rejected the grammar."
    )
    constrained: int = Field(description="Of ``count``, how many were sent with a grammar.")
    empty: int = Field(description="Of ``count``, how many ``ok`` replies held none of the fields.")


class AdminDiagnosticsTask(BaseModel):
    """A background model task: its rules, its list and the model it resolves to (LUM-877)."""

    model_config = _RES
    task: str
    description: str
    local_only: bool
    needs_tools: bool
    threads_user_id: bool
    destructive: bool = Field(description="``True`` means only the first entry is ever used.")
    configured: List[AdminDiagnosticsTaskEntry] = Field(
        description="Empty when the operator listed nothing."
    )
    default_model: Optional[str]
    resolved_model: Optional[str] = Field(
        description="``None`` means the job skips the LLM (on-box-only task, nothing on-box)."
    )
    resolved_from: Literal["list", "default"]
    default_skip_reason: Optional[AdminDiagnosticsTaskSkipReason] = Field(
        default=None,
        description="Why the code default will fail downstream; ``None`` means it is usable.",
    )
    structured_output: List[AdminDiagnosticsStructuredCount] = Field(
        default_factory=list,
        description=(
            "Structured-output outcomes since Core started, per model. Empty until the task runs."
        ),
    )


# ── Voice / transcription (public HTTP + port result types) ──────────


class TranscriptionSegment(BaseModel):
    """One timed segment returned by adapters that provide word timestamps."""

    model_config = _REQ
    start: float = Field(ge=0.0)
    end: float = Field(ge=0.0)
    text: str


class TranscriptionResult(BaseModel):
    """Portable result returned by :func:`ports.speech_to_text.SpeechToText.transcribe`."""

    model_config = _REQ
    text: str
    language: Optional[str] = None
    duration_seconds: Optional[float] = None
    provider: str
    model: Optional[str] = None
    segments: List[TranscriptionSegment] = Field(default_factory=list)


class VoiceSpeakRequest(BaseModel):
    """``POST /api/v1/voice/speak`` — the household's voice and model decide; no field for them."""

    model_config = _REQ
    # The configured TTS_MAX_CHARS (at most 4000) is checked in the service.
    text: str = Field(min_length=1, max_length=4000)


class VoiceTranscribeResponse(BaseModel):
    """Wire shape for ``POST /api/v1/voice/transcribe``."""

    model_config = _RES
    text: str
    language: Optional[str] = None
    duration_seconds: Optional[float] = None
    provider: str
    model: Optional[str] = None
    segments: List[TranscriptionSegment] = Field(default_factory=list)


class StackStatusServiceItem(BaseModel):
    """One runtime service row for the stack health dashboard."""

    model_config = _RES
    id: str
    display_name: str
    state: Literal["healthy", "degraded", "down", "unknown", "not_configured"]
    runtime_kind: Literal["docker_compose", "process", "unknown"] = "docker_compose"
    runtime_detail: dict[str, str | int | None] = Field(default_factory=dict)
    message: Optional[str] = None


class StackStatusStorageItem(BaseModel):
    """Host partition or informational Docker storage row."""

    model_config = _RES
    mount_id: str
    path_label: str
    partition_id: Optional[str] = None
    used_bytes: Optional[int] = None
    total_bytes: Optional[int] = None
    used_percent: Optional[float] = None
    warn_threshold_percent: float = 80.0
    status: Literal["ok", "warn", "critical", "unknown"]


class StackStatusOllamaModel(BaseModel):
    """Read-only Ollama model row (slice 1 — no mutations)."""

    model_config = _RES
    name: str
    size_bytes: Optional[int] = None
    modified_at: Optional[datetime] = None
    loaded: Optional[bool] = None


class StackStatusMeta(BaseModel):
    """Snapshot metadata for ``GET …/stack-status``."""

    model_config = _RES
    generated_at: datetime
    cache_age_sec: Optional[int] = None
    stack_control_reachable: bool
    overall_status: Literal["ok", "degraded", "down"]


# --- Secure address at home (Lumogis Home DNS, LUM-331) ---------------------

SecureAddressState = Literal[
    "off", "needs_address", "registering", "issuing", "ready", "router_blocked", "error"
]
SecureAddressErrorCode = Literal[
    "worker_unreachable",
    "registration_refused",
    "registration_rate_limited",
    "clock_skew",
    "budget_exhausted",
    "lan_address_unknown",
    "caddy_volume_missing",
    "caddy_snippet_rejected",
    "caddy_reload_failed",
    "caddy_unreachable",
    "stack_control_outdated",
    "certificate_pending",
    "renewal_failing",
    "state_corrupt",
    "registration_retired",
    "caddy_image_outdated",
    "service_full",
]
SecureAddressWarning = Literal[
    "caddy_unreachable", "address_mismatch", "two_computers", "budget_exhausted"
]


class SecureAddressSummary(BaseModel):
    """Secure-address row in ``StackStatusResponse`` (LUM-331)."""

    model_config = _RES
    state: SecureAddressState
    url: Optional[str] = None


class SecureAddressStatus(BaseModel):
    """``GET /api/v1/admin/secure-address`` — read-only, from cached state."""

    model_config = _RES
    state: SecureAddressState
    name: Optional[str] = None
    url: Optional[str] = None
    lan_address: Optional[str] = None
    lan_address_source: Optional[Literal["detected", "request", "manual"]] = None
    suggested_address: Optional[str] = None
    detection_unavailable_reason: Optional[
        Literal["docker_desktop", "not_rfc1918", "failed", "helper_image_missing"]
    ] = None
    certificate_valid_until: Optional[datetime] = None
    resolver: Literal["ok", "blocked", "pending", "unknown"] = "unknown"
    error_code: Optional[SecureAddressErrorCode] = None
    retry_after_seconds: Optional[int] = None
    # Set for 35 min after the name was (re)registered and its address first
    # published; devices may still hold a cached miss (LUM-996).
    name_new_until: Optional[datetime] = None
    name_changed: bool = False
    sign_in_enabled: bool
    warnings: List[SecureAddressWarning] = Field(default_factory=list)


class SecureAddressEnableRequest(BaseModel):
    """``POST …/secure-address/enable`` — the address is always explicit."""

    model_config = _REQ
    lan_address: str


class SecureAddressLanAddressRequest(BaseModel):
    model_config = _REQ
    lan_address: str


class SecureAddressPublic(BaseModel):
    """``GET /api/v1/secure-address`` — what any signed-in member may know."""

    model_config = _RES
    url: Optional[str] = None


class StackStatusResponse(BaseModel):
    """Response for ``GET /api/v1/admin/diagnostics/stack-status``."""

    model_config = _RES
    meta: StackStatusMeta
    services: List[StackStatusServiceItem]
    storage: List[StackStatusStorageItem]
    ollama: List[StackStatusOllamaModel]
    warnings: List[AdminDiagnosticsWarning] = Field(default_factory=list)
    secure_address: Optional[SecureAddressSummary] = None


HealthServiceState = Literal["healthy", "degraded", "down", "unknown", "not_configured"]


class HealthResponse(BaseModel):
    """Non-sensitive per-service health for the web client (``GET /api/v1/health``).

    A trimmed projection of the admin stack-status snapshot (LUM-512): per-service
    ``state`` keyed by service id, plus an ``overall`` rollup. Deliberately omits
    runtime detail, storage, and the Ollama model list — those stay admin-only.
    Used by the web client to drive graceful-degradation banners; the actual
    request/response remains the source of truth for live errors.
    """

    model_config = _RES
    overall: Literal["ok", "degraded", "down"]
    services: Dict[str, HealthServiceState] = Field(default_factory=dict)


class BackupStatusStoreItem(BaseModel):
    """Per-store coverage in DR backup status (LUM-185)."""

    model_config = _RES
    id: Literal["postgres", "qdrant", "falkordb", "files"]
    present: bool
    skipped: bool = False
    skip_reason: str | None = None
    file_count: int | None = None  # files store only (LUM-892)
    bytes: int | None = None  # files store only: logical size of the tree (LUM-892)


class BackupCoverageItem(BaseModel):
    """One line of "what the DR backup covers" (LUM-892). A fixed list built by Core."""

    model_config = _RES
    id: Literal[
        "database",
        "search_index",
        "knowledge_graph",
        "uploads",
        "inbox",
        "captures",
        "library_folder",
        "env_file",
        "models",
        "stop_entities",
    ]
    label: str
    covered: bool
    note: str | None = None


class DataFolderStatusItem(BaseModel):
    """One Lumogis data folder and whether it still looks like the one in use (LUM-970)."""

    model_config = _RES
    id: Literal["workspace", "uploads", "captures", "inbox", "backups"]
    label: str
    path: str  # container path, not secret
    status: Literal["ok", "unmarked", "missing", "foreign", "damaged", "looks_lost", "unwritable"]
    # e.g. "marked at this start-up", "re-marked by LUMOGIS_MOUNT_CHECK_RESET"
    detail: Optional[str] = None
    # The .env variable(s) that place this folder, e.g. "WORKSPACE_HOST_DIR"
    host_hint: str


class BackupStatusResponse(BaseModel):
    """Response for ``GET /api/v1/admin/diagnostics/backup-status``."""

    model_config = _RES
    enabled: bool
    backup_dir: str
    last_snapshot_id: str | None = None
    last_success_at: str | None = None
    age_hours: float | None = None
    stale: bool = False
    stale_threshold_hours: float
    total_bytes: int | None = None
    stores: List[BackupStatusStoreItem] = Field(default_factory=list)
    last_verify_status: Literal["ok", "failed", "unknown"] | None = None
    warnings: List[AdminDiagnosticsWarning] = Field(default_factory=list)
    coverage: List[BackupCoverageItem] = Field(default_factory=list)
    # Uploaded documents and capture files whose file is not on disk (aggregate,
    # no paths or user ids). None = could not count (database unavailable).
    files_missing: int | None = None
    # Keys: uploads, captures, inbox, workspace_other. The inbox is informational:
    # it is not part of ``files_missing`` (LUM-892).
    files_missing_by_area: Dict[str, int] | None = None
    # LUM-970: each Lumogis data folder and whether it still looks like the one in use.
    data_folders: List[DataFolderStatusItem] = Field(default_factory=list)


class UpdateStatusResponse(BaseModel):
    """Response for ``GET /api/v1/admin/diagnostics/update-status`` (LUM-187).

    Read-only: compares the running Core version against the latest published
    GitHub release. ``checked`` is False (with ``error`` set) when the check is
    disabled or the release lookup failed — the UI should degrade gracefully and
    never block on this. No auto-update; the operator triggers ``make update``.
    """

    model_config = _RES
    current_version: str
    latest_version: str | None = None
    update_available: bool = False
    checked: bool = False
    checked_at: str | None = None
    release_url: str | None = None
    error: str | None = None


class AdminDiagnosticsResponse(BaseModel):
    """Response for ``GET /api/v1/admin/diagnostics`` — curated operator diagnostics."""

    model_config = _RES
    status: Literal["ok", "degraded"] = Field(
        description="``degraded`` when Postgres or another required store is not ``ok``.",
    )
    generated_at: datetime = Field(description="UTC timestamp when the snapshot was built.")
    core: AdminDiagnosticsCore
    stores: List[AdminDiagnosticsStoreItem]
    capabilities: AdminDiagnosticsCapabilities
    tools: AdminDiagnosticsTools
    foundation_signals: AdminDiagnosticsFoundationSignals = Field(
        description="Read-only tool / permission / capability sanity (ADR 034); no execution.",
    )
    warnings: List[AdminDiagnosticsWarning]
    speech_to_text: AdminDiagnosticsSpeechToText
    text_to_speech: AdminDiagnosticsTextToSpeech
    inbox: AdminDiagnosticsInbox
    tasks: List[AdminDiagnosticsTask] = Field(
        default_factory=list,
        description=(
            "Background model tasks (LUM-877): configured list, per-entry skip reason, "
            "and the model each resolves to for the calling admin."
        ),
    )


# ── Admin Ollama (LUM-451) ──────────────────────────────────────────


class OllamaModelNameRequest(BaseModel):
    model_config = _REQ
    name: str


# LUM-1061: whether a local model fits this computer's memory
# (``services.admin_ollama.model_fit``).
ModelFit = Literal["fits", "tight", "too_big"]


class OllamaLocalModel(BaseModel):
    model_config = _RES
    name: str
    size: Optional[int] = None
    display_name: Optional[str] = None
    modified_at: Optional[str] = None
    details: Optional[dict[str, Any]] = None
    memory_needed_bytes: Optional[int] = None
    fit: Optional[ModelFit] = None


class OllamaSuggestedModel(BaseModel):
    """One row of the "Add a model" list (LUM-1061)."""

    model_config = _RES
    name: str
    display_name: str
    description: str
    size_bytes: int
    memory_needed_bytes: int
    fit: Optional[ModelFit] = None
    installed: bool


class OllamaCatalogEntry(BaseModel):
    model_config = _RES
    name: str
    installed: bool
    display_name: str
    description: Optional[str] = None
    tags: Optional[list[str]] = None


class StandardModelStatus(BaseModel):
    """The home's standard local model and what this computer can run (admins only)."""

    model_config = _RES
    # ``None``: the home has no standard model.
    model_id: Optional[str] = None
    label: Optional[str] = None
    # ``None`` until a choice has been loaded.
    source: Optional[Literal["first_run", "existing", "operator", "admin"]] = None
    reason: Optional[
        Literal["ok", "memory", "no_card", "ollama_elsewhere", "operator", "existing", "admin"]
    ] = None
    notice: Optional[Literal["none", "slow"]] = None
    check_reason: Literal["ok", "memory", "no_card", "ollama_elsewhere"]
    memory_bytes: Optional[int] = None
    # Gemma's memory on the graphics card while it is loaded and the card file is on.
    on_card_bytes: Optional[int] = None
    card_too_small: bool = False
    # ``None``: Ollama did not answer.
    gemma_installed: Optional[bool] = None
    # Set when another local household default decides for chats, Auto and speakers.
    chat_default_label: Optional[str] = None
    # Without a standard: the local model Auto uses instead, if there is one.
    chat_local_label: Optional[str] = None


class StandardModelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # ``None``: stop using the standard model. The field must be sent.
    model_id: Optional[Literal["gemma-standard"]]


class OllamaDiscoveryResponse(BaseModel):
    model_config = _RES
    local: list[OllamaLocalModel]
    catalog: list[OllamaCatalogEntry]
    alias_map: dict[str, str]
    embedding_model: str
    default_model: Optional[str] = None
    machine_memory_bytes: Optional[int] = None
    suggestions: list[OllamaSuggestedModel] = Field(default_factory=list)
    standard: StandardModelStatus


class OllamaDeleteResponse(BaseModel):
    model_config = _RES
    status: Literal["deleted"]
    name: str


class OllamaPullStartResponse(BaseModel):
    model_config = _RES
    status: Literal["started"]
    job_id: str


class OllamaPullJobStatus(str, Enum):
    pending = "pending"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"


class OllamaPullJob(BaseModel):
    model_config = _RES
    job_id: str
    model_name: str
    status: OllamaPullJobStatus
    progress_pct: Optional[int] = None
    status_message: Optional[str] = None
    error_message: Optional[str] = None
    qdrant_init_warning: Optional[str] = None
    created_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None


class OllamaPullActiveResponse(BaseModel):
    model_config = _RES
    job: Optional[OllamaPullJob] = None


# ── Ingest ───────────────────────────────────────────────────────────


class IngestUploadQueuedResponse(BaseModel):
    """``POST /api/v1/ingest/upload`` — queued push ingest (opaque ``file_id``)."""

    model_config = _RES
    status: Literal["queued"] = "queued"
    file_id: str
    job_id: int


class IngestJobProgressResponse(BaseModel):
    """``GET /api/v1/ingest/jobs/{job_id}`` — per-job ingest progress."""

    model_config = _RES
    job_id: int
    file_id: str | None = None
    batch_id: str | None = None
    status: str
    stage: Literal[
        "queued",
        "extracting",
        "chunking",
        "embedding",
        "graph",
        # LUM-157 — share_document job stages (else the poll 500s on validate):
        "projecting",
        "partial",
        "done",
        "failed",
    ]
    progress_pct: int | None = None
    status_message: str | None = None
    error: str | None = None
    enqueued_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class IngestBatchSummaryResponse(BaseModel):
    """``GET /api/v1/ingest/batches/{batch_id}`` — aggregate batch counters."""

    model_config = _RES
    batch_id: str
    completed: int
    failed: int
    in_progress: int


class IngestLimitsResponse(BaseModel):
    """``GET /api/v1/ingest/limits`` — what both pickers may offer (LUM-1017)."""

    model_config = _RES
    max_file_bytes: int
    max_image_bytes: int
    max_image_pixels: int
    document_extensions: list[str]
    image_extensions: list[str]
    image_mime_types: list[str]
    ocr_enabled: bool
    max_attachments_per_message: int
    chat_ocr_max_pages: int


# ── Chat attachments (LUM-1017) ──────────────────────────────────────

# "uploading" is a Web-only state (before Core has the file).
AttachmentStatus = Literal["uploading", "reading", "ready", "failed"]
LibraryState = Literal["filing", "kept", "removed", "not_filed", "failed"]
# LUM-1030: "library" is a document already in the Library, attached by id and read live.
AttachmentSource = Literal["upload", "library"]


class ChatAttachmentLibraryRequest(BaseModel):
    """``POST /api/v1/chat/attachments/library``: attach a Library document by id."""

    model_config = _REQ
    # ``file_index.id`` is SERIAL (int4); ``strict`` refuses "7".
    document_id: int = Field(gt=0, le=2**31 - 1, strict=True)


class ChatAttachmentResponse(BaseModel):
    """``POST /api/v1/chat/attachments`` (202), ``GET`` (200) and ``retry`` (202)."""

    model_config = _RES
    attachment_id: str
    filename: str
    kind: Literal["image", "document"]
    mime_type: str
    size_bytes: int
    status: Literal["reading", "ready", "failed"]
    error: Literal["extract_failed", "interrupted", "storage_missing"] | None = None
    has_text: bool = False
    text_truncated: bool = False
    # > 0 means "Read the first N pages" (N = ``pages_read_limit``).
    ocr_pages_skipped: int = 0
    pages_read_limit: int | None = None
    # Library rows: status "ready", size_bytes 0, has_text True; the text is read each turn.
    source: AttachmentSource = "upload"


class MessageAttachmentDTO(BaseModel):
    """A chip on a saved user message; ``document_id`` is resolved per reader at read time."""

    model_config = _RES
    attachment_id: str
    filename: str
    kind: Literal["image", "document"]
    document_id: int | None = None
    library: LibraryState
    source: AttachmentSource = "upload"


class ChatAttachmentTurnInfo(BaseModel):
    """What this turn did with one attachment (SSE first chunk, non-stream ``lumogis``)."""

    model_config = _RES
    attachment_id: str
    image_sent: bool
    text: Literal["whole", "partial", "none"]


# ── Conversations (LUM-162) ──────────────────────────────────────────


class _ConversationShareMixin(BaseModel):
    # LUM-582 Rung 1 — household conversation sharing. Additive + defaulted
    # (non-breaking). Synchronous publish, so ``share_status`` has no transient
    # job states (unlike documents). ``shared_summary`` is the household-facing
    # (editable) summary; ``can_share`` is false for a web-only conversation
    # with no backing (summarized) ``sessions`` row.
    share_status: Literal["personal", "shared"] = "personal"
    is_owner: bool = True
    can_share: bool = True
    shared_summary: str | None = None

    @property
    def is_shared(self) -> bool:
        return self.share_status == "shared"


class ConversationSummary(_ConversationShareMixin):
    """One row of the chat list.

    ``ended_at`` means "last activity" (LUM-994): ``last_message_at`` for any chat
    with saved messages, the summary's ``updated_at`` for summary-only and
    household-shared rows. Never ``web_conversations.updated_at``, which the
    ``set_updated_at`` trigger bumps on every rename, model change and
    ``mark_summarised``. The name is kept: the Web groups the list by it.
    """

    model_config = _RES
    conversation_id: str
    title: str
    summary: str
    ended_at: datetime
    scope: str = "personal"
    message_count: int | None = None
    pinned: bool = False  # LUM-1014: the owner pinned this saved chat
    archived: bool = False  # off the chat list; only ever set on the owner's own row
    # LUM-1040: the project the caller filed their OWN chat in; null on every other row.
    project_id: str | None = None
    # LUM-1048 — "Shared by {member}" on another member's shared row (LUM-585 label:
    # display name, else email local part; never the full email). None for the caller's
    # own rows, a system row, or an owner who cannot be resolved.
    shared_by: str | None = None


# LUM-1013: the one home of both limits. The recorder imports them, and the migration test
# pins the CHECK constraints of migration 093 to them (SQL cannot import a constant).
THINKING_MAX_CHARS = 32_000
STEPS_MAX = 20


class StepPicture(BaseModel):
    """One camera event an answer mentions: never a picture, an address or a sign-in."""

    model_config = _RES
    event_id: str = Field(max_length=64)
    caption: str = Field(max_length=200)  # the line the model read
    person: bool
    at: float  # when the line's event started, seconds since 1970


class CameraEventRequest(BaseModel):
    """Which camera event. In the body, never the URL: access logs keep URLs."""

    model_config = _REQ
    event_id: str


class CameraEventLink(BaseModel):
    """``url`` is null when only the server itself can open Frigate's address."""

    model_config = _RES
    url: str | None = None


class MessageStep(BaseModel):
    """One thing an answer did: documents searched, a tool called, or the web searched
    (LUM-1013, LUM-56).

    The same shape is sent over SSE, saved in ``web_messages.steps`` and returned here.
    Never carries tool arguments or results. A web step carries the query Core sent; a house
    timeline step names up to four camera events whose pictures the page may show.
    """

    model_config = _RES
    kind: Literal["documents", "tool", "web"]
    label: str = Field(max_length=80)
    count: int | None = None  # documents and web
    tool: str | None = Field(default=None, max_length=128)  # tool only
    write: bool = False
    ran: bool = True
    query: str | None = Field(default=None, max_length=200)  # web only
    # LUM-976: a sensitive tool call Lumogis did not run because it needs the member's
    # approval; ``ran`` is False with it.
    needs_approval: bool = False
    pictures: list[StepPicture] | None = Field(default=None, max_length=4)


class ConversationMessage(BaseModel):
    model_config = _RES
    message_id: str
    # LUM-994: the order of a chat, assigned by the database (never by created_at).
    seq: int = 0
    role: Literal["user", "assistant", "system"]
    content: str
    # An answer's fate. A ``streaming`` row older than 15 minutes reads as ``stopped``.
    status: Literal["complete", "streaming", "stopped", "error"] = "complete"
    # LUM-1015: the model hit its length limit. The status stays "complete".
    cut_off: bool = False
    created_at: datetime
    model: str | None = None
    source_refs: list[dict[str, Any]] | None = None
    action_proposal_id: int | None = None
    # LUM-1017: files and photos attached to a user message, for the owner only.
    attachments: list[MessageAttachmentDTO] | None = None
    # LUM-1013: the model's thinking for an answer (<= THINKING_MAX_CHARS + 1 chars).
    # Display data: never in content, summaries, memory, the graph or a continue seed.
    thinking: str | None = None
    # LUM-1013: what the answer did (documents searched, tools called), <= STEPS_MAX.
    steps: list[MessageStep] | None = None
    # LUM-1014: ids of this message and its versions (same parent), ordered by seq; None
    # when there is only one. The shown one is this message.
    siblings: list[str] | None = None
    # True when any version's text differs from this one (an edit); False when every
    # version asks the same thing (regenerates): the Web draws the arrows on the answer.
    siblings_differ: bool = False
    # LUM-878: where this answer was made; None for a user message or an answer saved
    # before routing.
    route: ChatRouteDTO | None = None
    # LUM-1037: hints rechecked per reader on every read; None for a question, an answer
    # saved before LUM-1037, or when no saved name is one this reader may open.
    entity_refs: list[EntryRefDTO] | None = None
    # LUM-1222: the facts the answer used, as this reader may see them now; None when none.
    fact_refs: list[FactRefDTO] | None = None
    # LUM-1212: the card of a prepared action; the owner's chat detail only.
    proposal: Proposal | None = None
    # LUM-1211: the unfinished price search this answer waits for; the owner's chat detail only.
    search: ActiveSearch | None = None
    # LUM-48: the unfinished research run this answer waits for; the owner's chat detail only.
    research: ActiveResearch | None = None
    # LUM-1047: the caller's own rating of this answer. Set only by ``GET /conversations/{id}``
    # (and routes that return that detail); null on every other response that carries messages,
    # such as append-message.
    rating: Literal["up", "down"] | None = Field(
        default=None,
        description=(
            "The caller's own rating of this answer. Set only by GET /conversations/{id} "
            "(and routes that return that detail); null on every other response that carries "
            "messages, such as append-message."
        ),
    )


class ConversationDetail(_ConversationShareMixin):
    model_config = _RES
    conversation_id: str
    title: str
    summary: str
    topics: list[str]
    entities: list[str]
    ended_at: datetime
    scope: str
    messages: list[ConversationMessage] = Field(default_factory=list)
    # LUM-994: the chat's last model, and whether the viewer may only read it
    # (another member's household-shared chat).
    model: str | None = None
    read_only: bool = False
    pinned: bool = False  # LUM-1014
    archived: bool = False  # only for the owner
    project_id: str | None = None  # LUM-1040: only for the owner


class ConversationListResponse(BaseModel):
    model_config = _RES
    conversations: list[ConversationSummary]
    next_cursor: str | None = None
    # LUM-1014: the caller's pinned saved chats, newest pin first; filled on the first page
    # only (no cursor). Pinned chats are not repeated in ``conversations``.
    pinned: list[ConversationSummary] = Field(default_factory=list)
    # The caller has an archived chat; first page of their own list only.
    has_archived: bool = False


class ConversationSearchMatch(BaseModel):
    """Where the words were found in one chat (LUM-1049)."""

    model_config = _RES
    field: Literal["title", "message", "summary"]
    # Set only for field == "message": the matching message, the caller's own.
    message_id: str | None = None
    role: Literal["user", "assistant"] | None = None
    # Plain text (Markdown removed), at most SNIPPET_CHARS code points plus two "…".
    snippet: str
    highlights: list[TextSpan] = Field(default_factory=list)
    # The matching message is not on the version of the chat shown now.
    in_other_version: bool = False


class ConversationSearchHit(ConversationSummary):
    """A chat list row plus where it matched."""

    model_config = _RES
    # Redeclared so the OpenAPI document says what the response carries.
    summary: str = Field(
        default="", description="Always empty on a search hit; show match.snippet."
    )
    shared_summary: str | None = Field(default=None, description="Always null on a search hit.")
    match: ConversationSearchMatch


class ConversationSearchResponse(BaseModel):
    model_config = _RES
    results: list[ConversationSearchHit]
    next_cursor: str | None = None


class ConversationSummariseResponse(BaseModel):
    """Answer to ``POST /conversations/{id}/summarise`` (LUM-994).

    ``unavailable`` means no local summary model resolves for the member: clients
    treat it as "no summary model", not as an error.
    """

    model_config = _RES
    status: Literal["queued", "up_to_date", "pending", "empty", "unavailable"]


class ConversationDeleteResponse(BaseModel):
    model_config = _RES
    deleted: bool
    conversation_id: str
    partial: bool = False


class DocumentStatus(str, Enum):
    indexing = "indexing"
    indexed = "indexed"
    failed = "failed"


class DocumentSummary(BaseModel):
    model_config = _RES
    document_id: int | None = None
    in_flight_job_id: int | None = None
    display_name: str
    file_path: str
    file_type: str
    chunk_count: int
    entity_count: int
    scope: str
    status: DocumentStatus
    indexed_at: datetime | None = None
    error_message: str | None = None
    # LUM-157 — household document sharing. Additive + defaulted (non-breaking).
    # ``share_status`` is the first-class transient/partial state; ``is_shared``
    # is a derived convenience (share_status in {shared, partial}); ``is_owner``
    # gates the interactive toggle (server enforcement is the fetch guard).
    share_status: Literal["personal", "sharing", "shared", "unsharing", "partial"] = "personal"
    in_flight_share_job_id: int | None = None
    is_owner: bool = True
    # LUM-585 — "Shared by {member}" attribution label. Service-computed,
    # non-owner-only, and the derived label ONLY (never the full email). None
    # for the owner's own view / unresolvable owner / personal items → the UI
    # falls back to the generic indicator. (Distinct from ``display_name`` above,
    # which is the *document's* filename.)
    shared_by: str | None = None
    # LUM-891: shared because its file is in the family folder. It leaves Family with its
    # file, so share, unshare and delete are refused for it.
    in_family_folder: bool = False

    @property
    def is_shared(self) -> bool:
        return self.share_status in ("shared", "partial")


class DocumentEntityLink(BaseModel):
    model_config = _RES
    entity_id: str
    name: str
    entity_type: str


class DocumentDetail(DocumentSummary):
    model_config = _RES
    file_hash: str | None = None
    entities: list[DocumentEntityLink] = Field(default_factory=list)
    source_available: bool


class DocumentListResponse(BaseModel):
    model_config = _RES
    documents: list[DocumentSummary]
    has_more: bool = False


class UnreadFile(BaseModel):
    """A file Lumogis looked at but has no document for."""

    model_config = _RES
    id: int
    name: str
    # The folders inside the area, "" at its top. Never a full server path.
    folder: str
    area: Literal["upload", "library", "inbox", "quarantine"]
    reason: Literal["too_large", "no_text", "blocked", "unreadable"]
    size_bytes: int | None = None
    noted_at: datetime
    can_delete: bool


class UnreadFileListResponse(BaseModel):
    model_config = _RES
    files: list[UnreadFile]
    has_more: bool = False


class DocumentProjectRef(BaseModel):
    model_config = _RES
    project_id: str
    name: str


class DocumentSearchHit(BaseModel):
    """One document found by name, by content, or both (LUM-173)."""

    model_config = _RES
    document_id: int
    display_name: str
    file_path: str
    file_type: str
    scope: Literal["personal", "shared", "system"]
    is_owner: bool
    indexed_at: datetime | None = None
    matched_in: list[Literal["name", "content"]]
    name_highlights: list[TextSpan] = Field(
        default_factory=list, description="Where the searched words are in display_name."
    )
    excerpt: str = Field(
        default="",
        description="Plain text around the searched words; empty when only the name matched.",
    )
    highlights: list[TextSpan] = Field(
        default_factory=list, description="Where the searched words are in excerpt."
    )
    projects: list[DocumentProjectRef] = Field(default_factory=list)


class DocumentSearchResponse(BaseModel):
    model_config = _RES
    hits: list[DocumentSearchHit]
    degraded: bool = False
    reason: Literal["embedder_not_ready", "vector_store_unavailable"] | None = None


class DocumentDeleteResponse(BaseModel):
    model_config = _RES
    document_id: int
    deleted: bool
    partial: bool
    errors: list[str] = Field(default_factory=list)


class ReingestRequest(BaseModel):
    model_config = _REQ
    force: bool = False


class ReingestQueuedResponse(BaseModel):
    model_config = _RES
    document_id: int
    job_id: int
    queued: bool


class ShareQueuedResponse(BaseModel):
    """``POST/DELETE /api/v1/documents/{id}/publish`` — 202 background share job (LUM-157)."""

    model_config = _RES
    document_id: int
    job_id: int
    share_status: Literal["sharing", "unsharing"]


class ConversationContinueResponse(BaseModel):
    model_config = _RES
    seed_messages: list[ChatMessageDTO]
    conversation_id: str | None = None


class ConversationContinueRequest(BaseModel):
    model_config = _REQ
    model: str | None = Field(default=None, max_length=64)
    # LUM-1013: return the chat's summary as the seed even when its messages are saved.
    summary_only: bool = False


class ConversationCreateRequest(BaseModel):
    model_config = _REQ
    title: str = ""
    model: str = ""
    project_id: str | None = None  # LUM-1040


class ConversationPatchRequest(BaseModel):
    model_config = _REQ
    title: str | None = None
    model: str | None = None
    pinned: bool | None = None  # LUM-1014
    archived: bool | None = None
    # LUM-1040: a UUID moves the chat into a project, null takes it out, absent keeps it
    # (the route reads ``model_fields_set``).
    project_id: str | None = None


class ProjectCreateRequest(BaseModel):
    """``POST /projects`` (LUM-1040). The route strips and enforces 1..80 / <= 2000."""

    model_config = _REQ
    name: str = Field(max_length=200)
    instructions: str = Field(default="", max_length=4000)


class ProjectUpdateRequest(BaseModel):
    """``PUT /projects/{id}``: an absent field is unchanged; ``instructions: ""`` clears."""

    model_config = _REQ
    name: str | None = Field(default=None, max_length=200)
    instructions: str | None = Field(default=None, max_length=4000)


class ProjectOut(BaseModel):
    model_config = _RES
    project_id: str
    name: str
    instructions: str
    scope: Literal["personal", "shared"]
    is_owner: bool
    chat_count: int  # the caller's own chats in it
    file_count: int
    created_at: datetime
    updated_at: datetime


class ProjectListResponse(BaseModel):
    model_config = _RES
    projects: list[ProjectOut]


class ProjectFileAddRequest(BaseModel):
    model_config = _REQ
    document_id: int = Field(gt=0)


class ProjectFileOut(BaseModel):
    model_config = _RES
    id: str  # chat_attachments.id
    # Per reader: the id of the copy THIS caller can open; null when they cannot, for everyone.
    document_id: int | None
    # The live name of that copy; for an unavailable file the owner's stored name, else null.
    filename: str | None
    kind: Literal["image", "document"]
    available: bool
    household_can_read: bool | None  # owner only; null for other members


class ProjectFileListResponse(BaseModel):
    model_config = _RES
    files: list[ProjectFileOut]


class MessageRatingRequest(BaseModel):
    """``PUT /conversations/{id}/messages/{mid}/rating`` (LUM-1047)."""

    model_config = _REQ
    rating: Literal["up", "down"]


class MessageRatingResponse(BaseModel):
    model_config = _RES
    message_id: str
    rating: Literal["up", "down"]


class MessageProposalRequest(BaseModel):
    """What the member did with an answer's card (LUM-1212)."""

    model_config = _REQ
    state: Literal["done", "declined"]


class MessageProposalResponse(BaseModel):
    model_config = _RES
    state: Literal["done", "declined"]


class AnswerRatingCount(BaseModel):
    """Thumbs per model, added up across members: counts only (LUM-1047)."""

    model_config = _RES
    model: str | None  # web_messages.model; None for answers saved without a model
    up: int
    down: int


class AnswerRatingsResponse(BaseModel):
    model_config = _RES
    models: list[AnswerRatingCount]  # sorted by (up + down) desc, then model asc (None last)


class OnlineModelCount(BaseModel):
    model_config = _RES
    model: str  # model id as recorded (``chat_route.model``); "" when the row had none
    questions: int = Field(ge=0)


class OnlineKindCount(BaseModel):
    model_config = _RES
    kind: str  # a DataClass value from the row's counts, never "typed"
    questions: int = Field(ge=0)  # online questions that carried at least one piece of this kind


class OnlineChat(BaseModel):
    model_config = _RES
    conversation_id: str  # the caller's own chat (owner-keyed read)
    title: str  # conversations.chat_list_title(...)
    # Saved assistant rows with an online route this week. Regenerated versions and failed
    # attempts (status 'error') each count once: the unit is a saved answer, not a request.
    answers: int = Field(ge=1)
    models: list[str]  # distinct web_messages.model, most recent first
    last_at: datetime  # newest online answer in the week
    kept_local_sent: bool  # any of them sent something Auto keeps on this computer


class OnlineBackgroundTask(BaseModel):
    model_config = _RES
    task: Literal["signal_enrichment", "relation_extraction"]
    model: str


class OnlineActivityResponse(BaseModel):
    """``GET /api/v1/me/online-activity``: the caller's week (LUM-1038)."""

    model_config = _RES
    week: int = Field(ge=0, le=1)
    week_start: datetime  # aware, member's zone
    week_end: datetime  # exclusive; for week 0 the page says "so far"
    timezone: str  # IANA name actually used ("UTC" on fallback)
    timezone_source: Literal["saved", "browser", "server", "utc"]
    # chat_route rows with path online: the unit is a request Lumogis started sending,
    # failed attempts included (D9).
    online_questions: int = Field(ge=0)
    # The part of online_questions sent as text the member approved (path cleaned, LUM-1128).
    cleaned_questions: int = Field(ge=0)
    local_questions: int = Field(ge=0)  # chat_route rows with path "local" (member's own page only)
    by_model: list[OnlineModelCount]  # online rows only, questions desc then model asc
    kinds: list[OnlineKindCount]  # online rows only, questions desc then kind asc
    chats: list[OnlineChat]  # newest last_at first, at most MAX_CHATS
    more_chats: int = Field(ge=0)  # chats beyond MAX_CHATS
    # max(0, online_questions - saved online answers): other apps, temporary chats, deleted
    # chats, and questions asked again after an empty failed answer (a Retry deletes that
    # question and its blank error answer while the route row stays).
    other_online: int = Field(ge=0)
    recorded_since: datetime | None  # applied_at of migration 099; None when unreadable
    lookup_models: list[str]  # models asked with tools whose CURRENT config has tools: true
    connected_app_last_used_at: datetime | None
    background_online: list[OnlineBackgroundTask]
    checks_failed: list[Literal["lookups", "connected_apps", "background"]]


class HouseholdOnlineMember(BaseModel):
    model_config = _RES
    user_id: str
    label: str | None  # users.display_labels_for; None for "default"
    online_questions: int = Field(ge=0)
    cleaned_questions: int = Field(ge=0)  # part of online_questions


class HouseholdOnlineActivityResponse(BaseModel):
    """``GET /api/v1/admin/online-activity``: online counts only (LUM-1038).

    Deliberately no field holding a time finer than the week, a title, a kind, a chat id or
    a local count; a test pins the field set.
    """

    model_config = _RES
    week: int = Field(ge=0, le=1)
    week_start: datetime
    week_end: datetime
    timezone: str  # the admin's zone
    timezone_source: Literal["saved", "browser", "server", "utc"]
    members: list[HouseholdOnlineMember]  # every user, label asc (None last), then user_id
    by_model: list[OnlineModelCount]  # household-wide, online rows only


class ConversationBranchRequest(BaseModel):
    """``POST /conversations/{id}/branch``: show the version that holds this message (LUM-1014)."""

    model_config = _REQ
    message_id: str


class ConversationForkRequest(BaseModel):
    """``POST /conversations/{id}/fork``: copy the path up to this answer into a new chat."""

    model_config = _REQ
    message_id: str


class ConversationMessageAppendRequest(BaseModel):
    model_config = _REQ
    message_id: str
    role: Literal["user", "assistant", "system"]
    content: str = Field(max_length=64_000)
    model: str | None = Field(default=None, max_length=64)
    source_refs: list[dict[str, Any]] | None = Field(default=None, max_length=64)
    action_proposal_id: int | None = None

    @field_validator("source_refs")
    @classmethod
    def _validate_source_refs(
        cls, value: list[dict[str, Any]] | None
    ) -> list[dict[str, Any]] | None:
        if value is None:
            return None
        import json

        total = len(json.dumps(value, sort_keys=True))
        if total > 65_536:
            raise ValueError("source_refs total serialized size exceeds 65536 bytes")
        for item in value:
            if len(json.dumps(item, sort_keys=True)) > 4096:
                raise ValueError("source_refs item exceeds 4096 bytes")
        return value


# ── Errors ───────────────────────────────────────────────────────────


class FeatureFlagState(BaseModel):
    """State of one experimental feature flag (LUM-126). Metadata only — never secrets."""

    model_config = _RES
    key: str = Field(description="Stable code-side identifier, e.g. ``CONSOLIDATION_AGENT``.")
    env_var: str = Field(description="Environment variable that gates the feature.")
    description: str = Field(description="What the flag controls and the originating LUM issue.")
    default: bool = Field(description="Value when the env var is unset (always ``False``).")
    enabled: bool = Field(description="Whether the flag is currently active in this process.")


class FeatureFlagsResponse(BaseModel):
    """``GET /api/v1/admin/feature-flags`` — admin visibility into experimental gates."""

    model_config = _RES
    total: int = Field(ge=0, description="Number of registered flags.")
    enabled: int = Field(ge=0, description="Number currently enabled.")
    flags: List[FeatureFlagState] = Field(description="All flags, sorted by ``key``.")


KnowledgeGraphState = Literal[
    "on",
    "starting",
    "stopping",
    "start_failed",
    "stop_failed",
    "service_unreachable",
    "service_wiring_failed",
    "unsupported_mode",
    "off",
    "off_low_memory",
]
GraphModeToken = Literal["disabled", "inprocess", "service"]
# ``busy`` is never a failure: it means another sequence is already running.
ToggleFailedCode = Literal["compose_failed", "timeout", "unreachable"]
TurnOnBlock = Literal[
    "checkout",
    "compose_too_old",
    "stack_control_unreachable",
    "env_unwritable",
    "already_on",
    "in_progress",
]
TurnOffBlock = Literal[
    "checkout",
    "compose_too_old",
    "stack_control_unreachable",
    "env_unwritable",
    "already_off",
    "in_progress",
]


class AdminKnowledgeGraphService(BaseModel):
    """The ``lumogis-graph`` capability as Core's registry sees it (no URL)."""

    model_config = _RES
    registered: bool = Field(description="Registry has a manifest with id ``lumogis-graph``.")
    healthy: Optional[bool] = Field(default=None, description="``None`` when not registered.")
    last_seen_healthy: Optional[datetime] = None
    last_unhealthy_reason: Optional[str] = Field(
        default=None, description="Coarse code from the registry; ``None`` when healthy."
    )


class AdminKnowledgeGraphMemory(BaseModel):
    model_config = _RES
    total_bytes: Optional[int] = Field(default=None, ge=0, description="``None`` when unreadable.")
    required_bytes: int = Field(ge=0, description="Memory the graph needs in total.")
    enough: Optional[bool] = Field(default=None, description="``None`` when total is unknown.")


class AdminKnowledgeGraphTurnOn(BaseModel):
    """Whether the Turn on button is offered, computed server-side (LUM-989)."""

    model_config = _RES
    available: bool
    block: Optional[TurnOnBlock] = Field(default=None, description="Why not, when unavailable.")
    needs_confirmation: bool = Field(
        default=False,
        description="The memory verdict is False: ask for the low-memory confirmation.",
    )


class AdminKnowledgeGraphTurnOff(BaseModel):
    model_config = _RES
    available: bool
    block: Optional[TurnOffBlock] = Field(default=None, description="Why not, when unavailable.")


class AdminKnowledgeGraphStatus(BaseModel):
    """``GET /api/v1/admin/knowledge-graph`` (LUM-937, LUM-989).

    Admin-only; mode tokens only, no URLs or secrets.
    """

    model_config = _RES
    state: KnowledgeGraphState
    mode: GraphModeToken = Field(description="Effective mode: ``config.get_graph_mode()``.")
    configured_mode: GraphModeToken = Field(
        description="Mode requested by the environment: ``config.read_graph_mode_from_env()``."
    )
    service: AdminKnowledgeGraphService
    memory: AdminKnowledgeGraphMemory
    install_kind: Literal["release", "checkout", "unknown"] = Field(
        description="``release``: the two Release files; ``checkout``: a git checkout."
    )
    turn_on: AdminKnowledgeGraphTurnOn
    turn_off: AdminKnowledgeGraphTurnOff
    failed_code: Optional[ToggleFailedCode] = Field(
        default=None, description="With ``start_failed`` / ``stop_failed``."
    )


class AdminKnowledgeGraphToggleRequest(BaseModel):
    """``POST .../enable`` and ``.../disable`` body. One boolean; nothing else is accepted."""

    model_config = ConfigDict(extra="forbid")
    confirm_low_memory: bool = Field(
        default=False,
        strict=True,  # "yes" and 1 are refused: a consent flag must be a real boolean
        description="Confirms Turn on although the memory check says short. Ignored by disable.",
    )


class AdminKnowledgeGraphToggleResponse(BaseModel):
    model_config = _RES
    state: Literal["starting", "stopping"]


# --------------------------------------------------------------------------- web search
# Turn the optional SearXNG service on and off from Settings → Web search (LUM-56).

WebSearchState = Literal[
    "on", "off", "starting", "stopping", "start_failed", "stop_failed", "unreachable"
]
WebSearchFailedCode = Literal["compose_failed", "timeout", "unreachable", "busy"]
WebSearchBlock = Literal[
    "checkout",
    "compose_too_old",
    "stack_control_unreachable",
    "env_unwritable",
    "already_on",
    "already_off",
    "busy",
]


class AdminWebSearchTurnOn(BaseModel):
    model_config = _RES
    available: bool
    block: Optional[WebSearchBlock] = Field(default=None, description="Why not, when unavailable.")


class AdminWebSearchTurnOff(BaseModel):
    model_config = _RES
    available: bool
    block: Optional[WebSearchBlock] = Field(default=None, description="Why not, when unavailable.")


class AdminWebSearchStatus(BaseModel):
    """``GET /api/v1/admin/web-search``. Admin-only; codes and booleans only, no URLs."""

    model_config = _RES
    state: WebSearchState
    install_kind: Literal["release", "checkout", "unknown"]
    turn_on: AdminWebSearchTurnOn
    turn_off: AdminWebSearchTurnOff
    failed_code: Optional[WebSearchFailedCode] = None
    config_written: bool = Field(
        description="Core wrote SearXNG's settings file into its config volume."
    )
    household_level_allows: bool = Field(
        description=(
            "The household privacy level allows online lookups (not the admin's own choice); "
            "false when it cannot be read."
        ),
    )


class AdminWebSearchToggleRequest(BaseModel):
    """``POST .../enable`` body. ``confirm`` must be a real boolean; nothing else is accepted."""

    model_config = ConfigDict(extra="forbid")
    confirm: bool = Field(
        default=False,
        strict=True,
        description="Confirms the disclosure of what leaves this computer. Ignored by disable.",
    )


class AdminWebSearchToggleResponse(BaseModel):
    model_config = _RES
    state: Literal["starting", "stopping"]


# ------------------------------------------------------------------------- text cleaner
# Turn the optional lumogis-cleaner service on and off (LUM-1124).

TextCleanerBlock = Literal[
    "checkout",
    "compose_too_old",
    "stack_control_unreachable",
    "env_unwritable",
    "already_on",
    "already_off",
    "busy",
    "low_memory",
    "memory_unknown",
]


class AdminTextCleanerButton(BaseModel):
    model_config = _RES
    available: bool
    block: Optional[TextCleanerBlock] = Field(
        default=None, description="Why not, when unavailable."
    )


class AdminTextCleanerStatus(BaseModel):
    """``GET /api/v1/admin/text-cleaner``. Admin-only; codes and numbers only."""

    model_config = _RES
    state: Literal[
        "on", "off", "starting", "stopping", "start_failed", "stop_failed", "unreachable"
    ]
    install_kind: Literal["release", "checkout", "unknown"]
    turn_on: AdminTextCleanerButton
    turn_off: AdminTextCleanerButton
    failed_code: Optional[Literal["compose_failed", "timeout", "unreachable", "busy"]] = None
    needs_memory_gb: int = Field(description="The memory this computer needs to run it.")
    has_memory_gb: Optional[int] = Field(
        default=None, description="This computer's memory; null when it can't be read."
    )


class AdminTextCleanerToggleResponse(BaseModel):
    model_config = _RES
    state: Literal["starting", "stopping"]


# --------------------------------------------------------------------------- app update
# In-app update from Settings → Health and backups (LUM-1088).

AppUpdateRefusalCode = Literal[
    "checkout",
    "install_unknown",
    "auth_off",
    "version_pinned",
    "image_pinned",
    "backups_off",
    "no_stack_control",
    "no_manifest",
    "manifest_unavailable",
    "manifest_invalid",
    "manual_steps",
    "too_old",
    "compose_changed",
    "graph_busy",
    "part_busy",
    "in_progress",
    "previous_run_unresolved",
]

AppUpdateRunCode = Literal[
    "preflight_failed",
    "compose_invalid",
    "capture_failed",
    "pull_failed",
    "version_mismatch",
    "compose_mismatch",
    "backup_failed",
    "backup_skipped",
    "backup_partial",
    "up_failed",
    "health_failed",
    "migrations_failed",
    "safety_backup_failed",
    "restore_failed",
    "tags_not_restored",
    "rollback_up_failed",
    "rollback_health_failed",
    "stopped",
    "interrupted",
    "launch_failed",
    "no_stack_control",
]

# AppUpdateRefusalCode plus the two codes only the POST can answer.
AppUpdateErrorCode = Literal[
    "checkout",
    "install_unknown",
    "auth_off",
    "version_pinned",
    "image_pinned",
    "backups_off",
    "no_stack_control",
    "no_manifest",
    "manifest_unavailable",
    "manifest_invalid",
    "manual_steps",
    "too_old",
    "compose_changed",
    "graph_busy",
    "part_busy",
    "in_progress",
    "previous_run_unresolved",
    "target_changed",
    "launch_failed",
]


class AppUpdateError(BaseModel):
    """Body of every 409 / 502 / 503 from ``POST /api/v1/admin/update``.

    ``{"code": …}`` rather than the graph route's ``{"detail": …}``: the panel
    switches on a code, not on prose.
    """

    model_config = _RES
    code: AppUpdateErrorCode
    latest_version: Optional[str] = None  # target_changed
    detail_code: Optional[str] = (
        None  # launch_failed: stack-control's code or stack_control_outdated
    )


class AppUpdateManualStep(BaseModel):
    model_config = _RES
    id: str
    introduced_in: str
    text: str
    doc_url: str


class AppUpdateRefusal(BaseModel):
    model_config = _RES
    code: AppUpdateRefusalCode
    min_version: Optional[str] = None  # too_old
    manual_steps: List[AppUpdateManualStep] = Field(default_factory=list)  # manual_steps


class AppUpdateRun(BaseModel):
    model_config = _RES
    run_id: str
    phase: Literal[
        "starting",
        "preflight",
        "downloading",
        "backing_up",
        "restarting",
        "checking",
        "rolling_back",
        "done",
    ]
    result: Optional[Literal["succeeded", "failed", "rolled_back", "rollback_failed"]] = None
    code: Optional[AppUpdateRunCode] = None
    from_version: Optional[str] = None
    target_version: str
    snapshot_id: Optional[str] = None
    safety_snapshot_id: Optional[str] = None
    restored: bool = False
    started_at: str
    updated_at: Optional[str] = None
    finished_at: Optional[str] = None
    health_timeout_sec: Optional[int] = None
    log_file: Optional[str] = None
    # True for Core-derived results (interrupted, launch_failed without a file): the
    # panel keeps polling, because a late status file replaces them.
    derived: bool = False


class AdminAppUpdateState(BaseModel):
    model_config = _RES
    current_version: str
    latest_version: Optional[str] = None
    release_url: Optional[str] = None
    notes_markdown: Optional[str] = None
    notes_truncated: bool = False
    can_update: bool = False
    refusal: Optional[AppUpdateRefusal] = None
    run: Optional[AppUpdateRun] = None


class AppUpdateRunResponse(BaseModel):
    model_config = _RES
    run: Optional[AppUpdateRun] = None


class AppUpdateStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_version: str = Field(pattern=r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


class AppUpdateStartResponse(BaseModel):
    model_config = _RES
    run_id: str


class ErrorResponse(BaseModel):
    model_config = _RES
    error: str  # stable machine code
    detail: Optional[str] = None


__all__ = [
    "FeatureFlagState",
    "FeatureFlagsResponse",
    "LoginRequest",
    "LoginResponse",
    "UserDTO",
    "ChatMessageDTO",
    "ChatCompletionRequest",
    "ChatCompletionResponse",
    "ChatFollowUpsRequest",
    "ChatFollowUpsResponse",
    "ModelDescriptor",
    "ModelsResponse",
    "MemorySearchHit",
    "MemorySearchResponse",
    "RecentSession",
    "RecentSessionsResponse",
    "EntityCard",
    "EntitySearchResponse",
    "RiskTier",
    "DeniedActionItem",
    "ElevationCandidateItem",
    "PendingApprovalItem",
    "PendingApprovalsResponse",
    "ConnectorModeRequest",
    "ConnectorModeResponse",
    "ElevateRequest",
    "ElevateResponse",
    "ProposalExecuteWireResponse",
    "AuditEntry",
    "AuditEntryDTO",
    "AuditListResponse",
    "AuditReverseResponse",
    "WebPushKeys",
    "WebPushSubscriptionInput",
    "WebPushSubscriptionCreated",
    "WebPushSubscriptionPrefsPatch",
    "WebPushSubscriptionRedacted",
    "WebPushSubscriptionsListResponse",
    "VapidPublicKeyResponse",
    "CaptureTextRequest",
    "CaptureCreated",
    "OlderNotesAnswer",
    "OlderNotesOffer",
    "MeToolsItem",
    "MeToolsSummary",
    "MeToolsResponse",
    "MeLlmProviderItem",
    "MeLlmProvidersSummary",
    "MeLlmProvidersResponse",
    "MeNotificationChannelItem",
    "MeNotificationsSummary",
    "MeNotificationsResponse",
    "AdminDiagnosticsCore",
    "AdminDiagnosticsStoreItem",
    "AdminDiagnosticsCapabilityService",
    "AdminDiagnosticsCapabilities",
    "AdminDiagnosticsTools",
    "AdminDiagnosticsFoundationToolCatalog",
    "AdminDiagnosticsFoundationPermissions",
    "AdminDiagnosticsFoundationCapabilityRegistry",
    "AdminDiagnosticsFoundationSignals",
    "AdminDiagnosticsWarning",
    "AdminDiagnosticsSpeechToText",
    "AdminDiagnosticsTextToSpeech",
    "AdminDiagnosticsInbox",
    "AdminDiagnosticsTaskSkipReason",
    "AdminDiagnosticsTaskEntry",
    "AdminDiagnosticsTask",
    "TranscriptionSegment",
    "TranscriptionResult",
    "VoiceTranscribeResponse",
    "VoiceSpeakRequest",
    "StackStatusServiceItem",
    "StackStatusStorageItem",
    "StackStatusOllamaModel",
    "StackStatusMeta",
    "StackStatusResponse",
    "BackupStatusStoreItem",
    "BackupStatusResponse",
    "AdminDiagnosticsResponse",
    "IngestUploadQueuedResponse",
    "IngestJobProgressResponse",
    "IngestBatchSummaryResponse",
    "ErrorResponse",
]


# ── KG: merge two entries, with undo (LUM-965) ───────────────────────


class EntityMergeRequest(BaseModel):
    """``POST /api/v1/kg/entities/{id}/merge`` — the path entry survives."""

    model_config = _REQ
    other_id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1)  # the survivor's (path entry's) version
    other_version: int = Field(ge=1)
    keep_name: Literal["this", "other"] = "this"


class EntityMergeResponse(BaseModel):
    model_config = _RES
    entry: EntityCard  # the survivor after the merge
    merge_id: str


class EntityMergeHistoryItem(BaseModel):
    model_config = _RES
    merge_id: str
    # merged_in: this entry is the survivor. merged_out: this entry was merged
    # away and the merge was undone.
    direction: Literal["merged_in", "merged_out"]
    other_entity_id: str
    other_name: str
    origin: Literal["member", "auto_dedup", "review_queue", "admin"]
    merged_at: datetime
    undone_at: Optional[datetime] = None
    # merged_in, not undone, and the newest open merge into this entry.
    can_undo: bool
    # Set when merged_in and open but not the newest: the merge to undo first.
    newer_merge_id: Optional[str] = None
    # Undo would put a shared copy of the other entry back.
    restores_sharing: bool = False


class EntityHistoryResponse(BaseModel):
    model_config = _RES
    items: List[EntityMergeHistoryItem]  # newest first, at most 50


class EntityMovableMention(EntityMention):
    model_config = _RES
    relation_id: int


class EntityUndoMergeResponse(BaseModel):
    model_config = _RES
    restored: EntityCard
    survivor: EntityCard
    # On the survivor, added after the merge and not from it (at most 200).
    mentions_since: List[EntityMovableMention]
    # Recorded rows that could not be put back (moved on, purged, or slot taken).
    skipped_rows: int = 0


class EntityMoveMentionsRequest(BaseModel):
    model_config = _REQ
    to_entity_id: str = Field(min_length=1, max_length=64)
    relation_ids: List[int] = Field(min_length=1, max_length=200)
    version: int = Field(ge=1)  # the source (path) entry
    to_version: int = Field(ge=1)


class EntityMoveMentionsResponse(BaseModel):
    model_config = _RES
    moved: int
    source: EntityCard
    target: EntityCard


# ── split an entry that is really two (LUM-968) ─────────────────────────────


class EntitySplitRequest(BaseModel):
    model_config = _REQ
    version: int = Field(ge=1)  # the original (path) entry
    name: str = Field(min_length=1, max_length=256)  # the new entry's name
    # entity_relations.id is SERIAL (int4): an out-of-range id is a 422, not a 503
    relation_ids: List[Annotated[int, Field(ge=1, le=2147483647)]] = Field(
        min_length=1, max_length=300
    )
    # Extra other names only. The server always adds every name of the original.
    other_names: List[_EntityAlias] = Field(default_factory=list, max_length=1000)
    remove_from_original: List[_EntityAlias] = Field(default_factory=list, max_length=1000)


class EntitySplitGroup(BaseModel):
    model_config = _RES
    items: List[EntityMovableMention]
    co_mentioned: List[str]  # at most 3 names, most common first
    first_at: datetime
    last_at: datetime


class EntitySplitSuggestionsResponse(BaseModel):
    model_config = _RES
    groups: List[EntitySplitGroup]
    ungrouped: List[EntityMovableMention]
    total: int  # every mention the owner can open
    truncated: bool  # total > 300


class EntitySplitResponse(BaseModel):
    model_config = _RES
    original: EntityCard
    new: EntityCard
    moved: int
    shared_copy: bool  # the new entry got a household copy
    search_ready: bool  # the new entry's search point was written


# ── delete, hide, names Lumogis won't learn (LUM-966) ───────────────────────


class EntityNotBlocked(BaseModel):
    model_config = _RES
    name: str
    # used_by_other_entry: another live entry of the same kind uses the name, so it
    # keeps learning it. already_corrected: a kind correction already sends the
    # name elsewhere.
    reason: Literal["used_by_other_entry", "already_corrected"]


class EntityDeleteResponse(BaseModel):
    model_config = _RES
    deleted: bool = True
    entity_id: str
    # Display forms, canonical name first.
    blocked_names: List[str]
    not_blocked: List[EntityNotBlocked]
    # A shared/system copy existed and went with the entry.
    household_copy_removed: bool
    # entity_merges rows removed (the entry as winner, cascaded, and as loser).
    merges_removed: int


class EntityHideResponse(BaseModel):
    model_config = _RES
    entity_id: str
    hidden: bool


class NameRuleBlock(BaseModel):
    model_config = _RES
    name_norm: str
    display_name: str
    entity_type: str
    document_count: int
    created_at: datetime


class NameRuleCorrection(BaseModel):
    model_config = _RES
    name_norm: str
    display_name: str
    from_type: str
    to_type: str


class HiddenEntry(BaseModel):
    model_config = _RES
    entity_id: str
    name: str
    type: Optional[str] = None
    hidden_at: datetime


class NameRulesResponse(BaseModel):
    model_config = _RES
    blocked: List[NameRuleBlock]
    corrections: List[NameRuleCorrection]
    hidden: List[HiddenEntry]
    # Uncapped counts: each list is cut at 500 (newest first).
    blocked_total: int
    corrections_total: int
    hidden_total: int


class RemoveNameRuleRequest(BaseModel):
    model_config = _REQ
    kind: Literal["block", "retype"]
    name_norm: str = Field(min_length=1, max_length=512)
    # block: the blocked kind; retype: the kind the correction starts from.
    entity_type: str = Field(min_length=1, max_length=32)


class RereadDocument(BaseModel):
    model_config = _RES
    document_id: int
    title: str


class RemoveNameRuleResponse(BaseModel):
    model_config = _RES
    removed: bool = True
    restored_corrections: List[NameRuleCorrection]
    # The caller's current documents only (at most 50, most recent mention first).
    reread_documents: List[RereadDocument]
    reread_more: int = 0


# ── Me / shell state (navigation shell) ─────────────────────────────


class MeShellState(BaseModel):
    """What Lumogis Web's navigation shell shows for the signed-in user.

    Every field is required: a flag the server could not compute is sent as
    ``false`` / ``0`` (never omitted), so a client never has to guess a default.
    """

    model_config = _RES
    email_connected: bool = Field(
        description="The user has at least one email (IMAP) source.",
    )
    can_act: bool = Field(
        description=(
            "Lumogis can act for the user: a mailbox with sending on, a healthy "
            "capability tool with a write scope, or an item already waiting."
        ),
    )
    pending_approvals: int = Field(
        ge=0,
        description="Approvals, pending proposals and recoverable sends awaiting the user.",
    )
    voice_available: bool = Field(description="A speech-to-text backend is configured.")
    home_voice_available: bool = Field(
        description=(
            "Spoken answers can use the household's own voice: a text-to-speech backend "
            "is configured and its voice model is installed."
        ),
    )
    online_ai_allowed: bool = Field(
        description="The effective privacy mode allows remote (online) AI models.",
    )
    knowledge_graph_on: bool = Field(description="The knowledge graph is enabled.")
    speaker_linked: bool = Field(
        default=False,
        description="An admin linked this person to a Home Assistant person, phone and voiceprint.",
    )
    web_search_available: bool = Field(
        description=(
            "Web search is on and the member's privacy level allows online lookups, so the "
            "chat can offer Search the web (LUM-56)."
        ),
    )
    research_available: bool = Field(
        description=(
            "Web search is on for this member and a tested model at home can do deep "
            "research, so the chat can offer it (LUM-48)."
        ),
    )
    feeds_on: bool = Field(
        description="The user has at least one feed or web-page (rss/page) source.",
    )
    calendar_on: bool = Field(description="The user has at least one calendar.")
    paperless_on: bool = Field(description="The user has at least one Paperless source.")
    connected_apps_on: bool = Field(description="AI apps can connect to this Lumogis.")
    mailbox_count: int = Field(ge=0, description="How many email (IMAP) sources the user has.")
    family_with: Optional[list[str]] = Field(
        description=(
            "Names of the other people who can see Family. Empty when the user cannot see "
            "Family or nobody else can; null when the names could not be read."
        ),
    )
    account_label: Optional[str] = Field(
        description=(
            "The signed-in user's display label (display name, else email local part); "
            "null when unknown."
        ),
    )
    lists_available: bool = Field(
        description="Home Assistant is connected, so there are shared lists (LUM-1198).",
    )


# ── Admin Apps (LUM-1061) ────────────────────────────────────────────

AppPartId = Literal[
    "email",
    "feeds",
    "paperless",
    "knowledge_graph",
    "voice",
    "web_search",
    "home_assistant",
    "text_cleaner",
]
AppPartStatus = Literal[
    "on", "set_up", "not_set_up", "not_installed", "changing", "needs_attention"
]


class AdminAppPart(BaseModel):
    model_config = _RES
    id: AppPartId
    status: AppPartStatus
    members_set_up: Optional[int] = Field(
        default=None,
        ge=0,
        description="Members with this part set up (email, feeds, paperless); null otherwise.",
    )


class AdminAppsResponse(BaseModel):
    """Every optional part of Lumogis and its status. Counts only, never who."""

    model_config = _RES
    parts: list[AdminAppPart]
