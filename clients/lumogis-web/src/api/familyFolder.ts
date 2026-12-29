// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The family folder (LUM-893): which library folder the household shares. Admin only.

import type { ApiClient } from "./client";

export type FamilyFolderMode = "undecided" | "family" | "private";

export type FamilyFolderState =
  | "undecided"
  | "owner_missing"
  | "folder_missing"
  | "only_me_missing"
  | "removals_held"
  | "folder_empty"
  | "scanning"
  | "off"
  | "ok";

export interface OnlyMeFolder {
  /** Relative to the family folder, or a full path when it lies outside it. */
  path: string;
  mine: boolean;
  owner_label: string | null;
  owner_exists: boolean;
  /** False when the folder was renamed, moved or deleted. */
  exists: boolean;
  /** There is a folder of this name, but not the one that was marked. */
  replaced: boolean;
}

export interface FamilyFolderSettings {
  mode: FamilyFolderMode;
  choice_pending: boolean;
  path: string | null;
  owner: { user_id: string; label: string | null; exists: boolean } | null;
  only_me: OnlyMeFolder[];
  /** Library folders an admin can pick. */
  candidates: string[];
  status: {
    watching: "event" | "poll" | "off";
    state: FamilyFolderState;
    last_checked_at: string | null;
    held_removals: number;
    documents: number;
    shared_documents: number;
  };
}

export interface FamilyFolderUpdate {
  mode: "family" | "private";
  /** Left out: the stored folder is kept. */
  path?: string;
  /** Your complete list of "only me" folders. Left out: your list is kept. */
  only_me?: string[];
  drop_orphaned?: boolean;
  accept_replaced?: boolean;
}

export interface PreviewSubfolder {
  name: string;
  files: number;
}

export interface FamilyFolderPreview {
  path: string;
  files: number;
  becomes_visible: number;
  duplicates: number;
  subfolders: PreviewSubfolder[];
  truncated: boolean;
}

const URL = "/api/v1/admin/family-folder";

export const FAMILY_FOLDER_QUERY_KEY = ["admin", "family-folder"] as const;
export const FAMILY_FOLDER_PREVIEW_KEY = ["admin", "family-folder-preview"] as const;

export function fetchFamilyFolder(client: ApiClient): Promise<FamilyFolderSettings> {
  return client.getJson<FamilyFolderSettings>(URL);
}

export function saveFamilyFolder(
  client: ApiClient,
  body: FamilyFolderUpdate,
): Promise<FamilyFolderSettings> {
  return client.putJson<FamilyFolderUpdate, FamilyFolderSettings>(URL, body);
}

export function previewFamilyFolder(
  client: ApiClient,
  path: string,
  signal?: AbortSignal,
): Promise<FamilyFolderPreview> {
  return client.getJson<FamilyFolderPreview>(`${URL}/preview?${new URLSearchParams({ path })}`, {
    signal,
  });
}

/** Compare the folders now. `confirmRemovals` also removes documents whose files are gone. */
export async function checkFamilyFolder(
  client: ApiClient,
  { confirmRemovals }: { confirmRemovals: boolean },
): Promise<void> {
  await client.postJson<{ confirm_removals: boolean }, unknown>("/ingest", {
    confirm_removals: confirmRemovals,
  });
}
