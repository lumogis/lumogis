// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "What went online" (LUM-1038): the caller's week and, for an admin, the household's counts.
// Mirrors `OnlineActivityResponse` / `HouseholdOnlineActivityResponse` in
// orchestrator/models/api_v1.py. The household shape holds online counts only.

import type { ApiClient } from "./client";

export interface OnlineModelCount {
  /** Model id as Core recorded it; "" when the row had none. */
  model: string;
  questions: number;
}

export interface OnlineKindCount {
  kind: string;
  questions: number;
}

export interface OnlineChat {
  conversation_id: string;
  title: string;
  answers: number;
  models: string[];
  last_at: string;
  kept_local_sent: boolean;
}

export interface OnlineBackgroundTask {
  task: "signal_enrichment" | "relation_extraction";
  model: string;
}

export type TimezoneSource = "saved" | "browser" | "server" | "utc";

export interface OnlineActivityResponse {
  week: number;
  week_start: string;
  week_end: string;
  timezone: string;
  timezone_source: TimezoneSource;
  online_questions: number;
  /** Part of `online_questions`: sent with names and numbers hidden. An older Core omits it. */
  cleaned_questions?: number;
  local_questions: number;
  by_model: OnlineModelCount[];
  kinds: OnlineKindCount[];
  chats: OnlineChat[];
  more_chats: number;
  other_online: number;
  recorded_since: string | null;
  lookup_models: string[];
  connected_app_last_used_at: string | null;
  background_online: OnlineBackgroundTask[];
  checks_failed: Array<"lookups" | "connected_apps" | "background">;
}

export interface HouseholdOnlineMember {
  user_id: string;
  label: string | null;
  online_questions: number;
  /** Part of `online_questions`. An older Core omits it. */
  cleaned_questions?: number;
}

export interface HouseholdOnlineActivityResponse {
  week: number;
  week_start: string;
  week_end: string;
  timezone: string;
  timezone_source: TimezoneSource;
  members: HouseholdOnlineMember[];
  by_model: OnlineModelCount[];
}

/** The browser's IANA zone, or undefined when it cannot say. */
export function browserTimeZone(): string | undefined {
  try {
    const name = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return name ? name : undefined;
  } catch {
    return undefined;
  }
}

function query(week: number, tz: string | undefined): string {
  const p = new URLSearchParams({ week: String(week) });
  const zone = tz ?? browserTimeZone();
  if (zone) p.set("tz", zone);
  return p.toString();
}

/** `tz` overrides the browser zone (the Monday push links to the weeks it counted). */
export function getMyOnlineActivity(client: ApiClient, week: number, tz?: string): Promise<OnlineActivityResponse> {
  return client.getJson<OnlineActivityResponse>(`/api/v1/me/online-activity?${query(week, tz)}`);
}

export function getHouseholdOnlineActivity(
  client: ApiClient,
  week: number,
  tz?: string,
): Promise<HouseholdOnlineActivityResponse> {
  return client.getJson<HouseholdOnlineActivityResponse>(`/api/v1/admin/online-activity?${query(week, tz)}`);
}
