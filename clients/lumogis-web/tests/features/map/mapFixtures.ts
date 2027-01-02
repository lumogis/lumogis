// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Small invented maps for the map's tests.

import type { KnowledgeMapResponse, MapItem } from "../../../src/api/knowledgeMap";
import { buildModel, type MapModel } from "../../../src/features/map/mapModel";

export interface FixtureEntry {
  id: string;
  name?: string;
  kind?: "person" | "org" | "project" | "concept" | "other";
  aliases?: string[];
  x?: number;
  y?: number;
}

/** Items are given as lists of entry ids, newest first. */
export function answer(entries: Array<string | FixtureEntry>, items: string[][]): KnowledgeMapResponse {
  const list = entries.map((e) => (typeof e === "string" ? { id: e } : e));
  const position = new Map(list.map((e, i) => [e.id, i]));
  const mapped: MapItem[] = items.map((ids, i) => ({
    kind: (["document", "chat", "note"] as const)[i % 3]!,
    ref_id: `r${i}`,
    title: `Title ${i}`,
    read_at: new Date(Date.UTC(2026, 11, 20) - i * 86_400_000).toISOString(),
    entries: ids.map((id) => position.get(id)!).sort((a, b) => a - b),
  }));
  return {
    entries: list.map((e) => ({
      id: e.id,
      name: e.name ?? e.id,
      kind: e.kind ?? "person",
      aliases: e.aliases ?? [],
      x: e.x ?? null,
      y: e.y ?? null,
    })),
    items: mapped,
    entries_total: list.length,
    items_total: mapped.length,
  };
}

export const model = (entries: Array<string | FixtureEntry>, items: string[][]): MapModel => buildModel(answer(entries, items));
