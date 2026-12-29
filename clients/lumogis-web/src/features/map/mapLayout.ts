// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Where everything stands on the map. Pure: no DOM, no randomness, no clock, so the same
// data always gives the same picture. Entries that appear together pull on each other and
// form groups (Louvain); each group is settled on its own, and the groups are set down with
// sea between them. Once an entry has a place it keeps it: new entries are fitted in around
// the old ones (`placeNew`).

import type { MapModel } from "./mapModel";

export interface Point {
  x: number;
  y: number;
}

/**
 * Called between pieces of a long arrangement. It may wait (to let the browser draw);
 * answering false stops the work.
 */
export type Pause = () => boolean | Promise<boolean>;

export interface Island {
  entries: number[];
  name: string;
  /** The first of its names alone, for where the whole name has no room. */
  first: string;
  /** Middle of the island and its northern shore, for the name. */
  x: number;
  top: number;
}

export const ON_THEIR_OWN = "On their own";

/** Items with more entries than this would tie everything together, so they do not pull. */
const MAX_PULLING_ENTRIES = 60;
/** Space between two clouds of one group, and between two groups. */
const CLOUD_GAP = 18;
const SEA_GAP = 70;
const GRID_CELL = 80;
const GOLDEN_ANGLE = 2.39996;

/** How strongly each pair of entries belongs together. */
export function linkWeights(model: MapModel): Array<Map<number, number>> {
  return drain(linkWeightsSteps(model));
}

function* linkWeightsSteps(model: MapModel): Generator<void, Array<Map<number, number>>> {
  const count = model.entries.length;
  const shared = Array.from({ length: count }, () => new Map<number, number>());
  const size = new Float64Array(count);
  for (let i = 0; i < model.items.length; i++) {
    const on = model.items[i]!.entries;
    if (on.length >= 2 && on.length <= MAX_PULLING_ENTRIES) {
      const weight = 1 / (on.length - 1);
      for (const a of on) {
        size[a]! += 1;
        for (const b of on) if (a !== b) shared[a]!.set(b, (shared[a]!.get(b) ?? 0) + weight);
      }
    }
    if (i % 250 === 249) yield;
  }
  shared.forEach((links, a) => {
    for (const [b, weight] of links) links.set(b, weight / Math.sqrt(size[a]! * size[b]!));
  });
  return shared;
}

/** Louvain grouping in a fixed order: for each entry, the number of its group. */
export function groupEntries(weights: Array<Map<number, number>>): number[] {
  return drain(groupEntriesSteps(weights));
}

function* groupEntriesSteps(weights: Array<Map<number, number>>): Generator<void, number[]> {
  let graph = weights;
  let groupOf = weights.map((_, i) => i);
  for (let level = 0; level < 8; level++) {
    const degree = graph.map((links) => [...links.values()].reduce((a, b) => a + b, 0));
    const total = degree.reduce((a, b) => a + b, 0) || 1;
    const community = degree.map((_, i) => i);
    const communityDegree = [...degree];
    let movedAny = false;
    for (let pass = 0; pass < 20; pass++) {
      let moved = 0;
      for (let i = 0; i < graph.length; i++) {
        const near = new Map<number, number>();
        for (const [j, weight] of graph[i]!) {
          if (j !== i) near.set(community[j]!, (near.get(community[j]!) ?? 0) + weight);
        }
        const old = community[i]!;
        communityDegree[old]! -= degree[i]!;
        const gainOf = (c: number, inside: number): number => inside - (degree[i]! * communityDegree[c]!) / total;
        let best = old;
        let bestGain = gainOf(old, near.get(old) ?? 0);
        for (const [c, inside] of near) {
          const gain = gainOf(c, inside);
          if (gain > bestGain + 1e-9) {
            bestGain = gain;
            best = c;
          }
        }
        communityDegree[best]! += degree[i]!;
        if (best !== old) {
          community[i] = best;
          moved += 1;
          movedAny = true;
        }
        if (i % 250 === 249) yield;
      }
      yield;
      if (moved === 0) break;
    }
    if (!movedAny) break;

    // Each community becomes one point of the next, smaller graph.
    const renumbered = new Map<number, number>();
    for (const c of community) if (!renumbered.has(c)) renumbered.set(c, renumbered.size);
    const next = Array.from({ length: renumbered.size }, () => new Map<number, number>());
    for (let i = 0; i < graph.length; i++) {
      for (const [j, weight] of graph[i]!) {
        const a = renumbered.get(community[i]!)!;
        const b = renumbered.get(community[j]!)!;
        next[a]!.set(b, (next[a]!.get(b) ?? 0) + weight);
      }
      if (i % 250 === 249) yield;
    }
    groupOf = groupOf.map((c) => renumbered.get(community[c]!)!);
    const smaller = renumbered.size < graph.length;
    graph = next;
    if (!smaller) break;
    yield;
  }
  return groupOf;
}

