// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Ask an online model with names and numbers hidden (LUM-1127). Mirrors the `Cleaned*` models
// in `orchestrator/models/api_v1.py` (`tests/api/cleanedChatContract.test.ts` ties the lists to
// the OpenAPI snapshot). Core makes the text; this file never sends one back, only the choices
// and the digest of the text the member saw.

import type { ApiClient } from "./client";
import type { ChatMessageDTO } from "./chat";

export const STAYS_HOME_REASONS = [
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
] as const;
export type StaysHomeReason = (typeof STAYS_HOME_REASONS)[number];

export const LEFT_OUT_REASONS = ["health", "money_paper", "id_document", "photo", "unsure"] as const;
export type LeftOutReason = (typeof LEFT_OUT_REASONS)[number];

export interface CleanedAsk {
  model: string;
  question?: string;
  /** A saved question, asked again online. */
  question_message_id?: string;
  conversation_id?: string;
  /** A temporary chat: its turns, and one id for the whole chat. */
  history?: ChatMessageDTO[];
  temporary_chat_id?: string;
  attachment_ids?: string[];
}

export interface CleanedPart {
  id: string;
  kind: "earlier" | "extract" | "question";
  role: "user" | "assistant";
  /** Where an extract comes from; for the member only, never sent. */
  source: string | null;
  text: string;
}

export interface CleanedItem {
  label: string;
  value: string;
  type: string;
  unsure: boolean;
  can_show: boolean;
  shown: boolean;
}

export interface CleanedLeftOut {
  kind: "earlier" | "extract";
  reason: LeftOutReason;
  source: string | null;
}

export interface CleanedPreview {
  id: string;
  model: string;
  digest: string;
  system: string;
  text: string;
  hidden_items: number;
  expires_in_s: number;
  parts: CleanedPart[];
  items: CleanedItem[];
}

export interface CleanedAnswer {
  /** `core_command` (LUM-1211): Core answers this itself, so it is sent the ordinary way. */
  state: "ready" | "stays_home" | "core_command";
  reason: StaysHomeReason | null;
  left_out: CleanedLeftOut[];
  preview: CleanedPreview | null;
}

/** The member's choices: always the whole wanted state. */
export interface CleanedChoice {
  /** Labels whose value may go. */
  show: string[];
  /** Words to hide everywhere. */
  hide: string[];
  /** Ids of parts to leave out. */
  remove: string[];
}

export interface CleanedSent {
  model: string;
  sent_at: string;
  system: string;
  text: string;
  items: Array<{ label: string; value: string; type: string }>;
}

/** What the member approved: the preview and the digest of the text they saw. */
export interface ApprovedText {
  id: string;
  digest: string;
  model: string;
}

const BASE = "/api/v1/chat/cleaned";

export function prepareCleaned(client: ApiClient, ask: CleanedAsk, signal: AbortSignal): Promise<CleanedAnswer> {
  return client.postJson<CleanedAsk, CleanedAnswer>(BASE, ask, { signal });
}

export function changeCleaned(client: ApiClient, id: string, choice: CleanedChoice): Promise<CleanedAnswer> {
  return client.patchJson<CleanedChoice, CleanedAnswer>(`${BASE}/${encodeURIComponent(id)}`, choice);
}

export function cancelCleaned(client: ApiClient, id: string): Promise<void> {
  return client.delete(`${BASE}/${encodeURIComponent(id)}`);
}

/** Send exactly the approved text. The answer is the ordinary chat stream. */
export function sendCleaned(
  client: ApiClient,
  approved: ApprovedText,
  ids: { user_message_id?: string; after_message_id?: string | null },
  signal: AbortSignal,
): Promise<Response> {
  return client.fetch(`${BASE}/${encodeURIComponent(approved.id)}/send`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ digest: approved.digest, ...ids }),
    signal,
  });
}

/** What one of the member's own answers sent online. */
export function getSentText(client: ApiClient, conversationId: string, messageId: string): Promise<CleanedSent> {
  return client.getJson<CleanedSent>(
    `${BASE}/sent/${encodeURIComponent(conversationId)}/${encodeURIComponent(messageId)}`,
  );
}
