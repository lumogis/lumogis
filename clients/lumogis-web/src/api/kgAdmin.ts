// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-960 — the client for Core's root-mounted knowledge graph admin routes
// (`/kg/*`, `/review-queue*`). Hand-written types, because these routes are not
// in the `/api/v1` OpenAPI snapshot (as with `/settings` and `/sources`). They
// stay until `/dashboard`, the other caller, goes (typed `/api/v1/admin/kg/*`
// routes are a Later item of that work). Any change to those handlers must
// update this file.
import type { ApiClient } from "./client";

export type KgSettingValue = number | string | boolean;

export interface KgSettingRow {
  key: string;
  value: KgSettingValue;
  type: "float" | "int" | "bool" | "str";
  default: KgSettingValue;
  source: "database" | "default";
  /** Server wording; the page never renders it (see kgAdminCopy.ts). */
  description: string;
}

export interface KgJobStatus {
  reconciliation: { last_run: string | null };
  weekly_quality: { last_run: string | null };
  deduplication: {
    last_run: string | null;
    running: boolean;
    last_auto_merged: number | null;
    last_queued_for_review: number | null;
    last_candidate_count: number | null;
    last_failed: boolean;
  };
}

export interface StopPhraseList {
  phrases: string[];
  count: number;
}

interface QueueItemBase {
  item_id: string;
  priority: number;
  /** The owner's id, or "default" for entries from before sign-in was on. */
  user_id: string;
}

export interface QueueCandidate {
  entity_id: string;
  name: string;
  entity_type: string;
  scope?: string;
}

export interface AmbiguousEntityItem extends QueueItemBase {
  item_type: "ambiguous_entity";
  candidate_a: QueueCandidate;
  candidate_b: QueueCandidate;
  reason?: string;
}

export interface ConstraintViolationItem extends QueueItemBase {
  item_type: "constraint_violation";
  violation: { rule_name: string; severity?: string; detail?: string; entity_id?: string };
}

export interface StagedEntityItem extends QueueItemBase {
  item_type: "staged_entity";
  entity: {
    entity_id: string;
    name: string;
    entity_type: string;
    extraction_quality?: number | null;
    mention_count: number;
    scope?: string;
  };
}

export interface OrphanEntityItem extends QueueItemBase {
  item_type: "orphan_entity";
  entity: {
    entity_id: string;
    name: string;
    entity_type: string;
    mention_count?: number;
    created_at?: string | null;
    scope?: string;
  };
}

export type ReviewQueueItem =
  | AmbiguousEntityItem
  | ConstraintViolationItem
  | StagedEntityItem
  | OrphanEntityItem;

export interface ReviewQueueResponse {
  items: ReviewQueueItem[];
  next_cursor: string | null;
}

export type ReviewAction = "merge" | "distinct" | "promote" | "discard" | "suppress" | "dismiss";

export const KG_SETTINGS_QUERY_KEY = ["admin", "kg", "settings"] as const;
export const KG_JOBS_QUERY_KEY = ["admin", "kg", "jobs"] as const;
export const STOP_PHRASES_QUERY_KEY = ["admin", "kg", "stop-phrases"] as const;
export const REVIEW_QUEUE_QUERY_KEY = ["admin", "kg", "review-queue"] as const;

/** Mirrors `_REVIEW_QUEUE_DEFAULT_LIMIT` in orchestrator/routes/admin.py: the route returns at most this many and never pages. */
export const REVIEW_QUEUE_LIMIT = 20;

export async function fetchKgSettings(client: ApiClient, signal?: AbortSignal): Promise<KgSettingRow[]> {
  const body = await client.getJson<{ settings: KgSettingRow[] }>("/kg/settings", { signal });
  return body.settings;
}

export function saveKgSetting(client: ApiClient, key: string, value: string): Promise<unknown> {
  return client.postJson("/kg/settings", { settings: [{ key, value }] });
}

export function resetKgSetting(client: ApiClient, key: string): Promise<unknown> {
  return client.delete("/kg/settings/" + encodeURIComponent(key));
}

export function fetchKgJobStatus(client: ApiClient, signal?: AbortSignal): Promise<KgJobStatus> {
  return client.getJson<KgJobStatus>("/kg/job-status", { signal });
}

export function runWeeklyCheck(client: ApiClient): Promise<unknown> {
  return client.postJson("/kg/trigger-weekly", {});
}

export function fetchStopPhrases(client: ApiClient, signal?: AbortSignal): Promise<StopPhraseList> {
  return client.getJson<StopPhraseList>("/kg/stop-entities", { signal });
}

export function addStopPhrase(client: ApiClient, phrase: string): Promise<unknown> {
  return client.postJson("/kg/stop-entities", { action: "add", phrase });
}

export function removeStopPhrase(client: ApiClient, phrase: string): Promise<unknown> {
  return client.postJson("/kg/stop-entities", { action: "remove", phrase });
}

export function fetchReviewQueue(client: ApiClient, signal?: AbortSignal): Promise<ReviewQueueResponse> {
  return client.getJson<ReviewQueueResponse>("/review-queue?source=all", { signal });
}

/** No `user_id`: for an admin the server finds the item's owner itself and ignores the field. */
export function decideReviewItem(
  client: ApiClient,
  item_type: ReviewQueueItem["item_type"],
  item_id: string,
  action: ReviewAction,
): Promise<unknown> {
  return client.postJson("/review-queue/decide", { item_type, item_id, action });
}