/** For each item, the entry whose cloud holds its dot: the one with the fewest items. */
export function itemHomes(model: MapModel): number[] {
  const count = (e: number): number => model.itemsOfEntry[e]!.length;
  return model.items.map((item) =>
    item.entries.reduce((home, e) => {
      if (count(e) !== count(home)) return count(e) < count(home) ? e : home;
      return model.entries[e]!.id < model.entries[home]!.id ? e : home;
    }),
  );
}

/** How much room each entry's cloud of dots takes; it grows with its items. */
export function cloudRadii(model: MapModel): number[] {
  const own = new Array<number>(model.entries.length).fill(0);
  for (const home of itemHomes(model)) own[home]! += 1;
  return model.itemsOfEntry.map((items, e) => {
    const byOwn = 24 + 6.2 * Math.sqrt(own[e]!);
    const byAll = (items.length < 2 ? 20 : 34) + 1.5 * Math.sqrt(items.length);
    return Math.min(170, Math.max(byOwn, byAll));
  });
}

/** Points in cells, so that neighbours are found without comparing everything with everything. */
class Grid {
  private cells = new Map<number, number[]>();

  constructor(private readonly cell = GRID_CELL) {}

  private each(x: number, y: number, reach: number, visit: (key: number) => void): void {
    const x1 = Math.floor((x + reach) / this.cell);
    const y1 = Math.floor((y + reach) / this.cell);
    for (let cx = Math.floor((x - reach) / this.cell); cx <= x1; cx++) {
      for (let cy = Math.floor((y - reach) / this.cell); cy <= y1; cy++) {
        visit((cx + 32768) * 65536 + (cy + 32768));
      }
    }
  }

  add(id: number, x: number, y: number, reach: number): void {
    this.each(x, y, reach, (key) => {
      const list = this.cells.get(key);
      if (list) list.push(id);
      else this.cells.set(key, [id]);
    });
  }

  /** Everything added whose reach may overlap this one; an id can come up more than once. */
  near(x: number, y: number, reach: number, visit: (id: number) => void): void {
    this.each(x, y, reach, (key) => this.cells.get(key)?.forEach(visit));
  }
}

/** Push overlapping clouds of one group apart; returns how many overlapped. */
function separate(members: number[], x: Float64Array, y: Float64Array, radius: number[]): number {
  const grid = new Grid();
  for (const n of members) grid.add(n, x[n]!, y[n]!, radius[n]! + CLOUD_GAP / 2);
  const checked = new Int32Array(x.length).fill(-1);
  let overlaps = 0;
  for (const a of members) {
    grid.near(x[a]!, y[a]!, radius[a]! + CLOUD_GAP / 2, (b) => {
      if (b <= a || checked[b] === a) return;
      checked[b] = a;
      let dx = x[b]! - x[a]!;
      let dy = y[b]! - y[a]!;
      const need = radius[a]! + radius[b]! + CLOUD_GAP;
      let distance = Math.sqrt(dx * dx + dy * dy);
      if (distance >= need - 0.5) return;
      overlaps += 1;
      if (distance < 0.01) {
        dx = 1;
        dy = 0.3 * (b % 3);
        distance = 1;
      }
      const push = ((need - distance) / distance) * 0.5;
      x[a]! -= dx * push;
      y[a]! -= dy * push;
      x[b]! += dx * push;
      y[b]! += dy * push;
    });
  }
  return overlaps;
}

interface Group {
  members: number[];
  /** Radius of the whole settled group, and where its middle ends up. */
  radius: number;
  x: number;
  y: number;
}

