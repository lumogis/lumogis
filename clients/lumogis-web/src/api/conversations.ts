// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Conversation history API client (LUM-162). Chats are saved on the server (LUM-994):
// the list, the detail and the rename read and write those saved chats.

import type { ChatMessageDTO, ChatProposal, ChatRoute, EntryRef, MessageStep } from "./chat";
import type { UsedFact } from "./facts";
import type { MessageAttachment } from "./chatAttachments";
import { apiErrorFrom, type ApiClient } from "./client";

// LUM-582 Rung 1 — household conversation sharing (synchronous publish).
export interface ConversationShareFields {
  share_status?: "personal" | "shared";
  is_owner?: boolean;
  can_share?: boolean;
  shared_summary?: string | null;
  /**
   * LUM-1048: "Shared by {member}" on another member's shared row — the LUM-585 label
   * (display name, else email local part; never an email). Null on own and system rows.
   */
  shared_by?: string | null;
}

export interface ConversationSummary extends ConversationShareFields {
  conversation_id: string;
  title: string;
  summary: string;
  ended_at: string;
  scope: string;
  message_count: number | null;
  /** LUM-1014: the owner pinned this saved chat. */
  pinned?: boolean;
  /** LUM-1040: the project the caller filed their OWN chat in; null on every other row. */
  project_id?: string | null;
  /** Off the chat list (owner only). */
  archived?: boolean;
}

/**
 * A saved answer's fate (LUM-994). A `streaming` row older than 15 minutes reads as `stopped`
 * unless Core is still writing it (LUM-1050).
 */
export type ConversationMessageStatus = "complete" | "streaming" | "stopped" | "error";

/** One cited chunk, as the first chunk of the chat stream sends it (`routes/chat.py`). */
export interface ConversationSourceRef {
  chunk_index?: number | null;
  file_path: string;
  score?: number;
  score_kind?: string;
  /** LUM-1015: re-checked for the reader on every read. Absent on chats saved before. */
  document_id?: number | null;
  snippet?: string | null;
  /** LUM-972: the page(s) of the cited chunk. Absent on chats saved before pages existed. */
  page_start?: number | null;
  page_end?: number | null;
  /** LUM-1037: "yours" / "household" for this reader, set by Core on every read; never stored. */
  whose?: "yours" | "household" | null;
}

/** A marketplace search of the owner's browser that this answer still waits for (LUM-1211). */
export interface ActiveSearch {
  id: string;
  state: "waiting" | "running";
  site: "facebook" | "ebay" | "gumtree";
  /** Offers read, of `total`; both 0 until the browser has the list. */
  done: number;
  total: number;
}

/** A deep research run that this answer still waits for (LUM-48). */
export interface ActiveResearch {
  id: string;
  step: "waiting" | "planning" | "searching" | "reading" | "writing";
  /** Pages read, of `total`; both 0 until the first page. */
  done: number;
  total: number;
}

export interface ConversationMessage {
  message_id: string;
  /** LUM-1211: owner only, null or absent once the search has ended. */
  search?: ActiveSearch | null;
  /** LUM-48: owner only, null or absent once the run has ended. */
  research?: ActiveResearch | null;
  /** LUM-1047: the caller's own thumbs on this answer; null when unrated. */
  rating?: "up" | "down" | null;
  /** LUM-1212: the prepared card under this answer; owner only, null when there is none. */
  proposal?: ChatProposal | null;
  /** The chat's order, assigned by the database (LUM-994). */
  seq: number;
  role: "user" | "assistant" | "system";
  content: string;
  status: ConversationMessageStatus;
  /** The model hit its length limit; `status` stays "complete" (LUM-1015). */
  cut_off?: boolean;
  created_at: string;
  model: string | null;
  source_refs?: ConversationSourceRef[] | null;
  /** LUM-1017: files and photos attached to a user message; owner only, absent or null otherwise. */
  attachments?: MessageAttachment[] | null;
  /** LUM-1013: the model's thinking for an answer. Display only; never part of `content`. */
  thinking?: string | null;
  /** LUM-1013: what the answer did (documents searched, tools used). */
  steps?: MessageStep[] | null;
  /**
   * LUM-1014: ids of this message and its versions (same parent), ordered by `seq`; null or
   * absent when there is only one. The shown version is this message.
   */
  siblings?: string[] | null;
  /** True when a version's text differs (an edit); false for regenerates: arrows go on the answer. */
  siblings_differ?: boolean;
  /** LUM-878: where an answer was made; null for a question or an answer saved before. */
  route?: ChatRoute | null;
  /** LUM-1037: names of entries in this answer the reader can open; null when none. */
  entity_refs?: EntryRef[] | null;
  /** LUM-1222: the facts this answer used that the reader may still see. */
  fact_refs?: UsedFact[] | null;
}

