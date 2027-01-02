// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Drawing the map on a canvas and finding what is under a finger. No React and no DOM
// beyond the context handed in. Names and titles are written with `fillText`, so they are
// only ever text.

import type { EntityKind } from "../../api/search";
import { KIND_ORDER } from "../entities/kindLabels";
import { cloudSizes, islandsOf, itemPositions, type Island, type Point } from "./mapLayout";
import type { Highlight, MapLine, MapModel } from "./mapModel";

/** A thing on the map, by its position in the model. */
export type Target = { entry: number } | { item: number };

export interface Camera {
  x: number;
  y: number;
  /** Screen pixels for one unit of the map. */
  k: number;
}

export interface MapColours {
  sea: string;
  land: string;
  coast: string;
  text: string;
  muted: string;
  link: string;
  linkInk: string;
  kinds: Record<EntityKind, string>;
}

export interface MapFonts {
  ui: string;
  display: string;
}

/** What follows from the places; worked out once, not for every frame. */
export interface Geometry {
  model: MapModel;
  places: Point[];
  sizes: number[];
  dots: Point[];
  homes: number[];
  /** Most entries first, each with the box around its land. */
  islands: Array<Island & { box: Box }>;
  /** Neighbouring clouds of an island, whose land is joined. */
  bridges: Array<[number, number]>;
  /** Entries in the order their names get room: people first, then the most mentioned. */
  nameOrder: number[];
}

export interface Scene {
  geometry: Geometry;
  camera: Camera;
  width: number;
  height: number;
  /** Pixels hidden under a panel at the foot; no name is written there. */
  coveredBelow: number;
  /** Buttons lying on the map; no name is written under them. */
  controls: Box[];
  pixelRatio: number;
  colours: MapColours;
  fonts: MapFonts;
  light: Highlight | null;
  chosen: Target | null;
  hover: Target | null;
  hiddenKinds: ReadonlySet<EntityKind>;
}

/** Corners of each kind's shape around (0, 0); people are circles. Also used by `KindMark`. */
export const KIND_SHAPES: Record<EntityKind, ReadonlyArray<readonly [number, number]> | null> = {
  person: null,
  org: [[-0.9, -0.9], [0.9, -0.9], [0.9, 0.9], [-0.9, 0.9]],
  project: [[0, -1.2], [1.15, 0.85], [-1.15, 0.85]],
  concept: [[0, -1.25], [1.1, 0], [0, 1.25], [-1.1, 0]],
  other: [[1.1, 0], [0.55, 0.95], [-0.55, 0.95], [-1.1, 0], [-0.55, -0.95], [0.55, -0.95]],
};

const FULL_CIRCLE = Math.PI * 2;
const LAND_MARGIN = 24;

/** The box around these entries' land, as left, top, width, height. */
function landBox(entries: number[], places: Point[], sizes: number[]): Box {
  let [x0, y0, x1, y1] = [Infinity, Infinity, -Infinity, -Infinity];
  for (const e of entries) {
    const r = sizes[e]! + LAND_MARGIN;
    x0 = Math.min(x0, places[e]!.x - r);
    y0 = Math.min(y0, places[e]!.y - r);
    x1 = Math.max(x1, places[e]!.x + r);
    y1 = Math.max(y1, places[e]!.y + r);
  }
  return [x0, y0, x1 - x0, y1 - y0];
}

export function buildGeometry(model: MapModel, places: Point[]): Geometry {
  const sizes = cloudSizes(model, places);
  const { points: dots, homes } = itemPositions(model, places, sizes);
  const islands = islandsOf(model, places, sizes)
    .sort((a, b) => b.entries.length - a.entries.length)
    .map((island) => ({ ...island, box: landBox(island.entries, places, sizes) }));
  const bridges: Array<[number, number]> = [];
  for (const island of islands) {
    const byX = [...island.entries].sort((a, b) => places[a]!.x - places[b]!.x);
    byX.forEach((a, i) => {
      // Only the few clouds just to the east can be close enough.
      for (let j = i + 1; j < byX.length && places[byX[j]!]!.x - places[a]!.x < 260; j++) {
        const b = byX[j]!;
        const distance = Math.hypot(places[b]!.x - places[a]!.x, places[b]!.y - places[a]!.y);
        if (distance < sizes[a]! + sizes[b]! + 45) bridges.push([a, b]);
      }
    });
  }
  const person = (e: number): number => (model.entries[e]!.kind === "person" ? 1 : 0);
  const nameOrder = model.entries
    .map((_, e) => e)
    .sort((a, b) => person(b) - person(a) || model.itemsOfEntry[b]!.length - model.itemsOfEntry[a]!.length);
  return { model, places, sizes, dots, homes, islands, bridges, nameOrder };
}