/** Settle one group around its own middle: a spiral to start, then pull and push. */
function* settleGroup(
  members: number[],
  weights: Array<Map<number, number>>,
  radius: number[],
  x: Float64Array,
  y: Float64Array,
): Generator<void, Group> {
  const biggestFirst = [...members].sort((a, b) => radius[b]! - radius[a]! || a - b);
  biggestFirst.forEach((n, i) => {
    const distance = 30 * Math.sqrt(i);
    x[n] = Math.cos(i * 2.4) * distance * 1.6;
    y[n] = Math.sin(i * 2.4) * distance * 1.6;
  });
  const inside = new Set(members);
  const steps = members.length > 800 ? 160 : 260;
  for (let step = 0; step < steps; step++) {
    const cool = 1 - step / (steps + 40);
    for (const a of members) {
      x[a]! *= 1 - 0.02 * cool;
      y[a]! *= 1 - 0.02 * cool;
      for (const [b, weight] of weights[a]!) {
        if (b <= a || !inside.has(b)) continue;
        const pull = Math.min(0.05, 0.12 * weight) * cool;
        const dx = x[b]! - x[a]!;
        const dy = y[b]! - y[a]!;
        x[a]! += dx * pull;
        y[a]! += dy * pull;
        x[b]! -= dx * pull;
        y[b]! -= dy * pull;
      }
    }
    separate(members, x, y, radius);
    yield;
  }
  for (let step = 0; step < 60 && separate(members, x, y, radius) > 0; step++) yield;

  let cx = 0;
  let cy = 0;
  for (const n of members) {
    cx += x[n]! / members.length;
    cy += y[n]! / members.length;
  }
  let reach = 0;
  for (const n of members) {
    x[n]! -= cx;
    y[n]! -= cy;
    reach = Math.max(reach, Math.hypot(x[n]!, y[n]!) + radius[n]!);
  }
  return { members, radius: reach, x: 0, y: 0 };
}

/**
 * Set the groups down one by one, biggest first: each as near as it can to the groups it has
 * links with and to the middle, with sea all round. `lone` (no links at all) goes below.
 */
function* packGroups(
  groups: Group[],
  lone: Group | null,
  weights: Array<Map<number, number>>,
): Generator<void, void> {
  const placed: Group[] = [];
  const groupOfEntry = new Map<number, Group>();
  const setDown = (group: Group): void => {
    placed.push(group);
    for (const n of group.members) groupOfEntry.set(n, group);
  };
  for (const group of groups) {
    if (placed.length === 0) {
      setDown(group);
      continue;
    }
    let targetX = 0;
    let targetY = 0;
    let pull = 0;
    for (const n of group.members) {
      for (const [b, weight] of weights[n]!) {
        const other = groupOfEntry.get(b);
        if (!other) continue;
        targetX += other.x * weight;
        targetY += other.y * weight;
        pull += weight;
      }
    }
    if (pull > 0) {
      targetX /= pull;
      targetY /= pull;
    }
    if (group === lone) {
      targetX = 0;
      targetY = Math.max(...placed.map((p) => Math.hypot(p.x, p.y)));
    }
    let best: Point | null = null;
    let bestScore = Infinity;
    for (const around of placed) {
      const distance = around.radius + group.radius + SEA_GAP;
      for (let i = 0; i < 48; i++) {
        const angle = (i * Math.PI) / 24;
        const cx = around.x + Math.cos(angle) * distance * 1.15;
        const cy = around.y + Math.sin(angle) * distance;
        const score = Math.hypot((cx - targetX) * 0.8, (cy - targetY) * 1.15) + Math.hypot(cx * 0.75, cy * 1.2) * 0.6;
        const clear = (o: Group): boolean => Math.hypot(o.x - cx, o.y - cy) >= o.radius + group.radius + SEA_GAP - 4;
        if (score < bestScore && placed.every(clear)) {
          bestScore = score;
          best = { x: cx, y: cy };
        }
      }
    }
    // The outermost group always has a free side, so a spot is found; right of everything
    // is the fallback.
    best ??= { x: Math.max(...placed.map((p) => p.x + p.radius)) + group.radius + SEA_GAP, y: 0 };
    group.x = best.x;
    group.y = best.y;
    setDown(group);
    yield;
  }
}

function* arrangeSteps(model: MapModel): Generator<void, Point[]> {
  const weights = yield* linkWeightsSteps(model);
  const groupOf = yield* groupEntriesSteps(weights);
  const radius = cloudRadii(model);
  const byGroup = new Map<number, number[]>();
  const alone: number[] = [];
  weights.forEach((links, n) => {
    if (links.size === 0) alone.push(n);
    else {
      const members = byGroup.get(groupOf[n]!);
      if (members) members.push(n);
      else byGroup.set(groupOf[n]!, [n]);
    }
  });
  const x = new Float64Array(model.entries.length);
  const y = new Float64Array(model.entries.length);
  const groups: Group[] = [];
  for (const members of [...byGroup.values()].sort((a, b) => b.length - a.length || a[0]! - b[0]!)) {
    groups.push(yield* settleGroup(members, weights, radius, x, y));
  }
  const lone = alone.length > 0 ? yield* settleGroup(alone, weights, radius, x, y) : null;
  if (lone) groups.push(lone);
  yield* packGroups(groups, lone, weights);
  for (const group of groups) {
    for (const n of group.members) {
      x[n]! += group.x;
      y[n]! += group.y;
    }
  }
  return model.entries.map((_, n) => ({ x: Math.round(x[n]!), y: Math.round(y[n]!) }));
}