export interface ConversationDetail extends ConversationShareFields {
  conversation_id: string;
  title: string;
  summary: string;
  topics: string[];
  entities: string[];
  ended_at: string;
  scope: string;
  messages: ConversationMessage[];
  /** The chat's last model. */
  model?: string | null;
  /** True for another member's household-shared chat: summary view only. */
  read_only?: boolean;
  /** LUM-1014 */
  pinned?: boolean;
  /** LUM-1040: the project the caller filed their own chat in; null otherwise. */
  project_id?: string | null;
  /** Off the chat list (owner only). */
  archived?: boolean;
}

export interface ConversationListResponse {
  conversations: ConversationSummary[];
  /** Opaque cursor for the next page; null or absent on the last page. */
  next_cursor?: string | null;
  /** LUM-1014: the caller's pinned chats, newest pin first; first page only. */
  pinned?: ConversationSummary[];
  /** The caller has an archived chat; first page of their own list only. */
  has_archived?: boolean;
}

export type ChatSummaryStatus = "queued" | "up_to_date" | "pending" | "empty" | "unavailable";

export interface ConversationSummariseResponse {
  status: ChatSummaryStatus;
}

export interface ConversationDeleteResponse {
  deleted: boolean;
  conversation_id: string;
  partial: boolean;
}

export interface ConversationContinueResponse {
  seed_messages: ChatMessageDTO[];
  conversation_id: string | null;
}

/** LUM-1048: `mine` = the caller's own chats; `household` = other members' shared chats. */
export type ConversationSection = "mine" | "household";

export interface ListConversationsParams {
  cursor?: string | null;
  limit?: number;
  section?: ConversationSection;
  /** LUM-1040: only the caller's own chats in this project. */
  projectId?: string;
  /** Only the caller's own archived chats. */
  archived?: boolean;
}

export async function listConversations(
  client: ApiClient,
  params: ListConversationsParams = {},
  signal?: AbortSignal,
): Promise<ConversationListResponse> {
  const query = new URLSearchParams();
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  if (params.cursor) query.set("cursor", params.cursor);
  if (params.section) query.set("section", params.section);
  if (params.projectId) query.set("project_id", params.projectId);
  if (params.archived) query.set("archived", "true");
  const qs = query.toString();
  return client.getJson<ConversationListResponse>(
    `/api/v1/conversations${qs ? `?${qs}` : ""}`,
    { signal },
  );
}

/** LUM-1049: a highlighted part of a text, Unicode code-point offsets, end exclusive. */
export interface TextSpan {
  start: number;
  end: number;
}

export interface ConversationSearchMatch {
  field: "title" | "message" | "summary";
  /** Only for `message`: the matching message of the caller's own chat. */
  message_id?: string | null;
  role?: "user" | "assistant" | null;
  /** Plain text, at most about 160 code points. */
  snippet: string;
  highlights: TextSpan[];
  /** The match sits in a version of the chat that is not the one shown now. */
  in_other_version?: boolean;
}

export interface ConversationSearchHit extends ConversationSummary {
  match: ConversationSearchMatch;
}

export interface ConversationSearchResponse {
  results: ConversationSearchHit[];
  next_cursor?: string | null;
}

export interface SearchConversationsParams {
  q: string;
  limit?: number;
  cursor?: string | null;
  /** LUM-1040: search one project only; leave out for "All projects". */
  projectId?: string;
}

export async function searchConversations(
  client: ApiClient,
  params: SearchConversationsParams,
  signal?: AbortSignal,
): Promise<ConversationSearchResponse> {
  const query = new URLSearchParams({ q: params.q });
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  if (params.cursor) query.set("cursor", params.cursor);
  if (params.projectId) query.set("project_id", params.projectId);
  return client.getJson<ConversationSearchResponse>(
    `/api/v1/conversations/search?${query.toString()}`,
    { signal },
  );
}

export async function getConversation(
  client: ApiClient,
  conversationId: string,
  signal?: AbortSignal,
): Promise<ConversationDetail> {
  return client.getJson<ConversationDetail>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
    { signal },
  );
}

export async function deleteConversation(
  client: ApiClient,
  conversationId: string,
): Promise<ConversationDeleteResponse> {
  return client.delete<ConversationDeleteResponse>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
  );
}

// LUM-582 Rung 1 — share a conversation with the household (synchronous). The
// conversation id IS the backing session id; the publish route is keyed by
// session. ``shared_summary`` is the editable household-facing summary.
export async function publishConversation(
  client: ApiClient,
  conversationId: string,
  body: { shared_summary?: string } = {},
): Promise<unknown> {
  return client.postJson<{ scope: "shared"; shared_summary?: string }, unknown>(
    `/api/v1/sessions/${encodeURIComponent(conversationId)}/publish`,
    { scope: "shared", ...body },
  );
}

export async function unpublishConversation(
  client: ApiClient,
  conversationId: string,
): Promise<void> {
  return client.delete<void>(
    `/api/v1/sessions/${encodeURIComponent(conversationId)}/publish`,
  );
}

