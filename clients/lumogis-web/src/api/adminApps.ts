// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// `GET /api/v1/admin/apps` (LUM-1061): every optional part of Lumogis and its
// status. Counts only, never who.

import type { ApiClient } from "./client";

export const APP_PART_IDS = [
  "email",
  "feeds",
  "paperless",
  "knowledge_graph",
  "voice",
  "web_search",
  "home_assistant",
  "text_cleaner",
] as const;
export type AppPartId = (typeof APP_PART_IDS)[number];
export type AppPartStatus = "on" | "set_up" | "not_set_up" | "not_installed" | "changing" | "needs_attention";

export interface AdminAppPart {
  id: AppPartId;
  status: AppPartStatus;
  /** Email, feeds and Paperless only. */
  members_set_up?: number | null;
}

export interface AdminAppsResponse {
  parts: AdminAppPart[];
}

export const ADMIN_APPS_QUERY_KEY = ["admin", "apps"] as const;

export function fetchAdminApps(client: ApiClient): Promise<AdminAppsResponse> {
  return client.getJson<AdminAppsResponse>("/api/v1/admin/apps");
}