function drain<T>(steps: Generator<void, T>): T {
  for (;;) {
    const step = steps.next();
    if (step.done) return step.value;
  }
}

/** A place for every entry, worked out afresh. Null when `pause` said to stop. */
export async function arrangeAll(model: MapModel, pause: Pause): Promise<Point[] | null> {
  const steps = arrangeSteps(model);
  for (;;) {
    const answer = pause();
    if (!(typeof answer === "boolean" ? answer : await answer)) return null;
    const step = steps.next();
    if (step.done) return step.value;
  }
}

/** The entries one entry appears with, and how strongly (as in `linkWeights`, for one). */
function pullsOn(model: MapModel, entry: number): Array<[number, number]> {
  const shared = new Map<number, number>();
  for (const i of model.itemsOfEntry[entry]!) {
    const on = model.items[i]!.entries;
    if (on.length > MAX_PULLING_ENTRIES) continue;
    for (const other of on) {
      if (other !== entry) shared.set(other, (shared.get(other) ?? 0) + 1 / (on.length - 1));
    }
  }
  return [...shared]
    .map(([other, weight]): [number, number] => [other, weight / Math.sqrt(model.itemsOfEntry[other]!.length)])
    .sort((a, b) => b[1] - a[1] || a[0] - b[0]);
}

/**
 * A place for each entry that has none; every existing place stays as it is. A new entry goes
 * to the nearest free spot beside its strongest companion that has a place, else at the edge
 * of the entries on their own, else beside the map.
 */
export function placeNew(model: MapModel, places: ReadonlyArray<Point | null>): Point[] {
  const out: Array<Point | null> = [...places];
  const radius = cloudRadii(model);
  const taken = new Grid();
  let right = 0;
  let middle = 0;
  let count = 0;
  const occupy = (n: number, at: Point): void => {
    out[n] = at;
    taken.add(n, at.x, at.y, radius[n]!);
    right = count === 0 ? at.x + radius[n]! : Math.max(right, at.x + radius[n]!);
    middle += (at.y - middle) / ++count;
  };
  out.forEach((at, n) => at && occupy(n, at));

  const isFree = (x: number, y: number, r: number): boolean => {
    let free = true;
    taken.near(x, y, r + CLOUD_GAP, (b) => {
      const at = out[b]!;
      if (free && (at.x - x) ** 2 + (at.y - y) ** 2 < (r + radius[b]! + CLOUD_GAP) ** 2) free = false;
    });
    return free;
  };
  // How far out the last search from an anchor got: nearer spots are known to be taken.
  const reached = new Map<string, { distance: number; radius: number }>();
  const freeSpotNear = (anchor: Point, start: number, n: number): Point => {
    const r = radius[n]!;
    const key = `${anchor.x},${anchor.y}`;
    const last = reached.get(key);
    const step = Math.max(12, r / 2);
    for (let distance = last && last.radius <= r ? Math.max(start, last.distance) : start; ; distance += step) {
      const tries = Math.ceil((2 * Math.PI * Math.max(distance, 1)) / step);
      for (let i = 0; i < tries; i++) {
        const angle = n * GOLDEN_ANGLE + (i * 2 * Math.PI) / tries;
        const x = Math.round(anchor.x + Math.cos(angle) * distance);
        const y = Math.round(anchor.y + Math.sin(angle) * distance);
        if (isFree(x, y, r)) {
          reached.set(key, { distance, radius: r });
          return { x, y };
        }
      }
    }
  };

  // The middle of the placed entries that appear with nobody.
  const alone = out.flatMap((at, n) =>
    at && model.itemsOfEntry[n]!.every((i) => model.items[i]!.entries.length === 1) ? [at] : [],
  );
  const loneMiddle: Point | null = alone.length
    ? {
        x: Math.round(alone.reduce((s, p) => s + p.x, 0) / alone.length),
        y: Math.round(alone.reduce((s, p) => s + p.y, 0) / alone.length),
      }
    : null;

  let waiting = out.flatMap((at, n) => (at ? [] : [{ n, pulls: pullsOn(model, n) }]));
  while (waiting.length > 0) {
    const later: typeof waiting = [];
    for (const entry of waiting) {
      const companion = entry.pulls.find(([other]) => out[other]);
      if (!companion) {
        later.push(entry);
        continue;
      }
      const anchor = out[companion[0]]!;
      occupy(entry.n, freeSpotNear(anchor, radius[companion[0]]! + radius[entry.n]! + CLOUD_GAP, entry.n));
    }
    if (later.length === waiting.length) {
      const [first] = later.splice(0, 1);
      const outside = { x: Math.round(right + radius[first!.n]! + SEA_GAP), y: Math.round(middle) };
      occupy(first!.n, freeSpotNear(loneMiddle ?? outside, 0, first!.n));
    }
    waiting = later;
  }
  return out as Point[];
}

