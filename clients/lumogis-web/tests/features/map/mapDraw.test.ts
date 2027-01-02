// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it, vi } from "vitest";

import { buildGeometry, drawMap, fitMap, hitTest, screenPoint, type Box, type Scene } from "../../../src/features/map/mapDraw";
import { model } from "./mapFixtures";

const of = model([{ id: "a", name: "<b>Anna</b>" }, { id: "b", name: "Ben", kind: "org" }], [["a"], ["b"]]);
const geometry = buildGeometry(of, [{ x: 0, y: 0 }, { x: 400, y: 0 }]);
const colours = {
  sea: "#000", land: "#111", coast: "#222", text: "#fff", muted: "#999", link: "#fa0", linkInk: "#a60",
  kinds: { person: "#100", org: "#200", project: "#300", concept: "#400", other: "#500" },
};
const scene: Scene = {
  geometry,
  camera: { x: 200, y: 0, k: 1 },
  width: 800,
  height: 600,
  coveredBelow: 0,
  controls: [],
  pixelRatio: 1,
  colours,
  fonts: { ui: "sans-serif", display: "serif" },
  light: null,
  chosen: null,
  hover: null,
  hiddenKinds: new Set(),
};

describe("hitTest", () => {
  it("finds the entry under the finger, and nothing on open sea", () => {
    const at = screenPoint(scene, geometry.places[1]!);
    expect(hitTest(scene, at.x, at.y)).toEqual({ entry: 1 });
    expect(hitTest(scene, 5, 5)).toBeNull();
  });

  it("finds an item's dot, and skips hidden kinds", () => {
    const dot = screenPoint(scene, geometry.dots[0]!);
    expect(hitTest(scene, dot.x, dot.y)).toEqual({ item: 0 });
    expect(hitTest({ ...scene, hiddenKinds: new Set(["person" as const]) }, dot.x, dot.y)).toBeNull();
  });
});

describe("drawMap", () => {
  it("writes names with fillText, so they are only ever text", () => {
    const written: string[] = [];
    const ctx = new Proxy(
      { fillText: (t: string) => written.push(t), measureText: (t: string) => ({ width: t.length * 7 }) } as Record<string, unknown>,
      { get: (target, key) => target[key as string] ?? vi.fn(), set: () => true },
    ) as unknown as CanvasRenderingContext2D;
    drawMap(ctx, scene);
    expect(written).toEqual(expect.arrayContaining(["<b>Anna</b>", "Ben"]));
  });
});

/** What a frame writes, the curves it draws and the colours it strokes with. */
function drawn(over: Partial<Scene>) {
  const texts: string[] = [];
  const strokes: unknown[] = [];
  let curves = 0;
  const state: Record<string, unknown> = {
    measureText: (t: string) => ({ width: t.length * 7 }),
    fillText: (t: string) => texts.push(t),
    stroke: () => strokes.push(state.strokeStyle),
    quadraticCurveTo: () => curves++,
  };
  const ctx = new Proxy(state, {
    get: (target, key) => target[key as string] ?? vi.fn(),
    set: (target, key, value) => ((target[key as string] = value), true),
  }) as unknown as CanvasRenderingContext2D;
  drawMap(ctx, { ...scene, ...over });
  return { texts, strokes, curves };
}

// Ben is an organisation and the home of item 1.
describe("a switched-off kind", () => {
  const hiddenKinds = new Set(["org" as const]);
  const light = (over: Partial<NonNullable<Scene["light"]>>) => ({
    entries: new Set([0, 1]),
    items: new Set([0, 1]),
    titled: new Set<number>(),
    lines: [],
    ...over,
  });

  it.each([
    ["to a hidden entry", { entry: 0 }, { entry: 1 }],
    ["from a hidden entry", { entry: 1 }, { entry: 0 }],
    ["to a hidden item", { entry: 0 }, { item: 1 }],
    ["from a hidden item", { item: 1 }, { entry: 0 }],
  ])("draws no line %s", (_, from, to) => {
    const lines = [{ from, to, width: 1, dashed: false }];
    expect(drawn({ light: light({ lines }) }).curves).toBe(1);
    expect(drawn({ light: light({ lines }), hiddenKinds }).curves).toBe(0);
  });

  it.each([
    ["entry", { entry: 1 }, "Ben"],
    ["item", { item: 1 }, "Title 1"],
  ])("leaves out the ring and name of a chosen or hovered %s", (_, target, name) => {
    const on = drawn({ chosen: target, hover: target });
    expect(on.strokes).toEqual(expect.arrayContaining([colours.text, colours.linkInk]));
    expect(on.texts).toContain(name);
    const off = drawn({ chosen: target, hover: target, hiddenKinds });
    expect(off.strokes).not.toContain(colours.text);
    expect(off.strokes).not.toContain(colours.linkInk);
    expect(off.texts).not.toContain(name);
  });

  it("writes no title of a hidden item", () => {
    const titled = new Set([0, 1]);
    // Close in, so that a title is not crowded out by the names.
    const near = { light: light({ titled }), camera: { x: 200, y: 0, k: 4 }, width: 2000 };
    expect(drawn(near).texts).toContain("Title 1");
    const { texts } = drawn({ ...near, hiddenKinds });
    expect(texts).toContain("Title 0");
    expect(texts).not.toContain("Title 1");
  });

  it("does not let hidden items use up the titles", () => {
    const of = model(
      [{ id: "a" }, { id: "b", kind: "org" }],
      [...Array.from({ length: 60 }, () => ["b"]), ["a"]],
    );
    const geometry = buildGeometry(of, [{ x: 0, y: 0 }, { x: 400, y: 0 }]);
    const { texts } = drawn({ geometry, hiddenKinds, camera: { x: 200, y: 0, k: 3.5 }, width: 2000 });
    expect(texts).toContain("Title 60");
  });
});

