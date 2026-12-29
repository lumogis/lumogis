// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The map's data, indexed: which items mention which entry, who appears with whom, the way
// between two entries, search, what is chosen (from the address) and what that lights up.
// Pure: no DOM, no clock. Entries and items are referred to by their position in the
// server's answer (entries: most mentioned first; items: newest first).

import type { KnowledgeMapResponse, MapEntry, MapItem, MapItemKind } from "../../api/knowledgeMap";

export interface MapModel {
  entries: MapEntry[];
  items: MapItem[];
  /** For each entry, the positions of the items that mention it, newest first. */
  itemsOfEntry: number[][];
  entryById: Map<string, number>;
  itemByKey: Map<string, number>;
  entriesTotal: number;
  itemsTotal: number;
}

export interface SharedCounts {
  document: number;
  chat: number;
  note: number;
}

export interface Companion {
  entry: number;
  shared: SharedCounts;
  total: number;
  /** When Lumogis read the latest shared item. */
  lastReadAt: string;
  /** The shared items, newest first. */
  items: number[];
}

export interface RelatedItem {
  item: number;
  /** The entries both items mention. */
  both: number[];
}

export interface Hop {
  from: number;
  to: number;
  /** The items that mention both, newest first. */
  items: number[];
}

export interface SearchHit {
  type: "entry" | "item";
  index: number;
}

/** What is chosen, as the address has it. */
export type MapChoice =
  | { type: "none" }
  | { type: "entry"; id: string }
  | { type: "item"; key: string }
  | { type: "way"; from: string; to: string };

export interface MapLine {
  from: { entry: number } | { item: number };
  to: { entry: number } | { item: number };
  width: number;
  /** A link between two items, not between two entries. */
  dashed: boolean;
}

export interface Highlight {
  entries: Set<number>;
  items: Set<number>;
  /** Items drawn larger, with their titles written at any zoom. */
  titled: Set<number>;
  lines: MapLine[];
}

export const COMPANIONS_LIT = 12;
export const RELATED_LIT = 12;

export const itemKey = (item: { kind: MapItemKind; ref_id: string }): string => `${item.kind}:${item.ref_id}`;

export function buildModel(response: KnowledgeMapResponse): MapModel {
  const itemsOfEntry: number[][] = response.entries.map(() => []);
  response.items.forEach((item, i) => item.entries.forEach((e) => itemsOfEntry[e]?.push(i)));
  return {
    entries: response.entries,
    items: response.items,
    itemsOfEntry,
    entryById: new Map(response.entries.map((e, i) => [e.id, i])),
    itemByKey: new Map(response.items.map((item, i) => [itemKey(item), i])),
    entriesTotal: response.entries_total,
    itemsTotal: response.items_total,
  };
}

/** The items each other entry shares with this one, newest first. */
function sharedItems(model: MapModel, entry: number): Map<number, number[]> {
  const shared = new Map<number, number[]>();
  for (const i of model.itemsOfEntry[entry] ?? []) {
    for (const other of model.items[i]!.entries) {
      if (other === entry) continue;
      const list = shared.get(other);
      if (list) list.push(i);
      else shared.set(other, [i]);
    }
  }
  return shared;
}

/** Who appears with an entry: most shared items first, then the latest, then by name. */
export function companions(model: MapModel, entry: number): Companion[] {
  const out: Companion[] = [...sharedItems(model, entry)].map(([other, items]) => {
    const shared: SharedCounts = { document: 0, chat: 0, note: 0 };
    for (const i of items) shared[model.items[i]!.kind] += 1;
    return { entry: other, shared, total: items.length, lastReadAt: model.items[items[0]!]!.read_at, items };
  });
  return out.sort(
    (a, b) =>
      b.total - a.total ||
      Date.parse(b.lastReadAt) - Date.parse(a.lastReadAt) ||
      model.entries[a.entry]!.name.localeCompare(model.entries[b.entry]!.name),
  );
}

/** Items that mention some of the same entries; company that is rarely mentioned counts more. */
export function relatedItems(model: MapModel, item: number): RelatedItem[] {
  const near = new Map<number, { weight: number; both: number[] }>();
  for (const entry of model.items[item]?.entries ?? []) {
    const own = model.itemsOfEntry[entry]!;
    const weight = 1 / Math.log(3 + own.length);
    for (const other of own) {
      if (other === item) continue;
      const found = near.get(other);
      if (found) {
        found.weight += weight;
        found.both.push(entry);
      } else near.set(other, { weight, both: [entry] });
    }
  }
  return [...near]
    .sort((a, b) => b[1].weight - a[1].weight || a[0] - b[0])
    .map(([other, { both }]) => ({ item: other, both }));
}

/** A small binary heap of [cost, entry], cheapest first. */
class CheapestFirst {
  private heap: Array<[number, number]> = [];

  get size(): number {
    return this.heap.length;
  }

  push(cost: number, entry: number): void {
    const h = this.heap;
    let i = h.length;
    h.push([cost, entry]);
    while (i > 0) {
      const parent = (i - 1) >> 1;
      if (h[parent]![0] <= cost) break;
      h[i] = h[parent]!;
      h[parent] = [cost, entry];
      i = parent;
    }
  }

  pop(): [number, number] {
    const h = this.heap;
    const top = h[0]!;
    const last = h.pop()!;
    if (h.length === 0) return top;
    let i = 0;
    for (;;) {
      let child = i * 2 + 1;
      if (child >= h.length) break;
      if (child + 1 < h.length && h[child + 1]![0] < h[child]![0]) child += 1;
      if (h[child]![0] >= last[0]) break;
      h[i] = h[child]!;
      i = child;
    }
    h[i] = last;
    return top;
  }
}