/** The size each cloud is drawn at: where two would touch, both are drawn smaller. */
export function cloudSizes(model: MapModel, places: ReadonlyArray<Point>): number[] {
  const radius = cloudRadii(model);
  const grid = new Grid();
  places.forEach((p, n) => grid.add(n, p.x, p.y, radius[n]!));
  return places.map((p, a) => {
    let scale = 1;
    grid.near(p.x, p.y, radius[a]!, (b) => {
      if (b === a) return;
      const distance = Math.hypot(places[b]!.x - p.x, places[b]!.y - p.y);
      scale = Math.min(scale, distance / (radius[a]! + radius[b]!));
    });
    return radius[a]! * Math.max(0.2, scale);
  });
}

/** Sets of clouds that lie close together, with a name for each. */
export function islandsOf(model: MapModel, places: ReadonlyArray<Point>, sizes: ReadonlyArray<number>): Island[] {
  const parent = places.map((_, i) => i);
  const root = (n: number): number => {
    while (parent[n] !== n) n = parent[n] = parent[parent[n]!]!;
    return n;
  };
  const reach = (n: number): number => sizes[n]! + SEA_GAP / 4;
  const grid = new Grid();
  places.forEach((p, a) => {
    grid.near(p.x, p.y, reach(a), (b) => {
      const q = places[b]!;
      if (Math.hypot(q.x - p.x, q.y - p.y) < reach(a) + reach(b)) parent[root(a)] = root(b);
    });
    grid.add(a, p.x, p.y, reach(a));
  });
  const members = new Map<number, number[]>();
  places.forEach((_, n) => {
    const list = members.get(root(n));
    if (list) list.push(n);
    else members.set(root(n), [n]);
  });
  const alone = (n: number): boolean => model.itemsOfEntry[n]!.every((i) => model.items[i]!.entries.length === 1);
  return [...members.values()].map((entries) => {
    // Entries are numbered most mentioned first, so the lowest numbers name the island.
    const name = entries.every(alone) && entries.length > 1
      ? ON_THEIR_OWN
      : entries.slice(0, 2).map((n) => model.entries[n]!.name).join(" · ");
    return {
      entries,
      name,
      first: name === ON_THEIR_OWN ? name : model.entries[entries[0]!]!.name,
      x: entries.reduce((s, n) => s + places[n]!.x, 0) / entries.length,
      top: Math.min(...entries.map((n) => places[n]!.y - sizes[n]!)),
    };
  });
}

/** Where each item's dot sits: a spiral inside its home cloud, oldest innermost. */
export function itemPositions(
  model: MapModel,
  places: ReadonlyArray<Point>,
  sizes: ReadonlyArray<number>,
): { points: Point[]; homes: number[] } {
  const homes = itemHomes(model);
  const own = new Array<number>(model.entries.length).fill(0);
  for (const home of homes) own[home]! += 1;
  const used = new Array<number>(model.entries.length).fill(0);
  const points = new Array<Point>(model.items.length);
  // Items are newest first, so going backwards starts with the oldest.
  for (let i = model.items.length - 1; i >= 0; i--) {
    const home = homes[i]!;
    const n = ++used[home]!;
    const scale = Math.min(1, (sizes[home]! - 3) / (15 + 6 * Math.sqrt(own[home]!)));
    const distance = (15 + 6 * Math.sqrt(n)) * scale;
    points[i] = {
      x: places[home]!.x + Math.cos(n * GOLDEN_ANGLE) * distance,
      y: places[home]!.y + Math.sin(n * GOLDEN_ANGLE) * distance,
    };
  }
  return { points, homes };
}
