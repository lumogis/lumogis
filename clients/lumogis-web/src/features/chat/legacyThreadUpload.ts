// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One-time upload of the chats an already-open tab still holds (LUM-994).
//
// Before this change a chat lived only in the tab's `sessionStorage`. The page
// now shows the saved chats from Core, so a thread written by the old build
// would vanish on the first load after the update. This sends each thread that
// has messages through the existing `PUT /conversations/{id}` and
// `POST /conversations/{id}/messages`, then removes the key.
//
//  * Sequential: one thread at a time, its messages in order. Core numbers
//    messages in arrival order, so the order of the requests is the order of the chat.
//  * Safe to repeat: message ids come from `messageIdForServerSync` (stable per
//    client message id) and Core ignores an id it already holds, so a run that
//    stopped halfway is simply run again.
//  * The key is removed only when every thread settled. A thread Core answers 404
//    for (deleted here or on another device, or not this member's) is skipped, not
//    retried. Any other failure keeps the key for the next page load.
//  * Chats uploaded this way are not added to memory unless continued: Core counts
//    messages from this route as already summarised (the plan's "no catch-up" rule).

import { ApiError, type ApiClient } from "../../api/client";
import {
  appendConversationMessage,
  upsertWebConversation,
} from "../../api/conversations";
import { clearPersistedThreads, readLegacyThreads, type LegacyThread } from "./threadStore";
import { messageIdForServerSync } from "./messageIdForServerSync";

type ThreadOutcome = "uploaded" | "skipped" | "failed";

async function uploadThread(client: ApiClient, thread: LegacyThread): Promise<ThreadOutcome> {
  // Only answers that finished are chat history; a half-written or failed answer is not.
  const messages = thread.messages.filter(
    (m) =>
      m.content.trim().length > 0 &&
      (m.role !== "assistant" || m.status === undefined || m.status === "complete"),
  );
  if (messages.length === 0) return "skipped";
  try {
    await upsertWebConversation(client, thread.id, {
      title: thread.title,
      ...(thread.model ? { model: thread.model } : {}),
    });
    for (const m of messages) {
      await appendConversationMessage(client, thread.id, {
        message_id: messageIdForServerSync(m.id),
        role: m.role,
        content: m.content,
        ...(thread.model ? { model: thread.model } : {}),
      });
    }
    return "uploaded";
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return "skipped";
    return "failed";
  }
}

async function run(client: ApiClient): Promise<void> {
  const threads = readLegacyThreads();
  if (threads === null) return;
  let allSettled = true;
  for (const thread of threads) {
    const outcome = await uploadThread(client, thread);
    if (outcome === "failed") allSettled = false;
  }
  if (allSettled) clearPersistedThreads();
}

let inFlight: Promise<void> | null = null;

/**
 * Upload the threads the old per-tab store left in this tab, then remove the key.
 * Never throws. Concurrent calls share one run (single-flight per page load).
 */
export function uploadLegacyThreads(client: ApiClient): Promise<void> {
  inFlight ??= run(client)
    .catch(() => undefined)
    .finally(() => {
      inFlight = null;
    });
  return inFlight;
}
