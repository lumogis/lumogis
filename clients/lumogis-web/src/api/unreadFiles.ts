// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Files Lumogis looked at but has no document for.

import type { ApiClient } from "./client";

export type UnreadReason = "too_large" | "no_text" | "blocked" | "unreadable";
export type UnreadArea = "upload" | "library" | "inbox" | "quarantine";

export interface UnreadFile {
  id: number;
  name: string;
  /** Folders inside the area, "" at its top. */
  folder: string;
  area: UnreadArea;
  reason: UnreadReason;
  size_bytes: number | null;
  noted_at: string;
  /** Only the member's own uploads. */
  can_delete: boolean;
}

export interface UnreadFileListResponse {
  files: UnreadFile[];
  has_more: boolean;
}

export function listUnreadFiles(
  client: ApiClient,
  limit: number,
  signal?: AbortSignal,
): Promise<UnreadFileListResponse> {
  return client.getJson<UnreadFileListResponse>(`/api/v1/documents/unread?limit=${limit}`, { signal });
}

export function deleteUnreadFile(client: ApiClient, id: number): Promise<void> {
  return client.delete(`/api/v1/documents/unread/${encodeURIComponent(String(id))}`);
}