/**
 * The cheapest way from one entry to another, each step through items that mention both.
 * A step through much shared material is cheap; one onto an entry that is everywhere is
 * dear, so the way avoids it. Empty when both are the same entry, null when there is none.
 */
export function findWay(model: MapModel, from: number, to: number): Hop[] | null {
  if (from === to) return [];
  const best = new Map<number, { cost: number; previous: number; items: number[] }>([
    [from, { cost: 0, previous: from, items: [] }],
  ]);
  const done = new Set<number>();
  const open = new CheapestFirst();
  open.push(0, from);
  while (open.size > 0) {
    const [cost, entry] = open.pop();
    if (done.has(entry)) continue;
    if (entry === to) break;
    done.add(entry);
    for (const [other, items] of sharedItems(model, entry)) {
      const next = cost + 1 + 2 / items.length + Math.log(1 + model.itemsOfEntry[other]!.length) / 5;
      const known = best.get(other);
      if (!done.has(other) && (!known || next < known.cost)) {
        best.set(other, { cost: next, previous: entry, items });
        open.push(next, other);
      }
    }
  }
  if (!best.has(to)) return null;
  const hops: Hop[] = [];
  for (let entry = to; entry !== from; ) {
    const step = best.get(entry)!;
    hops.unshift({ from: step.previous, to: entry, items: step.items });
    entry = step.previous;
  }
  return hops;
}

/** Entries by name or other name, then items by title. */
export function searchMap(model: MapModel, text: string, limit = 12): SearchHit[] {
  const wanted = text.trim().toLocaleLowerCase();
  if (!wanted) return [];
  const has = (s: string): boolean => s.toLocaleLowerCase().includes(wanted);
  const hits: SearchHit[] = [];
  model.entries.forEach((e, index) => {
    if (hits.length < limit && (has(e.name) || (e.aliases ?? []).some(has))) hits.push({ type: "entry", index });
  });
  for (let index = 0; index < model.items.length && hits.length < limit; index++) {
    if (has(model.items[index]!.title)) hits.push({ type: "item", index });
  }
  return hits;
}

export function choiceFromParams(params: URLSearchParams): MapChoice {
  const entry = params.get("entry");
  const to = params.get("to");
  const item = params.get("item");
  if (entry && to) return { type: "way", from: entry, to };
  if (entry) return { type: "entry", id: entry };
  if (item) return { type: "item", key: item };
  return { type: "none" };
}

export function paramsForChoice(choice: MapChoice): Record<string, string> {
  if (choice.type === "entry") return { entry: choice.id };
  if (choice.type === "item") return { item: choice.key };
  if (choice.type === "way") return { entry: choice.from, to: choice.to };
  return {};
}

/** What a choice lights up on the map; null lights everything (nothing is chosen). */
export function highlightFor(model: MapModel, choice: MapChoice): Highlight | null {
  if (choice.type === "entry") {
    const entry = model.entryById.get(choice.id);
    if (entry === undefined) return null;
    const near = companions(model, entry).slice(0, COMPANIONS_LIT);
    return {
      entries: new Set([entry, ...near.map((c) => c.entry)]),
      items: new Set(model.itemsOfEntry[entry]),
      titled: new Set(),
      lines: near.map((c) => ({
        from: { entry },
        to: { entry: c.entry },
        width: Math.min(7, 1.2 + Math.sqrt(c.total) * 0.7),
        dashed: false,
      })),
    };
  }
  if (choice.type === "item") {
    const item = model.itemByKey.get(choice.key);
    if (item === undefined) return null;
    const related = relatedItems(model, item).slice(0, RELATED_LIT);
    const items = new Set([item, ...related.map((r) => r.item)]);
    const on = model.items[item]!.entries;
    return {
      entries: new Set(on),
      items,
      titled: items,
      lines: [
        ...on.map((entry): MapLine => ({ from: { item }, to: { entry }, width: 2.5, dashed: false })),
        ...related.map((r): MapLine => ({ from: { item }, to: { item: r.item }, width: 1.5, dashed: true })),
      ],
    };
  }
  if (choice.type === "way") {
    const from = model.entryById.get(choice.from);
    const to = model.entryById.get(choice.to);
    if (from === undefined || to === undefined) return null;
    const hops = findWay(model, from, to) ?? [];
    const light: Highlight = { entries: new Set([from, to]), items: new Set(), titled: new Set(), lines: [] };
    for (const hop of hops) {
      const through = hop.items[0]!;
      light.entries.add(hop.from).add(hop.to);
      light.items.add(through);
      light.titled.add(through);
      light.lines.push(
        { from: { entry: hop.from }, to: { item: through }, width: 2.5, dashed: false },
        { from: { item: through }, to: { entry: hop.to }, width: 2.5, dashed: false },
      );
    }
    return light;
  }
  return null;
}

/** "Anna", "Anna and Jonas", "Anna, Jonas and 3 more". */
export function someNames(names: string[], most = 3): string {
  const shown = names.length > most ? [...names.slice(0, most - 1), `${names.length - most + 1} more`] : names;
  return shown.length < 2 ? shown.join("") : `${shown.slice(0, -1).join(", ")} and ${shown[shown.length - 1]}`;
}

/** What the address points at that the map does not have, or null. */
export function missingFrom(model: MapModel, choice: MapChoice): MapChoice | null {
  if (choice.type === "entry") return model.entryById.has(choice.id) ? null : choice;
  if (choice.type === "item") return model.itemByKey.has(choice.key) ? null : choice;
  if (choice.type !== "way") return null;
  const id = [choice.from, choice.to].find((end) => !model.entryById.has(end));
  return id === undefined ? null : { type: "entry", id };
}

export const missingText = (missing: MapChoice): string =>
  missing.type === "item" ? "That item is not on the map." : "That entry is not on the map.";