/** What the island names write: text, font size and where. A letter is half as wide as the font is high. */
function islandNames(over: Partial<Scene> & Pick<Scene, "geometry">) {
  const written: Array<{ text: string; size: number; y: number }> = [];
  const state: Record<string, unknown> = {
    measureText: (t: string) => ({ width: (t.length * parseInt(String(state.font).split(" ")[1]!, 10)) / 2 }),
    fillText: (text: string, _x: number, y: number) => {
      if (String(state.font).endsWith("Display")) written.push({ text, size: parseInt(String(state.font).split(" ")[1]!, 10), y });
    },
  };
  const ctx = new Proxy(state, {
    get: (target, key) => target[key as string] ?? vi.fn(),
    set: (target, key, value) => ((target[key as string] = value), true),
  }) as unknown as CanvasRenderingContext2D;
  drawMap(ctx, { ...scene, fonts: { ui: "sans-serif", display: "Display" }, camera: { x: 35, y: 0, k: 1 }, ...over });
  return written;
}

/** An island of two around (35, 0), and others of two around (35, y) for each y given. */
function isles(...others: number[]) {
  const names = ["Alexandra", "Bartholomew", ...others.flatMap((_, i) => [`C${i}`, `D${i}`])];
  const of = model(
    names.map((name) => ({ id: name, name })),
    [["Alexandra", "Bartholomew"], ...others.map((_, i) => [`C${i}`, `D${i}`])],
  );
  const places = [0, ...others].flatMap((y) => [{ x: 0, y }, { x: 70, y }]);
  return buildGeometry(of, places);
}

const both = "Alexandra · Bartholomew";

describe("island names", () => {
  it("writes both names above an island wide enough for them, smaller on a phone", () => {
    const [name] = islandNames({ geometry: isles() });
    expect(name).toMatchObject({ text: both, size: 18 });
    expect(name!.y).toBeLessThan(300 - 54);
    expect(islandNames({ geometry: isles(), width: 390, camera: { x: 35, y: 0, k: 1 } })[0]).toMatchObject({ text: both, size: 13 });
  });

  it("writes the first name alone and smaller where both are much wider than the island", () => {
    expect(islandNames({ geometry: isles(), camera: { x: 35, y: 0, k: 0.6 } })).toMatchObject([{ text: "Alexandra", size: 14 }]);
  });

  it("leaves the name out where the first one is too wide as well, and never cuts", () => {
    expect(islandNames({ geometry: isles(), camera: { x: 35, y: 0, k: 0.25 } })).toEqual([]);
  });

  it("goes below an island whose northern neighbour is in the way, and is left out between two", () => {
    const below = islandNames({ geometry: isles(-125) }).find((n) => n.text === both)!;
    expect(below.y).toBeGreaterThan(300 + 30);
    expect(islandNames({ geometry: isles(-125, 125) }).map((n) => n.text)).not.toContain(both);
  });

  it("keeps off a button lying on the map", () => {
    const button: Box = [0, 200, 800, 44];
    expect(islandNames({ geometry: isles(), controls: [button] })[0]!.y).toBeGreaterThan(300);
  });

  it("lets the larger island choose first", () => {
    const of = model(["a", "b", "c", "d", "e"], [["a", "b"], ["c", "d", "e"]]);
    const geometry = buildGeometry(of, [0, 70, 600, 670, 740].map((x) => ({ x: x - 340, y: 0 })));
    expect(islandNames({ geometry, camera: { x: 0, y: 0, k: 1 } }).map((n) => n.text)).toEqual(["c · d", "a · b"]);
  });
});

describe("fitMap", () => {
  it("fills the free area and leaves no land under a button", () => {
    const open = fitMap(geometry, [0, 0, 400, 400], [], 2);
    expect([open.atX, open.atY]).toEqual([200, 200]);
    const button: Box = [360, 180, 40, 40];
    const clear = fitMap(geometry, [0, 0, 400, 400], [button], 2);
    const east = geometry.places[1]!;
    const x = clear.atX + (east.x - clear.x) * clear.k;
    const y = clear.atY + (east.y - clear.y) * clear.k;
    const r = (geometry.sizes[1]! + 24) * clear.k;
    expect(Math.hypot(x - Math.max(360, Math.min(400, x)), y - Math.max(180, Math.min(220, y)))).toBeGreaterThanOrEqual(r);
    expect(clear.k).toBeGreaterThan(open.k * 0.6);
  });
});

describe("an island that carries one entry's name", () => {
  it("does not write that entry's name a second time", () => {
    const written: string[] = [];
    const state: Record<string, unknown> = {
      // The two names together are too wide for the island, the first alone fits.
      measureText: (t: string) => ({ width: (t.length * parseInt(String(state.font).split(" ")[1]!, 10)) / 2 }),
      fillText: (text: string) => written.push(text),
    };
    const ctx = new Proxy(state, {
      get: (target, key) => target[key as string] ?? vi.fn(),
      set: (target, key, value) => ((target[key as string] = value), true),
    }) as unknown as CanvasRenderingContext2D;
    drawMap(ctx, { ...scene, geometry: isles(), fonts: { ui: "sans-serif", display: "Display" }, camera: { x: 35, y: 0, k: 0.8 } });
    expect(written).not.toContain(both);
    expect(written.filter((t) => t === "Alexandra")).toHaveLength(1);
    expect(written).toContain("Bartholomew");
  });
});
