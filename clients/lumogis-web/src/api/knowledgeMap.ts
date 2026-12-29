// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The map of memories (GET /api/v1/kg/map, PUT /api/v1/kg/map/places). The server answers
// with everything the member may see; the arrangement is worked out in the browser and the
// server only remembers where each entry stands.

import { apiErrorFrom, type ApiClient } from "./client";
import type { components } from "./generated/openapi";

export type KnowledgeMapResponse = components["schemas"]["KnowledgeMapResponse"];
export type MapEntry = components["schemas"]["MapEntry"];
export type MapItem = components["schemas"]["MapItem"];
export type MapPlace = components["schemas"]["MapPlace"];
export type MapItemKind = MapItem["kind"];

// Under "entities", so that what renames, merges or deletes an entry marks the map stale too.
export const MAP_QUERY_KEY = ["kg", "entities", "map"] as const;

export function getKnowledgeMap(client: ApiClient, signal?: AbortSignal): Promise<KnowledgeMapResponse> {
  return client.getJson<KnowledgeMapResponse>("/api/v1/kg/map", signal ? { signal } : undefined);
}

/** `replace` forgets the caller's earlier places first ("Arrange again"). */
export async function saveMapPlaces(client: ApiClient, places: MapPlace[], replace: boolean): Promise<void> {
  const res = await client.fetch("/api/v1/kg/map/places", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ places, replace }),
  });
  if (!res.ok) throw await apiErrorFrom(res);
}
