// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What is left of the per-tab chat-thread store (LUM-994).
//
// Chats are saved on the server as you go and Lumogis Web shows them through
// TanStack Query (`useConversations.ts`), so a transcript is never written to
// `sessionStorage` any more. This module keeps only two things for one release:
//
//  * `readLegacyThreads()` — the threads an already-open tab wrote before the
//    update, read once by `legacyThreadUpload.ts` so they are not lost;
//  * `clearPersistedThreads()` — removes that key. Sign-out runs it
//    (`auth/clientStateBoundary.ts`) and the upload runs it once every thread
//    has been uploaded.
//
// Nothing here writes the key. Delete this module once no tab can still hold it.

import type { ChatRole } from "../../api/chat";

const SESSION_STORAGE_KEY = "lumogis-chat-threads";
const SESSION_VERSION = 1;

/** A message of the old per-tab store (only the fields the upload needs). */
export interface LegacyThreadMessage {
  /** Client message id (`u_<uuid>` / `a_<uuid>`), mapped to a UUID by `messageIdForServerSync`. */
  id: string;
  role: ChatRole;
  content: string;
  /** `streaming | complete | error | aborted` on assistant messages. */
  status?: string;
}

/** A thread of the old per-tab store (only the fields the upload needs). */
export interface LegacyThread {
  id: string;
  title: string;
  model: string;
  messages: LegacyThreadMessage[];
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return v !== null && typeof v === "object";
}

function toMessage(raw: unknown): LegacyThreadMessage | null {
  if (!isRecord(raw)) return null;
  const { id, role, content, status } = raw;
  if (typeof id !== "string" || typeof content !== "string") return null;
  if (role !== "user" && role !== "assistant" && role !== "system") return null;
  return { id, role, content, ...(typeof status === "string" ? { status } : {}) };
}

function toThread(raw: unknown): LegacyThread | null {
  if (!isRecord(raw)) return null;
  const { id, title, model, messages } = raw;
  if (typeof id !== "string" || !Array.isArray(messages)) return null;
  return {
    id,
    title: typeof title === "string" ? title : "New chat",
    model: typeof model === "string" ? model : "",
    messages: messages.map(toMessage).filter((m): m is LegacyThreadMessage => m !== null),
  };
}

/**
 * The threads an older build of this page stored in this tab, or `null` when
 * there is no readable v1 payload (nothing to upload; a payload in another
 * shape is left alone and sign-out removes it).
 */
export function readLegacyThreads(storage: Pick<Storage, "getItem"> | null = readableSessionStorage()): LegacyThread[] | null {
  if (storage === null) return null;
  let raw: string | null;
  try {
    raw = storage.getItem(SESSION_STORAGE_KEY);
  } catch {
    return null;
  }
  if (raw === null) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!isRecord(parsed) || parsed.v !== SESSION_VERSION) return null;
    const state = parsed.state;
    if (!isRecord(state) || !Array.isArray(state.threads)) return null;
    return state.threads.map(toThread).filter((t): t is LegacyThread => t !== null);
  } catch {
    return null;
  }
}

/**
 * Remove the persisted thread mirror (LUM-886). Returns `true` on success or when
 * there is no storage to clear, `false` when the removal threw.
 */
export function clearPersistedThreads(storage: Storage | null = readableSessionStorage()): boolean {
  try {
    storage?.removeItem(SESSION_STORAGE_KEY);
    return true;
  } catch {
    return false;
  }
}

function readableSessionStorage(): Storage | null {
  try {
    return globalThis.sessionStorage;
  } catch {
    /* SSR or sandboxed iframe with storage disabled. */
    return null;
  }
}
