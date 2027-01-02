// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it } from "vitest";

import {
  choiceFromParams,
  companions,
  findWay,
  highlightFor,
  paramsForChoice,
  relatedItems,
  searchMap,
  someNames,
  type MapChoice,
} from "../../../src/features/map/mapModel";
import { model } from "./mapFixtures";

describe("companions", () => {
  it("counts the shared items by kind and orders by count, then latest, then name", () => {
    const of = model(["me", "zed", "amy", "often"], [
      ["me", "zed"],
      ["me", "amy"],
      ["me", "often"],
      ["me", "often"],
    ]);
    const found = companions(of, 0);
    expect(found.map((c) => of.entries[c.entry]!.id)).toEqual(["often", "zed", "amy"]);
    expect(found[0]!.total).toBe(2);
    expect(found[0]!.shared).toEqual({ document: 1, chat: 0, note: 1 });
    expect(found[0]!.lastReadAt).toBe(of.items[2]!.read_at);
  });
});

describe("relatedItems", () => {
  it("says which entries both mention, most first", () => {
    const of = model(["a", "b", "c"], [["a", "b"], ["a"], ["a", "b"], ["c"]]);
    const related = relatedItems(of, 0);
    expect(related.map((r) => r.item)).toEqual([2, 1]);
    expect(related[0]!.both).toEqual([0, 1]);
  });
});

describe("findWay", () => {
  it("prefers a rare companion over one that is everywhere", () => {
    const busy = Array.from({ length: 30 }, () => ["everywhere"]);
    const of = model(["from", "to", "everywhere", "rare"], [
      ["from", "everywhere"],
      ["everywhere", "to"],
      ["from", "rare"],
      ["rare", "to"],
      ...busy,
    ]);
    expect(findWay(of, 0, 1)!.map((h) => h.to)).toEqual([3, 1]);
  });

  it("has no way between two that share nothing, and none to go for the same entry", () => {
    const of = model(["a", "b"], [["a"], ["b"]]);
    expect(findWay(of, 0, 1)).toBeNull();
    expect(findWay(of, 0, 0)).toEqual([]);
  });
});

describe("searchMap", () => {
  it("finds entries by name or other name, then items by title", () => {
    const of = model([{ id: "1", name: "Ruth", aliases: ["Oma"] }, { id: "2", name: "Title club" }], [["1"]]);
    expect(searchMap(of, "oma")).toEqual([{ type: "entry", index: 0 }]);
    expect(searchMap(of, "title")).toEqual([
      { type: "entry", index: 1 },
      { type: "item", index: 0 },
    ]);
    expect(searchMap(of, "  ")).toEqual([]);
  });
});

describe("the address", () => {
  it.each<MapChoice>([
    { type: "none" },
    { type: "entry", id: "x" },
    { type: "item", key: "note:n1" },
    { type: "way", from: "x", to: "y" },
  ])("round-trips %o", (choice) => {
    expect(choiceFromParams(new URLSearchParams(paramsForChoice(choice)))).toEqual(choice);
  });
});

describe("highlightFor", () => {
  it("lights an entry with its twelve strongest companions and lines only for those", () => {
    const ids = Array.from({ length: 16 }, (_, i) => `e${i}`);
    const of = model(ids, ids.slice(1).map((id) => ["e0", id]));
    const light = highlightFor(of, { type: "entry", id: "e0" })!;
    expect(light.lines).toHaveLength(12);
    expect(light.entries.size).toBe(13);
    expect(light.items.size).toBe(15);
  });

  it("lights nothing special for none or for something not on the map", () => {
    const of = model(["a"], [["a"]]);
    expect(highlightFor(of, { type: "none" })).toBeNull();
    expect(highlightFor(of, { type: "entry", id: "gone" })).toBeNull();
  });
});

describe("someNames", () => {
  it("joins a few and counts the rest", () => {
    expect(someNames(["A"])).toBe("A");
    expect(someNames(["A", "B", "C"])).toBe("A, B and C");
    expect(someNames(["A", "B", "C", "D", "E"])).toBe("A, B and 3 more");
  });
});
