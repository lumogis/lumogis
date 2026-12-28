// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Hand-written types for the chat-completions wire contract.
//
// Pinned against the shipped server in:
//
//  * `orchestrator/models/api_v1.py:46–80`
//    (`ChatMessageDTO`, `ChatCompletionRequest`, `ChatCompletionResponse`,
//     `ModelDescriptor`, `ModelsResponse`).
//  * `orchestrator/routes/api_v1/chat.py` (request → loop.ask_stream wiring).
//  * `orchestrator/routes/chat.py:177–225` (`_sse_chunk`, `stream_completion`)
//    — the SSE chunk shape this client parses.
//
// We hand-write these instead of relying on `openapi-typescript` output for the
// same reason `auth.ts` does: the file ships before `npm run codegen` is run,
// and the parent plan §"Pass 1.2 Chat" handoff line 74 explicitly says
// "Pass 1.2 hand-writes its DTOs the same way `src/api/auth.ts` does, then
//  `codegen` lands when the OpenAPI surface is consumed in volume."
//
// If a future shipped change drifts these shapes, the orchestrator-side
// snapshot test (`tests/test_api_v1_openapi_snapshot.py`, parent plan
// Phase 0 DoD) will catch it before any client work breaks.

import type { ChatAttachmentTurnInfo } from "./chatAttachments";

export type ChatRole = "system" | "user" | "assistant";

export interface ChatMessageDTO {
  role: ChatRole;
  content: string;
}

export interface ChatCompletionRequest {
  model: string;
  messages: ChatMessageDTO[];
  /** Default true on the wire; we always set it explicitly so it is auditable. */
  stream: boolean;
  /** LUM-994: save this turn in the chat with this id (a UUID the page minted for a new chat). */
  conversation_id?: string;
  /** LUM-994: the id of this question; required with `conversation_id`. */
  user_message_id?: string;
  /**
   * LUM-994: the id of the newest saved message the page knows. When it is not the
   * chat's latest, Core answers 409 `stale_history`. `null` for a chat not yet saved.
   */
  after_message_id?: string | null;
  /**
   * LUM-1015: the saved user message this turn replaces (Regenerate, Edit, Retry). Core
   * deletes it and every later row. Needs `after_message_id`; streamed requests only.
   */
  replaces_message_id?: string | null;
  /**
   * LUM-1017: the files and photos attached to this question, uploaded first and `ready`
   * (`POST /api/v1/chat/attachments`). Needs `conversation_id`. Sent only when non-empty.
   */
  attachment_ids?: string[];
  /**
   * LUM-1040: file a NEW saved chat in this project. Sent while the chat has no id yet and
   * never after; needs `conversation_id`. An existing chat keeps its stored project.
   */
  project_id?: string;
  /**
   * LUM-878: "Ask online": answer this Auto question through the online model. Only with
   * `model: "auto"` (422 `route_hint_requires_auto` otherwise); ignored when local only.
   */
  route_hint?: "cloud";
  /**
   * LUM-56: look this question up on the web first. Sent only when true; Core ignores it when
   * web search is off or the member's privacy level does not allow online lookups.
   */
  web_search?: boolean;
}

/**
 * LUM-878: where an answer was made. On the first chunk (`lumogis.route`) and on a saved
 * answer (`route`). Mirrors `ChatRouteDTO` in `orchestrator/models/api_v1.py`. A saved answer
 * has no reasons. `cleaned` (LUM-1127) is online too, with a text the member read and approved.
 */
export interface ChatRoute {
  path: "local" | "cloud" | "cleaned";
  /** The person chose Auto; `model` is then the model Auto used. */
  auto: boolean;
  /** The model that answered. */
  model: string;
  reasons: string[];
  /** Something Auto keeps on this computer (a filed email, a photo) went online, by choice. */
  kept_local_sent: boolean;
  /** LUM-1127: names and numbers hidden in the text that was sent (`cleaned` only). */
  hidden_items?: number;
}

export interface DocumentCitationDTO {
  chunk_index: number | null;
  file_path: string;
  score: number;
  score_kind: string;
  /** The library document the caller may open; null/absent = cannot open (LUM-1015). */
  document_id?: number | null;
  /** The opening text of the cited chunk; absent when `document_id` is. */
  snippet?: string | null;
  /** LUM-972: the page(s) the cited chunk came from (1-based); absent when unknown. */
  page_start?: number | null;
  page_end?: number | null;
  /** LUM-1037: whose file this is, for the reader (never stored); absent = not counted. */
  whose?: "yours" | "household" | null;
}

/** LUM-1037: a name in an answer that Core says links to an entry the reader can open. */
export interface EntryRef {
  entity_id: string;
  text: string;
}

/**
 * Transient stream status (LUM-876). Not part of the answer: show it while the
 * assistant bubble is empty and drop it when the first token arrives. Sent on
 * an empty-delta chunk, e.g. when a cold local model is loading.
 */
