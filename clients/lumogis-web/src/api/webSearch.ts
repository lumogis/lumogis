// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Client for the admin web search endpoints (LUM-56): status, Turn on and Turn off. Same shape
// as `knowledgeGraph.ts`. The server computes the state and which buttons are available
// (`turn_on`, `turn_off`); the Web never derives either.

import type { ApiClient } from "./client";
import type { InstallKind } from "./knowledgeGraph";

export const WEB_SEARCH_STATES = [
  "on",
  "off",
  "starting",
  "stopping",
  "start_failed",
  "stop_failed",
  "unreachable",
] as const;
export type WebSearchState = (typeof WEB_SEARCH_STATES)[number];

export const WEB_SEARCH_FAILED_CODES = ["compose_failed", "timeout", "unreachable", "busy"] as const;
export type WebSearchFailedCode = (typeof WEB_SEARCH_FAILED_CODES)[number];

export type WebSearchBlock =
  | "checkout"
  | "compose_too_old"
  | "stack_control_unreachable"
  | "env_unwritable"
  | "already_on"
  | "already_off"
  | "busy";

export interface AdminWebSearchStatus {
  state: WebSearchState;
  install_kind: InstallKind;
  turn_on: { available: boolean; block: WebSearchBlock | null };
  turn_off: { available: boolean; block: WebSearchBlock | null };
  failed_code: WebSearchFailedCode | null;
  /** The search service's settings file was written; false means Core could not write it. */
  config_written: boolean;
  /** The household privacy level allows online lookups (members can search). */
  household_level_allows: boolean;
}

/** Core restarts while web search changes, so the page polls until it settles. */
export const WEB_SEARCH_POLL_MS = 5000;

export const WEB_SEARCH_QUERY_KEY = ["admin", "web-search"] as const;

/** The states during which the page polls: Core restarts while it changes. */
export function isWebSearchTransient(state: WebSearchState): boolean {
  return state === "starting" || state === "stopping";
}

export function fetchWebSearchStatus(client: ApiClient): Promise<AdminWebSearchStatus> {
  return client.getJson<AdminWebSearchStatus>("/api/v1/admin/web-search");
}

export interface WebSearchToggleResponse {
  state: "starting" | "stopping";
}

/**
 * Turn web search on. The admin has read what leaves the house, so the body says `confirm: true`.
 * Rejects with an `ApiError` whose `detail` is `needs_confirmation`, `blocked` or `busy` on a 409.
 */
export function enableWebSearch(client: ApiClient): Promise<WebSearchToggleResponse> {
  return client.postJson<{ confirm: true }, WebSearchToggleResponse>("/api/v1/admin/web-search/enable", {
    confirm: true,
  });
}

export function disableWebSearch(client: ApiClient): Promise<WebSearchToggleResponse> {
  return client.postJson<Record<string, never>, WebSearchToggleResponse>("/api/v1/admin/web-search/disable", {});
}