export function screenPoint(scene: Scene, p: Point): Point {
  const { camera, width, height } = scene;
  return { x: (p.x - camera.x) * camera.k + width / 2, y: (p.y - camera.y) * camera.k + height / 2 };
}

const entryShown = (scene: Scene, e: number): boolean => !scene.hiddenKinds.has(scene.geometry.model.entries[e]!.kind);

/** An entry goes by its own kind, an item's dot by the kind of its home entry. */
const shown = (scene: Scene, target: Target): boolean =>
  entryShown(scene, "entry" in target ? target.entry : scene.geometry.homes[target.item]!);

/** Radius on screen of an entry's shape: grows slowly with its items and with the zoom. */
export function entryRadius(scene: Scene, e: number): number {
  const count = scene.geometry.model.itemsOfEntry[e]!.length;
  return Math.min(26, (5 + Math.sqrt(count) * 0.55) * Math.pow(scene.camera.k, 0.45) * 1.15);
}

const dotRadius = (k: number): number => Math.max(0.9, Math.min(5.5, 2.3 * Math.pow(k, 0.75)));

function addShape(ctx: CanvasRenderingContext2D, kind: EntityKind, x: number, y: number, r: number): void {
  const corners = KIND_SHAPES[kind];
  if (!corners) {
    ctx.moveTo(x + r, y);
    ctx.arc(x, y, r, 0, FULL_CIRCLE);
    return;
  }
  corners.forEach(([cx, cy], i) => ctx[i ? "lineTo" : "moveTo"](x + cx * r, y + cy * r));
  ctx.closePath();
}

const offScreen = (scene: Scene, p: Point, margin: number): boolean =>
  p.x < -margin || p.y < -margin || p.x > scene.width + margin || p.y > scene.height + margin;

/** Shapes filled together. One path with thousands of overlapping circles is very slow to fill. */
const FILL_BATCH = 40;

/** Collects shapes of one colour and fills them a few at a time. */
function batched(ctx: CanvasRenderingContext2D): { add: (trace: () => void) => void; flush: () => void } {
  let count = 0;
  ctx.beginPath();
  const flush = (): void => {
    if (count) ctx.fill("nonzero");
    ctx.beginPath();
    count = 0;
  };
  return {
    add(trace) {
      trace();
      if (++count >= FILL_BATCH) flush();
    },
    flush,
  };
}

/** The land: first a slightly wider coast, then the land on top of it. */
function drawLand(ctx: CanvasRenderingContext2D, scene: Scene): void {
  const { places, sizes, bridges } = scene.geometry;
  const k = scene.camera.k;
  const screen = places.map((p) => screenPoint(scene, p));
  for (const coast of [true, false]) {
    ctx.fillStyle = coast ? scene.colours.coast : scene.colours.land;
    const shapes = batched(ctx);
    screen.forEach((p, e) => {
      const r = (sizes[e]! + LAND_MARGIN) * k + (coast ? 1.6 : 0);
      if (offScreen(scene, p, r)) return;
      shapes.add(() => {
        ctx.moveTo(p.x + r, p.y);
        ctx.arc(p.x, p.y, r, 0, FULL_CIRCLE);
      });
    });
    // Far out the circles overlap anyway and the joins cannot be seen.
    for (const [a, b] of k < 0.25 ? [] : bridges) {
      const from = screen[a]!;
      const to = screen[b]!;
      const margin = 200 * k;
      if (offScreen(scene, from, margin) && offScreen(scene, to, margin)) continue;
      const half = Math.min(sizes[a]!, sizes[b]!) * 0.85 * k;
      const angle = Math.atan2(to.y - from.y, to.x - from.x) + Math.PI / 2;
      const dx = Math.cos(angle) * half;
      const dy = Math.sin(angle) * half;
      shapes.add(() => {
        ctx.moveTo(from.x - dx, from.y - dy);
        ctx.lineTo(to.x - dx, to.y - dy);
        ctx.lineTo(to.x + dx, to.y + dy);
        ctx.lineTo(from.x + dx, from.y + dy);
        ctx.closePath();
      });
    }
    shapes.flush();
  }
}

