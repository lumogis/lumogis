// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it } from "vitest";

import {
  arrangeAll,
  cloudRadii,
  cloudSizes,
  groupEntries,
  islandsOf,
  itemPositions,
  linkWeights,
  ON_THEIR_OWN,
  placeNew,
  type Point,
} from "../../../src/features/map/mapLayout";
import type { MapModel } from "../../../src/features/map/mapModel";
import { model } from "./mapFixtures";

const go = () => true;
const times = (n: number, ids: string[]): string[][] => Array.from({ length: n }, () => ids);

/** Two families with one thin link between them, and two entries on their own. */
const families = (): MapModel =>
  model(
    ["a", "b", "c", "d", "e", "f", "g", "h"],
    [...times(5, ["a", "b", "c"]), ...times(5, ["d", "e", "f"]), ["a", "d"], ["g"], ["h"]],
  );

function overlaps(of: MapModel, places: Point[]): string[] {
  // The full radii: cloudSizes has already shrunk whatever overlaps.
  const radius = cloudRadii(of);
  const bad: string[] = [];
  for (let a = 0; a < places.length; a++) {
    for (let b = a + 1; b < places.length; b++) {
      const distance = Math.hypot(places[a]!.x - places[b]!.x, places[a]!.y - places[b]!.y);
      if (distance < radius[a]! + radius[b]! - 1) bad.push(`${a}-${b}`);
    }
  }
  return bad;
}

describe("overlaps", () => {
  it("reports two clouds set half over each other", () => {
    const of = model(["a", "b"], [["a"], ["b"]]);
    expect(overlaps(of, [{ x: 0, y: 0 }, { x: cloudRadii(of)[0]!, y: 0 }])).toEqual(["0-1"]);
  });
});

describe("arrangeAll", () => {
  it("gives the same places for the same data", async () => {
    expect(await arrangeAll(families(), go)).toEqual(await arrangeAll(families(), go));
  });

  it("keeps clouds apart and sets two linked families down as two islands", async () => {
    const of = families();
    const places = (await arrangeAll(of, go))!;
    expect(overlaps(of, places)).toEqual([]);
    const islands = islandsOf(of, places, cloudSizes(of, places));
    const sets = islands.map((i) => i.entries.map((e) => of.entries[e]!.id).join("")).sort();
    expect(sets).toEqual(["abc", "def", "gh"]);
    expect(islands.map((i) => i.name)).toContain("a · b");
    expect(islands.map((i) => i.name)).toContain(ON_THEIR_OWN);
  });

  it("handles no entry, one entry and everybody on their own", async () => {
    expect(await arrangeAll(model([], []), go)).toEqual([]);
    expect(await arrangeAll(model(["a"], [["a"]]), go)).toEqual([{ x: 0, y: 0 }]);
    const alone = model(["a", "b", "c"], [["a"], ["b"], ["c"]]);
    expect(overlaps(alone, (await arrangeAll(alone, go))!)).toEqual([]);
  });

  it("leaves an item with more than 60 entries out of the pull", async () => {
    const ids = Array.from({ length: 61 }, (_, i) => `e${i}`);
    const of = model(ids, [ids]);
    expect(linkWeights(of).every((links) => links.size === 0)).toBe(true);
    expect(await arrangeAll(of, go)).toHaveLength(61);
  });

  it("asks to pause between steps and stops when told", async () => {
    let asked = 0;
    const result = await arrangeAll(families(), async () => ++asked < 5);
    expect(result).toBeNull();
    expect(asked).toBe(5);
  });
});

describe("groupEntries", () => {
  it("puts each family in its own group", () => {
    const groups = groupEntries(linkWeights(families()));
    expect(groups[0]).toBe(groups[1]);
    expect(groups[3]).toBe(groups[4]);
    expect(groups[0]).not.toBe(groups[3]);
  });
});

describe("placeNew", () => {
  it("leaves every existing place untouched and finds a free spot next to the companion", () => {
    const of = model(["a", "b", "c", "new"], [["a", "new"], ["a", "new"], ["b"], ["c"]]);
    const before: Array<Point | null> = [{ x: 0, y: 0 }, { x: 800, y: 0 }, { x: 1600, y: 0 }, null];
    const after = placeNew(of, before);
    expect(after.slice(0, 3)).toEqual(before.slice(0, 3));
    expect(Math.hypot(after[3]!.x, after[3]!.y)).toBeLessThan(160);
    expect(overlaps(of, after)).toEqual([]);
  });

  it("puts an entry without companions at the edge of those on their own", () => {
    const of = model(["a", "b", "lone", "new"], [["a", "b"], ["lone"], ["new"]]);
    const after = placeNew(of, [{ x: 0, y: 0 }, { x: 90, y: 0 }, { x: 0, y: 900 }, null]);
    expect(Math.hypot(after[3]!.x, after[3]!.y - 900)).toBeLessThan(150);
  });

  it("puts it beside the map when there is nobody to put it near", () => {
    const of = model(["a", "b", "new"], [["a", "b"], ["new"]]);
    const after = placeNew(of, [{ x: 0, y: 0 }, { x: 90, y: 0 }, null]);
    expect(after[2]!.x).toBeGreaterThan(90);
  });
});

describe("itemPositions", () => {
  it("puts a dot in the cloud of its entry with the fewest items, oldest innermost", () => {
    const of = model(["busy", "quiet"], [["busy", "quiet"], ["busy"], ["quiet"], ["busy"]]);
    const places = [{ x: 0, y: 0 }, { x: 500, y: 0 }];
    const { points, homes } = itemPositions(of, places, cloudSizes(of, places));
    expect(homes).toEqual([1, 0, 1, 0]);
    const fromQuiet = (i: number) => Math.hypot(points[i]!.x - 500, points[i]!.y);
    expect(fromQuiet(2)).toBeLessThan(fromQuiet(0));
  });
});
