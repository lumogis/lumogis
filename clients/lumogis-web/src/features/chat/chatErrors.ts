// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Chat error and status copy (LUM-1015). Maps wire literals to plain sentences;
// the literal itself is never shown.

import { statusSentence } from "@/copy/errors";

import { attachmentSendError } from "./attachments/copy";

export const STALE_HISTORY_COPY =
  "This chat changed on another device. Check the new messages, then send again.";
export const CHAT_DELETED_COPY = "This chat was deleted.";
export const MESSAGE_NOT_FOUND_COPY = "That message is no longer in this chat. The chat was reloaded.";
export const ANSWER_IN_PROGRESS_COPY =
  "An answer is still being written. Wait for it to finish, then try again.";
export const GENERIC_ANSWER_ERROR_COPY = "Something went wrong while answering. Try again.";
export const STILL_WORKING_COPY = "Still working on it — a local model can take a while to start.";
export const EMPTY_ANSWER_COPY = "The model returned no content.";
export const MODEL_GONE_COPY = "This chat used a model that is no longer here. Pick another one below.";
export const NO_MODEL_CAN_ANSWER_COPY =
  "No AI model can answer yet. An admin can set one up in Settings → AI models. An online AI key alone isn't enough: online AI must also be allowed in Settings → Privacy.";
export const KEPT_LOCAL_NEEDS_MODEL_COPY =
  "This chat holds something that stays on this computer, and there is no AI model here to read it. Start a new chat, or pick an online model yourself.";
export const LOCAL_AI_UNREACHABLE_COPY =
  "Lumogis can't reach the AI on this computer right now. Try again in a minute, or pick an online model yourself.";
export const IDLE_TIMEOUT_COPY = "Lumogis stopped responding. Check the connection, then Retry.";

/** Map shipped wire literals to user-facing copy. */
export function humaniseChatError(status: number, detail: string): string {
  // LUM-1017: Core refused the files named on the turn.
  const attachmentCopy = attachmentSendError(status, detail);
  if (attachmentCopy !== null) return attachmentCopy;
  if (status === 503 && detail === "llm_provider_key_missing") {
    return "No online AI service has a key yet. Add one in Settings → AI models.";
  }
  if (status === 503 && detail === "llm_provider_unavailable") {
    return "The model is unavailable right now. Try again in a moment.";
  }
  if (status === 503 && detail === "conversation_store_unavailable") {
    return "Lumogis could not save this chat right now. Try again.";
  }
  if (status === 404 && detail === "conversation_not_found") {
    return CHAT_DELETED_COPY;
  }
  if (status === 404 && detail === "message_not_found") {
    return MESSAGE_NOT_FOUND_COPY;
  }
  if (status === 409 && detail === "stale_history") {
    return STALE_HISTORY_COPY;
  }
  if (status === 409 && detail === "answer_in_progress") {
    return ANSWER_IN_PROGRESS_COPY;
  }
  if (status === 400 && detail === "last_message_must_be_user") {
    return "The last message must be from you. Reload the conversation and try again.";
  }
  if (status === 400 && detail === "system_message_position") {
    return "System messages must appear before any user message.";
  }
  if (status === 400 && detail.startsWith("invalid_model:")) {
    // No name: it can be an id the member never saw.
    return MODEL_GONE_COPY;
  }
  if (status === 503 && detail === "no_local_model") {
    return NO_MODEL_CAN_ANSWER_COPY;
  }
  if (status === 503 && detail === "kept_local_needs_local_model") {
    return KEPT_LOCAL_NEEDS_MODEL_COPY;
  }
  if (status === 503 && detail === "local_ai_unreachable") {
    return LOCAL_AI_UNREACHABLE_COPY;
  }
  if (status === 401) {
    return statusSentence(401);
  }
  return GENERIC_ANSWER_ERROR_COPY;
}

export function humaniseStreamError(literal: string): string {
  if (literal === "malformed_chunk") return "The server sent an unreadable chunk.";
  if (literal === "empty_response_body") return "The server returned an empty stream.";
  return GENERIC_ANSWER_ERROR_COPY;
}

/**
 * LUM-1009: while Core is still downloading the chat model, any failed send is most likely
 * that. The household sees the real reason instead of a generic error. The wording says
 * "kept" only where the question really stays in the composer.
 */
export const CHAT_MODEL_DOWNLOADING_COPY =
  "Lumogis is still downloading its chat model. Your question is kept — send it again when chat is ready.";
export const CHAT_MODEL_DOWNLOADING_NOT_KEPT_COPY =
  "Lumogis is still downloading its chat model. Send your question again when chat is ready.";

export function chatFailureCopy(
  normalCopy: string,
  chatDownloading: boolean,
  draftKept = true,
): string {
  if (!chatDownloading) return normalCopy;
  return draftKept ? CHAT_MODEL_DOWNLOADING_COPY : CHAT_MODEL_DOWNLOADING_NOT_KEPT_COPY;
}

/**
 * The error literal of a failed chat request: `detail` when it is a string, `detail.error` when
 * that is, else the JSON of `detail`, else the status text. Never throws. Shared by the saved
 * chat (`ChatPage`) and the temporary chat (`useTemporaryChat`).
 */
export async function readErrorDetail(res: Response): Promise<string> {
  try {
    const body = (await res.clone().json()) as { detail?: unknown };
    const d = body?.detail;
    if (typeof d === "string") return d;
    if (d !== null && typeof d === "object") {
      const err = (d as { error?: unknown }).error;
      if (typeof err === "string") return err;
      return JSON.stringify(d);
    }
    return res.statusText || "request_failed";
  } catch {
    return res.statusText || "request_failed";
  }
}
