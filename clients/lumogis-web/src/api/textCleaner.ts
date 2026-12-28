// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Client for the admin text cleaner endpoints (LUM-1124): status, Turn on and Turn off. Same
// shape as `webSearch.ts`: the server computes the state and which buttons are available.

import type { ApiClient } from "./client";
import type { InstallKind } from "./knowledgeGraph";
import type { WebSearchBlock, WebSearchFailedCode, WebSearchState } from "./webSearch";

export type TextCleanerState = WebSearchState;
export type TextCleanerFailedCode = WebSearchFailedCode;
export type TextCleanerBlock = WebSearchBlock | "low_memory" | "memory_unknown";

export interface AdminTextCleanerStatus {
  state: TextCleanerState;
  install_kind: InstallKind;
  turn_on: { available: boolean; block: TextCleanerBlock | null };
  turn_off: { available: boolean; block: TextCleanerBlock | null };
  failed_code: TextCleanerFailedCode | null;
  needs_memory_gb: number;
  /** null when Lumogis can't read how much memory the computer has. */
  has_memory_gb: number | null;
}

/** Core restarts and the service loads its models, so the page polls until it settles. */
export const TEXT_CLEANER_POLL_MS = 5000;

export const TEXT_CLEANER_QUERY_KEY = ["admin", "text-cleaner"] as const;

export interface TextCleanerToggleResponse {
  state: "starting" | "stopping";
}

export function fetchTextCleanerStatus(client: ApiClient): Promise<AdminTextCleanerStatus> {
  return client.getJson<AdminTextCleanerStatus>("/api/v1/admin/text-cleaner");
}

/** Rejects with an `ApiError` whose `detail` is `blocked` or `busy` on a 409. */
export function setTextCleaner(client: ApiClient, on: boolean): Promise<TextCleanerToggleResponse> {
  return client.postJson<Record<string, never>, TextCleanerToggleResponse>(
    `/api/v1/admin/text-cleaner/${on ? "enable" : "disable"}`,
    {},
  );
}