const worldOf = (geometry: Geometry, end: MapLine["from"]): Point =>
  "entry" in end ? geometry.places[end.entry]! : geometry.dots[end.item]!;

/** Curved lines, only for what is chosen. */
function drawLines(ctx: CanvasRenderingContext2D, scene: Scene): void {
  for (const line of scene.light?.lines ?? []) {
    if (!shown(scene, line.from) || !shown(scene, line.to)) continue;
    const a = screenPoint(scene, worldOf(scene.geometry, line.from));
    const b = screenPoint(scene, worldOf(scene.geometry, line.to));
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.quadraticCurveTo((a.x + b.x) / 2 - (b.y - a.y) * 0.12, (a.y + b.y) / 2 + (b.x - a.x) * 0.12, b.x, b.y);
    ctx.setLineDash(line.dashed ? [5, 5] : []);
    ctx.lineWidth = line.width;
    ctx.strokeStyle = line.dashed ? scene.colours.linkInk : scene.colours.link;
    ctx.globalAlpha = line.dashed ? 0.75 : 0.85;
    ctx.stroke();
  }
  ctx.setLineDash([]);
  ctx.globalAlpha = 1;
}

/** The items as dots, coloured by the kind of their home entry, one path for each colour. */
function drawDots(ctx: CanvasRenderingContext2D, scene: Scene): void {
  const { dots, homes, model } = scene.geometry;
  const { light } = scene;
  const r = dotRadius(scene.camera.k);
  for (const lit of light ? [false, true] : [true]) {
    for (const kind of KIND_ORDER) {
      if (scene.hiddenKinds.has(kind)) continue;
      ctx.fillStyle = scene.colours.kinds[kind];
      ctx.globalAlpha = lit ? (light ? 0.95 : 0.6) : 0.12;
      const shapes = batched(ctx);
      const radius = light && lit ? r * 1.25 : r;
      for (let i = 0; i < dots.length; i++) {
        if (model.entries[homes[i]!]!.kind !== kind) continue;
        if (light && light.items.has(i) !== lit) continue;
        const p = screenPoint(scene, dots[i]!);
        if (offScreen(scene, p, 12)) continue;
        if (lit && light?.titled.has(i)) {
          const large = Math.max(3.5, r * 1.6);
          shapes.add(() => {
            ctx.moveTo(p.x + large, p.y);
            ctx.arc(p.x, p.y, large, 0, FULL_CIRCLE);
          });
          continue;
        }
        // Far out a dot is about a pixel, and a square is much quicker.
        if (radius < 1.5) ctx.fillRect(p.x - radius, p.y - radius, radius * 2, radius * 2);
        else {
          shapes.add(() => {
            ctx.moveTo(p.x + radius, p.y);
            ctx.arc(p.x, p.y, radius, 0, FULL_CIRCLE);
          });
        }
      }
      shapes.flush();
    }
  }
  ctx.globalAlpha = 1;
}

function drawEntries(ctx: CanvasRenderingContext2D, scene: Scene): void {
  const { model, places } = scene.geometry;
  for (let e = 0; e < places.length; e++) {
    if (!entryShown(scene, e)) continue;
    const p = screenPoint(scene, places[e]!);
    if (offScreen(scene, p, 40)) continue;
    const r = entryRadius(scene, e);
    const kind = model.entries[e]!.kind;
    ctx.globalAlpha = !scene.light || scene.light.entries.has(e) ? 1 : 0.14;
    if (r > 3.5) {
      ctx.beginPath();
      addShape(ctx, kind, p.x, p.y, r + 2);
      ctx.fillStyle = scene.colours.land;
      ctx.fill();
    }
    ctx.beginPath();
    addShape(ctx, kind, p.x, p.y, r);
    ctx.fillStyle = scene.colours.kinds[kind];
    ctx.fill();
  }
  ctx.globalAlpha = 1;
}

function targetCircle(scene: Scene, target: Target, extra: number): { p: Point; r: number } {
  if ("entry" in target) {
    return { p: screenPoint(scene, scene.geometry.places[target.entry]!), r: entryRadius(scene, target.entry) + extra };
  }
  return { p: screenPoint(scene, scene.geometry.dots[target.item]!), r: dotRadius(scene.camera.k) * 1.6 + extra };
}

