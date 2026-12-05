// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "Chats are saved" note (LUM-1047): shown on the chat screen until the first message is
// sent on this device, then never again (the same sentence stays in the chat page's (i)).
// A per-device display choice in the `thinkingShown.ts` shape, not member data, so it has no
// `clientStateBoundary` entry. Blocked storage reads as "not seen", so the note then shows
// every time (acceptable).

const STORAGE_KEY = "lumogis-chat-saved-note-seen";

export function getChatSavedNoteSeen(): boolean {
  try {
    if (typeof localStorage === "undefined") return false;
    return localStorage.getItem(STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

export function markChatSavedNoteSeen(): void {
  try {
    if (typeof localStorage !== "undefined") localStorage.setItem(STORAGE_KEY, "1");
  } catch {
    /* storage blocked: the note shows again next time */
  }
}
