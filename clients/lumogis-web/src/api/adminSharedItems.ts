// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Admin household-sharing governance (LUM-584):
//   GET    /api/v1/admin/shared-items                          — list household shares
//   DELETE /api/v1/admin/shared-items/{resource_type}/{resource_id} — retract a member's share
//   POST   /api/v1/admin/shared-items/{resource_type}/{resource_id}/transfer — give a deleted member's item to another
//
// Admin-only (server-gated by require_admin). `resource_id` is the source
// publish pk (`published_from`) surfaced by the list endpoint — no publish
// response exposes it, so the list is how the admin UI obtains the id.

import type { ApiClient } from "./client";

export type AdminShareResourceType =
  | "notes"
  | "audio_memos"
  | "sessions"
  | "files"
  | "entities"
  | "signals"
  | "projects";

export interface AdminSharedItem {
  resource_type: AdminShareResourceType;
  resource_id: string;
  source_owner_id: string | null;
  label: string | null;
  /** The member who shared it was deleted: there is no private original (LUM-188). */
  owner_deleted?: boolean;
  /** The item can be given to another member. */
  can_transfer?: boolean;
}

export interface AdminSharedItemsResponse {
  items: AdminSharedItem[];
}

export interface AdminUnshareResult {
  resource_type: string;
  resource_id: string;
  source_owner_id: string | null;
  unshared: boolean;
}

export function fetchAdminSharedItems(client: ApiClient): Promise<AdminSharedItemsResponse> {
  return client.getJson<AdminSharedItemsResponse>("/api/v1/admin/shared-items");
}

export function adminUnshare(
  client: ApiClient,
  resourceType: AdminShareResourceType | string,
  resourceId: string,
): Promise<AdminUnshareResult> {
  return client.delete<AdminUnshareResult>(
    `/api/v1/admin/shared-items/${resourceType}/${encodeURIComponent(resourceId)}`,
  );
}

export function transferKeptItem(
  client: ApiClient,
  item: AdminSharedItem,
  newOwnerId: string,
): Promise<unknown> {
  return client.postJson<{ user_id: string }, unknown>(
    `/api/v1/admin/shared-items/${item.resource_type}/${encodeURIComponent(item.resource_id)}/transfer`,
    { user_id: newOwnerId },
  );
}