function drawRings(ctx: CanvasRenderingContext2D, scene: Scene): void {
  const ring = (target: Target, extra: number, width: number, colour: string): void => {
    const { p, r } = targetCircle(scene, target, extra);
    ctx.beginPath();
    ctx.arc(p.x, p.y, r, 0, FULL_CIRCLE);
    ctx.lineWidth = width;
    ctx.strokeStyle = colour;
    ctx.stroke();
  };
  if (scene.chosen && shown(scene, scene.chosen)) ring(scene.chosen, 7, 3, scene.colours.text);
  if (scene.hover && shown(scene, scene.hover)) ring(scene.hover, 5, 2, scene.colours.linkInk);
}

export function cutText(text: string, length: number): string {
  return text.length > length ? `${text.slice(0, length - 1).trimEnd()}…` : text;
}

/** Left, top, width, height. */
export type Box = [number, number, number, number];

const overlap = (a: Box, b: Box): boolean => a[0] < b[0] + b[2] && a[0] + a[2] > b[0] && a[1] < b[1] + b[3] && a[1] + a[3] > b[1];

/** Does a circle reach into a box? */
const reaches = (x: number, y: number, r: number, b: Box): boolean =>
  Math.hypot(x - Math.max(b[0], Math.min(b[0] + b[2], x)), y - Math.max(b[1], Math.min(b[1] + b[3], y))) < r;

const squareAround = (x: number, y: number, r: number): Box => [x - r, y - r, r * 2, r * 2];

/** Writes names so that they do not cover each other. */
class Labels {
  private taken: Box[];

  constructor(
    private readonly ctx: CanvasRenderingContext2D,
    private readonly scene: Scene,
  ) {
    this.taken = [...scene.controls];
  }

  widthOf(text: string, style: { size: number; weight: number; family: string }): number {
    this.ctx.font = `${style.weight} ${style.size}px ${style.family}`;
    return this.ctx.measureText(text).width;
  }

  /** Keep names off an entry's shape. */
  keepClear(x: number, y: number, r: number): void {
    this.taken.push(squareAround(x, y, r));
  }

  write(
    text: string,
    x: number,
    y: number,
    style: { size: number; weight: number; family: string; colour: string; align?: "left" | "center" },
    /** `always`: even over others. `inside`: moved in from the edges. `blocked`: more to keep off. */
    { always = false, inside = false, blocked = undefined as ((box: Box) => boolean) | undefined } = {},
  ): boolean {
    const { ctx, scene } = this;
    const align = style.align ?? "center";
    const width = this.widthOf(text, style);
    if (inside) x = Math.max(width / 2 + 6, Math.min(scene.width - width / 2 - 6, x));
    const box: Box = [(align === "center" ? x - width / 2 : x) - 4, y - style.size * 0.65 - 2, width + 8, style.size * 1.3 + 4];
    if (box[0] > scene.width || box[0] + box[2] < 0 || box[1] + box[3] > scene.height - scene.coveredBelow || box[1] + box[3] < 0) return false;
    if (align === "left" && box[0] + box[2] > scene.width) return false;
    if (!always && (this.taken.some((other) => overlap(box, other)) || blocked?.(box))) return false;
    this.taken.push(box);
    ctx.textAlign = align;
    ctx.textBaseline = "middle";
    ctx.lineJoin = "round";
    ctx.lineWidth = 4;
    ctx.strokeStyle = scene.colours.sea;
    ctx.globalAlpha = 0.9;
    ctx.strokeText(text, x, y);
    ctx.globalAlpha = 1;
    ctx.fillStyle = style.colour;
    ctx.fillText(text, x, y);
    return true;
  }
}

/** A name wider than this many times its island is too much for it. */
const MUCH_WIDER = 1.4;

/**
 * Island names, the larger islands first: above, else below the island, on open sea. The two
 * names, else the first one smaller, else none until the zoom makes room. Never cut.
 */