export interface LumogisStreamStatus {
  code: string;
  message: string;
}

/** LUM-994: the ids Core gave this turn, sent on the first chunk of a saved turn. */
export interface LumogisConversationMeta {
  conversation_id: string;
  user_message_id: string;
  assistant_message_id: string;
}

/**
 * LUM-1013: one thing an answer did, shown under it ("Searched your documents: 3 found").
 * One shape on the stream (`lumogis.step`) and in a saved message (`steps`). Never a tool's
 * arguments or results. Mirrors `MessageStep` in `orchestrator/models/api_v1.py`.
 */
export interface MessageStep {
  kind: "documents" | "tool" | "web";
  label: string;
  /** Documents and web steps. */
  count?: number | null;
  /** LUM-56: web steps only; the search words Core sent (never present for a private-looking query). */
  query?: string | null;
  /** Tool steps only; stored by Core, not shown. */
  tool?: string | null;
  /** The tool can change something (used by a later "regenerate" warning). */
  write?: boolean;
  /** False when Lumogis itself refused the call (it did not run). */
  ran?: boolean;
  /** LUM-976: a sensitive tool call Lumogis did not run because it needs the member's approval (with `ran: false`). */
  needs_approval?: boolean;
}

/**
 * LUM-1013: how full the chat's history is for this model, on the first chunk of a turn.
 * `history_share` is the untrimmed history over the plain-turn slice (1.0 = exactly full);
 * `history_dropped` counts messages left out on THIS turn.
 */
export interface LumogisContextFit {
  history_dropped: number;
  history_share: number;
}

/** LUM-56: a web page whose text reached the model (first chunk `lumogis.web_sources`). */
export interface WebSource {
  url: string;
  title: string;
  host: string;
}

export interface LumogisChatExtensions {
  context_citations?: DocumentCitationDTO[];
  status?: LumogisStreamStatus;
  conversation?: LumogisConversationMeta;
  /** LUM-1017: what the model got of each file attached to this turn (first chunk only). */
  attachments?: ChatAttachmentTurnInfo[];
  /** LUM-1013: a piece of the model's thinking (empty-delta chunk). Never answer text. */
  thinking?: string;
  /** LUM-1013: one step the answer took (empty-delta chunk). */
  step?: MessageStep;
  /** LUM-1013: history fit, first chunk only. */
  context?: LumogisContextFit;
  /** LUM-878: where this answer is made, first chunk only. */
  route?: ChatRoute;
  /** LUM-1037: names of entries in the finished answer; a saved answer's last model-side chunk. */
  entities?: EntryRef[];
  /** LUM-56: the web pages whose text reached the model; first chunk only. */
  web_sources?: WebSource[];
  /** LUM-1188: this chunk's `delta.content` is an error sentence from a failed model, not answer text. */
  error?: boolean;
}

/**
 * Single SSE `data:` payload. Mirrors the OpenAI chat-completion-chunk shape
 * emitted by `routes/chat.py::_sse_chunk` (the v1 façade reuses the same
 * generator — see `routes/api_v1/chat.py:140`).
 *
 * Note: `delta` may be sparse — the first chunk carries `{ role: "assistant",
 * content: "" }`, every text chunk carries `{ content: "<delta>" }`, and the
 * final chunk carries `{}` with `finish_reason: "stop"`.
 */
export interface ChatCompletionChunk {
  id: string;
  object: "chat.completion.chunk";
  created: number;
  model: string;
  choices: Array<{
    index: number;
    delta: { role?: ChatRole; content?: string };
    finish_reason: "stop" | "length" | null;
  }>;
  lumogis?: LumogisChatExtensions;
}

/** Wire-literal error details verified against shipped `routes/api_v1/chat.py`. */
export const CHAT_ERROR_LITERALS = {
  LAST_MESSAGE_MUST_BE_USER: "last_message_must_be_user",
  SYSTEM_MESSAGE_POSITION: "system_message_position",
  /** `detail` for 503: `{error:"llm_provider_unavailable", model}` */
  LLM_PROVIDER_UNAVAILABLE: "llm_provider_unavailable",
  /** `detail` for 503: `{error:"llm_provider_key_missing", model}` */
  LLM_PROVIDER_KEY_MISSING: "llm_provider_key_missing",
  /** `detail` prefixed with `invalid_model:` then the model id */
  INVALID_MODEL_PREFIX: "invalid_model:",
  /** LUM-994 saved turns: 404, the chat was deleted (or is not yours). */
  CONVERSATION_NOT_FOUND: "conversation_not_found",
  /** LUM-994: 409, this question id was already saved. */
  DUPLICATE_MESSAGE_ID: "duplicate_message_id",
  /** LUM-994: 409, the chat has newer messages than the page knew. */
  STALE_HISTORY: "stale_history",
  /** LUM-994: 503, Core could not save the chat; the model was not called. */
  CONVERSATION_STORE_UNAVAILABLE: "conversation_store_unavailable",
} as const;
