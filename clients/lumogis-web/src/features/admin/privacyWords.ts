// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

/** The policy in words a household member reads (never the raw `local_only` / `allow_cloud`). */
export function privacyWords(policy: string): string {
  return policy === "allow_cloud" ? "Online AI allowed" : "Local AI only";
}

/** What an online model receives when one is allowed (LUM-1017 added the files and photos). */
export const ONLINE_MODEL_RECEIVES =
  "An online model receives your question, the chat so far, and files and photos attached in a chat, including earlier ones in that chat.";