function drawIslandNames(labels: Labels, scene: Scene): Set<number> {
  /** Entries whose name alone stands on their island. */
  const carried = new Set<number>();
  const { places, sizes, islands } = scene.geometry;
  const { camera, width, height } = scene;
  const narrow = width < 500;
  const style = (size: number) => ({ size, weight: 700, family: scene.fonts.display, colour: scene.colours.text });
  const large = style(narrow ? 13 : 18);
  const small = style(narrow ? 11 : 14);
  let written = 0;
  for (const island of islands) {
    if (island.entries.length < 2 || written >= (narrow ? 8 : 20)) break;
    if (!island.entries.some((e) => entryShown(scene, e))) continue;
    const [x, y, w, h] = island.box;
    const from = screenPoint(scene, { x, y });
    const to = screenPoint(scene, { x: x + w, y: y + h });
    if (to.x < 0 || from.x > width || to.y < 0 || from.y > height) continue;
    // Whether a box on the screen leaves the view or lies on another island's land.
    const blocked = ([left, top, boxWidth, boxHeight]: Box): boolean => {
      if (top < 0 || top + boxHeight > height - scene.coveredBelow) return true;
      const sea: Box = [
        (left - width / 2) / camera.k + camera.x,
        (top - height / 2) / camera.k + camera.y,
        boxWidth / camera.k,
        boxHeight / camera.k,
      ];
      return islands.some(
        (other) =>
          other !== island &&
          overlap(sea, other.box) &&
          other.entries.some((e) => reaches(places[e]!.x, places[e]!.y, sizes[e]! + LAND_MARGIN, sea)),
      );
    };
    const fits = [
      { text: island.name, look: large },
      { text: island.first, look: small },
    ].some(({ text, look }) => {
      if (labels.widthOf(text, look) > (to.x - from.x) * MUCH_WIDER) return false;
      const middle = (from.x + to.x) / 2;
      const off = look.size * 0.65 + 4;
      const options = { inside: true, blocked };
      const done = labels.write(text, middle, from.y - off, look, options) || labels.write(text, middle, to.y + off, look, options);
      if (done && text !== island.name) carried.add(island.entries[0]!);
      return done;
    });
    if (fits) written += 1;
  }
  return carried;
}

/** Names: the chosen thing, then the islands, then entries and items, as long as there is room. */
function drawNames(ctx: CanvasRenderingContext2D, scene: Scene): void {
  const { model, places, dots, nameOrder } = scene.geometry;
  const { colours, fonts, light, chosen, camera } = scene;
  const k = camera.k;
  const narrow = scene.width < 500;
  const labels = new Labels(ctx, scene);
  const chosenEntry = chosen && "entry" in chosen ? chosen.entry : null;

  if (chosen && shown(scene, chosen)) {
    const { p, r } = targetCircle(scene, chosen, 0);
    const text = "entry" in chosen ? model.entries[chosen.entry]!.name : model.items[chosen.item]!.title;
    const style = { size: 15, weight: 700, family: fonts.ui, colour: colours.text };
    const write = (y: number, always = false): boolean => labels.write(cutText(text, 42), p.x, y, style, { always, inside: true });
    // Under it, or above where a button lies there; it is written whatever is in the way.
    if (!write(p.y + r + 19) && !write(p.y - r - 19)) write(p.y + r + 19, true);
  }

  const carried = k < 1.1 && !light ? drawIslandNames(labels, scene) : new Set<number>();

  const named = (e: number): boolean => e !== chosenEntry && entryShown(scene, e) && (!light || light.entries.has(e));
  const visible: number[] = [];
  const most = k < 0.27 ? 9 : 80;
  for (const e of nameOrder) {
    if (visible.length >= most) break;
    if (named(e) && !offScreen(scene, screenPoint(scene, places[e]!), 0)) visible.push(e);
  }
  for (const e of visible) {
    const p = screenPoint(scene, places[e]!);
    labels.keepClear(p.x, p.y, entryRadius(scene, e) * 0.6);
  }
  for (const e of visible) {
    if (carried.has(e)) continue;
    const p = screenPoint(scene, places[e]!);
    const r = entryRadius(scene, e);
    const name = cutText(model.entries[e]!.name, 32);
    const style = { size: narrow ? 12 : light ? 14 : 13, weight: 600, family: fonts.ui, colour: colours.text };
    // Under the shape, else above it, else beside it; a name with no room is left to the panel.
    const inside = { inside: true };
    if (labels.write(name, p.x, p.y + r + 12, style, inside)) continue;
    if (labels.write(name, p.x, p.y - r - 11, style, inside)) continue;
    labels.write(name, p.x + r + 5, p.y, { ...style, align: "left" });
  }

  // Items: the chosen ones at any zoom, the others once close enough for their titles.
  const titles = new Set([...(light?.titled ?? [])].filter((item) => shown(scene, { item })));
  if (k > (light ? 1.9 : 3)) {
    for (let i = 0; i < dots.length && titles.size < 60; i++) {
      if (!shown(scene, { item: i }) || (light && !light.items.has(i))) continue;
      if (!offScreen(scene, screenPoint(scene, dots[i]!), 0)) titles.add(i);
    }
  }
  for (const i of titles) {
    if (chosen && "item" in chosen && chosen.item === i) continue;
    const p = screenPoint(scene, dots[i]!);
    labels.write(cutText(model.items[i]!.title, k > 3 ? 46 : 30), p.x + dotRadius(k) * 1.6 + 5, p.y, {
      size: 13,
      weight: 400,
      family: fonts.ui,
      colour: colours.muted,
      align: "left",
    });
  }
}

