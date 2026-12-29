// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Shared lists (LUM-1198): the household's Home Assistant to-do lists. Wire types are pinned
// against `orchestrator/models/lists.py` and `routes/api_v1/lists.py`.

import type { ApiClient } from "./client";

export interface ListItem {
  /** Home Assistant's id; an item without one cannot be ticked. */
  uid: string | null;
  text: string;
  done: boolean;
}

export interface HouseList {
  id: string;
  name: string;
  can_add: boolean;
  can_tick: boolean;
  /** False when Home Assistant refused this list's items. */
  readable: boolean;
  items: ListItem[];
  /** How many items are left out of `items`. */
  more: number;
}

const base = "/api/v1/lists";
const items = (id: string) => `${base}/${encodeURIComponent(id)}/items`;

export async function getLists(client: ApiClient, signal?: AbortSignal): Promise<HouseList[]> {
  const res = await client.getJson<{ lists: HouseList[] }>(base, { signal });
  return res.lists;
}

export function addListItem(client: ApiClient, id: string, text: string): Promise<{ result: "added" | "already_there" }> {
  return client.postJson(items(id), { text });
}

export function setListItemDone(client: ApiClient, id: string, uid: string, done: boolean): Promise<{ result: "ok" }> {
  return client.patchJson(items(id), { uid, done });
}