export async function continueConversation(
  client: ApiClient,
  conversationId: string,
  body?: { model?: string; summary_only?: boolean },
): Promise<ConversationContinueResponse> {
  return client.postJson<{ model?: string; summary_only?: boolean }, ConversationContinueResponse>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/continue`,
    body ?? {},
  );
}

export async function appendConversationMessage(
  client: ApiClient,
  conversationId: string,
  body: {
    message_id: string;
    role: "user" | "assistant" | "system";
    content: string;
    model?: string;
  },
): Promise<ConversationMessage> {
  return client.postJson<
    { message_id: string; role: "user" | "assistant" | "system"; content: string; model?: string },
    ConversationMessage
  >(`/api/v1/conversations/${encodeURIComponent(conversationId)}/messages`, body);
}

export async function upsertWebConversation(
  client: ApiClient,
  conversationId: string,
  body: { title?: string; model?: string },
): Promise<ConversationSummary> {
  return client.putJson<{ title?: string; model?: string }, ConversationSummary>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
    body,
  );
}

/** Rename a chat (LUM-994). The title is trimmed server-side; empty or over 200 characters is a 422. */
export async function renameConversation(
  client: ApiClient,
  conversationId: string,
  title: string,
): Promise<ConversationSummary> {
  return client.putJson<{ title: string }, ConversationSummary>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
    { title },
  );
}

/**
 * Ask Core to summarise a chat now (LUM-994). Fire and forget when a chat is left;
 * Share reads the answer (`unavailable` means no local summary model).
 */
export async function requestChatSummary(
  client: ApiClient,
  conversationId: string,
): Promise<ConversationSummariseResponse> {
  return client.postJson<Record<string, never>, ConversationSummariseResponse>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/summarise`,
    {},
  );
}

/**
 * Show the version that holds `messageId` (LUM-1014) and get the chat back. Core remembers the
 * shown version per chat, so every device shows the same one. 409 `answer_in_progress` while
 * the shown answer is still being written.
 */
export async function switchBranch(
  client: ApiClient,
  conversationId: string,
  messageId: string,
): Promise<ConversationDetail> {
  return client.postJson<{ message_id: string }, ConversationDetail>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/branch`,
    { message_id: messageId },
  );
}

/** Copy the chat up to an answer into a new chat of your own (LUM-1014). */
export async function forkConversation(
  client: ApiClient,
  conversationId: string,
  messageId: string,
): Promise<ConversationSummary> {
  return client.postJson<{ message_id: string }, ConversationSummary>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/fork`,
    { message_id: messageId },
  );
}

/** Pin or unpin a saved chat (LUM-1014). 409 `too_many_pinned` at 50. */
export async function setPinned(
  client: ApiClient,
  conversationId: string,
  pinned: boolean,
): Promise<ConversationSummary> {
  return client.putJson<{ pinned: boolean }, ConversationSummary>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
    { pinned },
  );
}

/** Archive a saved chat or bring it back. */
export async function setArchived(
  client: ApiClient,
  conversationId: string,
  archived: boolean,
): Promise<ConversationSummary> {
  return client.putJson<{ archived: boolean }, ConversationSummary>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
    { archived },
  );
}

/** LUM-1212: remember what the member did with a prepared card. `declined` removes it. */
export function setProposalState(
  client: ApiClient,
  conversationId: string,
  messageId: string,
  state: "done" | "declined",
): Promise<{ state: string }> {
  return client.putJson<{ state: string }, { state: string }>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/proposal`,
    { state },
  );
}

/** LUM-1047: rate one of your own saved answers up or down (changes an earlier rating). */
export async function setMessageRating(
  client: ApiClient,
  conversationId: string,
  messageId: string,
  rating: "up" | "down",
): Promise<{ message_id: string; rating: "up" | "down" }> {
  return client.putJson<{ rating: "up" | "down" }, { message_id: string; rating: "up" | "down" }>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/rating`,
    { rating },
  );
}

/** LUM-1047: remove your rating of an answer (204, also when there was none). */
export async function clearMessageRating(
  client: ApiClient,
  conversationId: string,
  messageId: string,
): Promise<void> {
  await client.delete(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/rating`,
  );
}

/** Move a saved chat into a project, or out of one with `null` (LUM-1040). 404 `project_not_found`. */
export async function moveToProject(
  client: ApiClient,
  conversationId: string,
  projectId: string | null,
): Promise<ConversationSummary> {
  return client.putJson<{ project_id: string | null }, ConversationSummary>(
    `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
    { project_id: projectId },
  );
}

/** LUM-1211: stop a marketplace search. 404: it has ended already, which is as good. */
export async function stopBrowserSearch(client: ApiClient, searchId: string): Promise<void> {
  const res = await client.fetch(`/api/v1/browser/searches/${encodeURIComponent(searchId)}/stop`, { method: "POST" });
  if (!res.ok && res.status !== 404) throw await apiErrorFrom(res);
}

/** LUM-48: stop a research run. A run that has already ended is not an error. */
export async function stopResearch(client: ApiClient, runId: string): Promise<void> {
  const res = await client.fetch(`/api/v1/research/${encodeURIComponent(runId)}/stop`, { method: "POST" });
  if (!res.ok && res.status !== 404) throw await apiErrorFrom(res);
}