export function drawMap(ctx: CanvasRenderingContext2D, scene: Scene): void {
  ctx.setTransform(scene.pixelRatio, 0, 0, scene.pixelRatio, 0, 0);
  ctx.fillStyle = scene.colours.sea;
  ctx.fillRect(0, 0, scene.width, scene.height);
  drawLand(ctx, scene);
  drawLines(ctx, scene);
  drawDots(ctx, scene);
  drawEntries(ctx, scene);
  drawRings(ctx, scene);
  drawNames(ctx, scene);
}

/**
 * How far to zoom and where to set the middle of the map so that it fills the free part of the
 * view and none of its land lies under a button. `free` and `buttons` are screen pixels.
 */
export function fitMap(
  geometry: Geometry,
  free: Box,
  buttons: Box[],
  maxZoom: number,
): { k: number; x: number; y: number; atX: number; atY: number } {
  const { places, sizes, islands } = geometry;
  let [x0, y0, x1, y1] = [Infinity, Infinity, -Infinity, -Infinity];
  for (const { box } of islands) {
    x0 = Math.min(x0, box[0]);
    y0 = Math.min(y0, box[1]);
    x1 = Math.max(x1, box[0] + box[2]);
    y1 = Math.max(y1, box[1] + box[3]);
  }
  const [x, y] = [(x0 + x1) / 2, (y0 + y1) / 2];
  const [left, top, width, height] = free;
  const full = Math.max(0.01, Math.min(maxZoom, width / (x1 - x0 || 1), height / (y1 - y0 || 1)));
  const centre = { atX: left + width / 2, atY: top + height / 2 };
  // A little smaller, or moved within the room that leaves, until no button is in the way.
  for (let k = full; k > full * 0.6; k *= 0.97) {
    const spareX = (width - (x1 - x0) * k) / 2;
    const spareY = (height - (y1 - y0) * k) / 2;
    for (const down of [0, -0.25, -0.5, -0.75, -1]) {
      for (const along of [0, -1, 1]) {
        const atX = centre.atX + along * spareX;
        const atY = centre.atY + down * spareY;
        const hidden = places.some((p, e) =>
          buttons.some((b) => reaches(atX + (p.x - x) * k, atY + (p.y - y) * k, (sizes[e]! + LAND_MARGIN) * k, b)),
        );
        if (!hidden) return { k, x, y, atX, atY };
      }
    }
  }
  return { k: full, x, y, ...centre };
}

/** What is at a point of the screen: an entry first, then an item's dot once close enough. */
export function hitTest(scene: Scene, x: number, y: number, touch = false): Target | null {
  const { places, dots, homes } = scene.geometry;
  const { light, camera } = scene;
  let best: Target | null = null;
  let distance = touch ? 24 : 12;
  for (let e = 0; e < places.length; e++) {
    if (!entryShown(scene, e) || (light && !light.entries.has(e) && camera.k <= 0.9)) continue;
    const p = screenPoint(scene, places[e]!);
    const d = Math.hypot(p.x - x, p.y - y) - entryRadius(scene, e);
    if (d < distance) {
      distance = d;
      best = { entry: e };
    }
  }
  if (best && distance <= 2) return best;
  if (camera.k <= 0.8 && !light) return best;
  const reach = touch ? 18 : 9;
  for (let i = 0; i < dots.length; i++) {
    if (!entryShown(scene, homes[i]!) || (light && !light.items.has(i) && camera.k <= 2)) continue;
    const p = screenPoint(scene, dots[i]!);
    const d = Math.hypot(p.x - x, p.y - y);
    if (d < Math.min(distance, reach)) {
      distance = d;
      best = { item: i };
    }
  }
  return best;
}
