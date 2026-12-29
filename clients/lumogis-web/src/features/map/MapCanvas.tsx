// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The canvas: its size, the camera, pointer, wheel, pinch and keys, and smooth flight to
// what was chosen. A frame is drawn only when something changed; there is no running loop.
// What can be done here can also be done in the panel, the search and the list.

import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";

import type { EntityKind } from "../../api/search";
import { drawMap, fitMap, hitTest, screenPoint, type Box, type Camera, type Geometry, type MapColours, type Scene, type Target } from "./mapDraw";
import type { Point } from "./mapLayout";
import type { Highlight } from "./mapModel";

export interface MapCanvasHandle {
  zoomBy(factor: number): void;
  showAll(): void;
}

export interface MapCanvasProps {
  geometry: Geometry;
  light: Highlight | null;
  chosen: Target | null;
  hiddenKinds: ReadonlySet<EntityKind>;
  /** Changes when the choice does: the camera then flies to it. */
  choiceKey: string;
  /** Changes when entries were moved: the camera then frames the map again. */
  arrangement: number;
  /** Pixels of the canvas hidden under a panel at its foot. */
  coveredBelow: () => number;
  /** The buttons lying on the canvas, in its pixels. */
  controls: () => Box[];
  /** Changes when the panel or the buttons move: names then make way again. */
  layoutKey: string;
  onChoose: (target: Target | null) => void;
  /** Enter on the canvas. */
  onOpenPanel: () => void;
  /** The browser cannot draw on a canvas. */
  onUnavailable: () => void;
}

const FLIGHT_MS = 650;
const MAX_ZOOM = 7;
const KEY_HELP =
  "Map. Arrow keys move to the next entry in that direction, Enter opens its details, plus and minus zoom, zero shows everything, Escape goes back to the whole map. The List button shows the same entries as text.";

function readStyle(element: HTMLElement): { colours: MapColours; fonts: Scene["fonts"] } {
  const style = getComputedStyle(element);
  const v = (name: string): string => style.getPropertyValue(name).trim();
  return {
    colours: {
      sea: v("--lumogis-bg"),
      land: v("--lumogis-map-land"),
      coast: v("--lumogis-map-coast"),
      text: v("--lumogis-fg"),
      muted: v("--lumogis-fg-muted"),
      link: v("--lumogis-accent"),
      linkInk: v("--lumogis-accent-ink"),
      kinds: {
        person: v("--lumogis-map-person"),
        org: v("--lumogis-map-org"),
        project: v("--lumogis-map-project"),
        concept: v("--lumogis-map-concept"),
        other: v("--lumogis-map-other"),
      },
    },
    fonts: { ui: v("--lumogis-font-ui") || "sans-serif", display: v("--lumogis-font-display") || "sans-serif" },
  };
}

const reducedMotion = (): boolean => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches === true;

export const MapCanvas = forwardRef<MapCanvasHandle, MapCanvasProps>(function MapCanvas(props, handle) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [tip, setTip] = useState<{ text: string; x: number; y: number } | null>(null);
  // The drawing reads the latest props and camera from refs, so it is set up once.
  const propsRef = useRef(props);
  propsRef.current = props;
  const state = useRef({
    camera: { x: 0, y: 0, k: 0.5 } as Camera,
    flight: null as null | { from: Camera; to: Camera; start: number },
    width: 0,
    height: 0,
    frame: 0,
    alive: true,
    style: null as ReturnType<typeof readStyle> | null,
    hover: null as Target | null,
    /** Set by a tap on the sea: clear the choice without moving. */
    stay: false,
    framed: { choice: null as string | null, arrangement: -1 },
  });

  const scene = useCallback((): Scene | null => {
    const s = state.current;
    const p = propsRef.current;
    if (!s.style || !s.width) return null;
    return {
      geometry: p.geometry,
      camera: s.camera,
      width: s.width,
      height: s.height,
      coveredBelow: p.coveredBelow(),
      controls: p.controls(),
      pixelRatio: Math.min(2, window.devicePixelRatio || 1),
      colours: s.style.colours,
      fonts: s.style.fonts,
      light: p.light,
      chosen: p.chosen,
      hover: s.hover,
      hiddenKinds: p.hiddenKinds,
    };
  }, []);

  const redraw = useCallback((): void => {
    const s = state.current;
    if (s.frame || !s.alive) return;
    s.frame = requestAnimationFrame(() => {
      s.frame = 0;
      if (s.flight) {
        const { from, to, start } = s.flight;
        const t = Math.min(1, (performance.now() - start) / FLIGHT_MS);
        const eased = t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
        s.camera = {
          x: from.x + (to.x - from.x) * eased,
          y: from.y + (to.y - from.y) * eased,
          k: Math.exp(Math.log(from.k) + (Math.log(to.k) - Math.log(from.k)) * eased),
        };
        if (t >= 1) s.flight = null;
      }
      const ctx = canvasRef.current?.getContext("2d");
      const current = scene();
      if (ctx && current) drawMap(ctx, current);
      if (s.flight) redraw();
    });
  }, [scene]);

  /** The part of the canvas that neither the panel nor the row of buttons at the top covers. */
  const freeArea = useCallback((pad: number): { free: Box; buttons: Box[] } => {
    const s = state.current;
    const controls = propsRef.current.controls();
    const inTopRow = ([, y]: Box): boolean => y < 24;
    const top = Math.max(0, ...controls.filter(inTopRow).map(([, y, , h]) => y + h));
    const bottom = s.height - propsRef.current.coveredBelow();
    return {
      free: [pad, top + pad, s.width - pad * 2, Math.max(80, bottom - top - pad * 2)],
      buttons: controls.filter((box) => !inTopRow(box)),
    };
  }, []);

  /** Move the camera so that the map's point (x, y) comes to the screen's (atX, atY). */
  const moveTo = useCallback(
    ({ x, y, k, atX, atY }: { x: number; y: number; k: number; atX: number; atY: number }, animate: boolean): void => {
      const s = state.current;
      const to = { x: x - (atX - s.width / 2) / k, y: y - (atY - s.height / 2) / k, k };
      if (!animate || reducedMotion()) {
        s.camera = to;
        s.flight = null;
      } else s.flight = { from: s.camera, to, start: performance.now() };
      redraw();
    },
    [redraw],
  );

  /** Bring these points into the free part of the canvas. */
  const frameBox = useCallback(
    (points: Point[], maxZoom: number, pad: number, animate: boolean): void => {
      if (!points.length || !state.current.width) return;
      let [x0, x1, y0, y1] = [Infinity, -Infinity, Infinity, -Infinity];
      for (const p of points) {
        x0 = Math.min(x0, p.x);
        x1 = Math.max(x1, p.x);
        y0 = Math.min(y0, p.y);
        y1 = Math.max(y1, p.y);
      }
      const { free, buttons } = freeArea(pad);
      const [left, top, , height] = free;
      // Short of the buttons at the right edge, with room for a shape's half.
      const atRight = buttons.filter(([x, , w]) => x + w > state.current.width - 16).map(([x]) => x - 32);
      const width = Math.min(left + free[2], ...atRight) - left;
      const k = Math.max(0.01, Math.min(maxZoom, width / (x1 - x0 || 1), height / (y1 - y0 || 1)));
      moveTo({ x: (x0 + x1) / 2, y: (y0 + y1) / 2, k, atX: left + width / 2, atY: top + height / 2 }, animate);
    },
    [freeArea, moveTo],
  );

  const showAll = useCallback(
    (animate = true): void => {
      const { geometry } = propsRef.current;
      if (!geometry.places.length || !state.current.width) return;
      const { free, buttons } = freeArea(state.current.width < 640 ? 8 : 16);
      moveTo(fitMap(geometry, free, buttons, 2), animate);
    },
    [freeArea, moveTo],
  );

  const showChoice = useCallback(
    (animate: boolean): void => {
      const { chosen, light, geometry } = propsRef.current;
      if (!light) return showAll(animate);
      const points: Point[] = [];
      if (chosen && "entry" in chosen) {
        points.push(geometry.places[chosen.entry]!);
        for (const line of light.lines.slice(0, 8)) if ("entry" in line.to) points.push(geometry.places[line.to.entry]!);
      } else {
        light.entries.forEach((e) => points.push(geometry.places[e]!));
        light.items.forEach((i) => points.push(geometry.dots[i]!));
      }
      const narrow = state.current.width < 640;
      frameBox(points, chosen && "entry" in chosen ? 1.7 : 2.2, narrow ? 40 : 90, animate);
    },
    [frameBox, showAll],
  );

  const zoomAt = useCallback(
    (x: number, y: number, factor: number): void => {
      const s = state.current;
      s.flight = null;
      const { places } = propsRef.current.geometry;
      // A very large map may need to go further out than a small one.
      const floor = Math.min(0.12, 60 / Math.max(1, Math.sqrt(places.length) * 90));
      const k = Math.max(floor, Math.min(MAX_ZOOM, s.camera.k * factor));
      s.camera = {
        x: s.camera.x + (x - s.width / 2) * (1 / s.camera.k - 1 / k),
        y: s.camera.y + (y - s.height / 2) * (1 / s.camera.k - 1 / k),
        k,
      };
      redraw();
    },
    [redraw],
  );

  useImperativeHandle(
    handle,
    () => ({
      zoomBy(factor) {
        const s = state.current;
        const current = scene();
        const { chosen, geometry } = propsRef.current;
        // Zoom around the chosen entry while it is on screen, else around the middle.
        let at = { x: s.width / 2, y: s.height / 2 };
        if (current && chosen && "entry" in chosen) {
          const p = screenPoint(current, geometry.places[chosen.entry]!);
          if (p.x > 0 && p.y > 0 && p.x < s.width && p.y < s.height) at = p;
        }
        zoomAt(at.x, at.y, factor);
      },
      showAll: () => showAll(),
    }),
    [scene, showAll, zoomAt],
  );

  // Set up once: size, theme, fonts and the wheel.
  useEffect(() => {
    const canvas = canvasRef.current!;
    const s = state.current;
    s.alive = true;
    if (!canvas.getContext("2d")) {
      propsRef.current.onUnavailable();
      return;
    }
    const restyle = (): void => {
      s.style = readStyle(canvas);
      redraw();
    };
    const resize = (): void => {
      const { width, height } = canvas.getBoundingClientRect();
      if (!width || !height) return;
      const first = !s.width;
      const ratio = Math.min(2, window.devicePixelRatio || 1);
      s.width = width;
      s.height = height;
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
      if (first) {
        s.framed = { choice: propsRef.current.choiceKey, arrangement: propsRef.current.arrangement };
        showChoice(false);
      }
      redraw();
    };
    restyle();
    resize();
    const sizes = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(resize);
    sizes?.observe(canvas);
    const theme = new MutationObserver(restyle);
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    const dark = window.matchMedia?.("(prefers-color-scheme: dark)");
    dark?.addEventListener?.("change", restyle);
    void document.fonts?.ready.then(redraw);
    const wheel = (e: WheelEvent): void => {
      e.preventDefault();
      setTip(null);
      const box = canvas.getBoundingClientRect();
      const delta = Math.max(-60, Math.min(60, e.deltaY * (e.deltaMode ? 20 : 1)));
      zoomAt(e.clientX - box.left, e.clientY - box.top, Math.exp(-delta * 0.006));
    };
    canvas.addEventListener("wheel", wheel, { passive: false });
    return () => {
      s.alive = false;
      cancelAnimationFrame(s.frame);
      s.frame = 0;
      s.width = 0;
      sizes?.disconnect();
      theme.disconnect();
      dark?.removeEventListener?.("change", restyle);
      canvas.removeEventListener("wheel", wheel);
    };
  }, [redraw, showChoice, zoomAt]);

  // Fly to a new choice or arrangement; any other change only needs a new frame.
  useEffect(() => {
    const s = state.current;
    const { choiceKey, arrangement } = propsRef.current;
    if (s.width && (s.framed.choice !== choiceKey || s.framed.arrangement !== arrangement)) {
      const moved = s.framed.arrangement !== arrangement;
      s.framed = { choice: choiceKey, arrangement };
      if (s.stay && !moved) s.stay = false;
      else showChoice(true);
    }
    s.hover = null;
    redraw();
  }, [props.geometry, props.light, props.chosen, props.hiddenKinds, props.choiceKey, props.arrangement, redraw, showChoice]);

  useEffect(() => redraw(), [props.layoutKey, redraw]);

  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const moved = useRef(0);
  const pinch = useRef<{ distance: number; x: number; y: number } | null>(null);
  const at = (e: React.PointerEvent): { x: number; y: number } => {
    const box = canvasRef.current!.getBoundingClientRect();
    return { x: e.clientX - box.left, y: e.clientY - box.top };
  };

  const hoverAt = (x: number, y: number): void => {
    const s = state.current;
    const current = scene();
    const found = current ? hitTest(current, x, y) : null;
    if (JSON.stringify(found) !== JSON.stringify(s.hover)) {
      s.hover = found;
      redraw();
    }
    if (!found) return setTip(null);
    const { model } = propsRef.current.geometry;
    let text: string;
    if ("entry" in found) {
      const n = model.itemsOfEntry[found.entry]!.length;
      text = `${model.entries[found.entry]!.name}: in ${n} ${n === 1 ? "item" : "items"}`;
    } else text = `${model.items[found.item]!.title} (${model.items[found.item]!.kind})`;
    setTip({ text, x: Math.min(x + 14, s.width - 250), y: Math.min(y + 16, s.height - 60) });
  };

  const onPointerMove = (e: React.PointerEvent): void => {
    const now = at(e);
    // The button came up where we were not told, as after a menu.
    if (e.pointerType === "mouse" && e.buttons === 0 && pointers.current.delete(e.pointerId)) pinch.current = null;
    const was = pointers.current.get(e.pointerId);
    if (!was) {
      if (e.pointerType === "mouse") hoverAt(now.x, now.y);
      return;
    }
    const s = state.current;
    pointers.current.set(e.pointerId, now);
    moved.current += Math.hypot(now.x - was.x, now.y - was.y);
    if (pointers.current.size === 2) {
      const [a, b] = [...pointers.current.values()] as [Point, Point];
      const next = { distance: Math.hypot(a.x - b.x, a.y - b.y), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      const last = pinch.current;
      if (last?.distance) {
        s.camera = { ...s.camera, x: s.camera.x - (next.x - last.x) / s.camera.k, y: s.camera.y - (next.y - last.y) / s.camera.k };
        zoomAt(next.x, next.y, next.distance / last.distance);
      }
      pinch.current = next;
    } else if (moved.current > 5) {
      s.camera = { ...s.camera, x: s.camera.x - (now.x - was.x) / s.camera.k, y: s.camera.y - (now.y - was.y) / s.camera.k };
      redraw();
    }
  };

  const onPointerEnd = (e: React.PointerEvent): void => {
    const only = pointers.current.size === 1;
    if (!pointers.current.delete(e.pointerId)) return;
    pinch.current = null;
    if (e.type !== "pointerup" || !only || moved.current > 6) return;
    const current = scene();
    if (!current) return;
    const { x, y } = at(e);
    const found = hitTest(current, x, y, e.pointerType === "touch");
    if (found) propsRef.current.onChoose(found);
    else if (propsRef.current.chosen || propsRef.current.light) {
      state.current.stay = true;
      propsRef.current.onChoose(null);
    }
  };

  /** The nearest entry from the chosen one in the arrow's direction. */
  const step = (dx: number, dy: number): void => {
    const { chosen, geometry, hiddenKinds, onChoose } = propsRef.current;
    const { places, model } = geometry;
    if (!chosen) return onChoose({ entry: 0 });
    const from = "entry" in chosen ? places[chosen.entry]! : geometry.dots[chosen.item]!;
    let best: number | null = null;
    let bestScore = Infinity;
    places.forEach((p, e) => {
      if (("entry" in chosen && e === chosen.entry) || hiddenKinds.has(model.entries[e]!.kind)) return;
      const along = (p.x - from.x) * dx + (p.y - from.y) * dy;
      const side = Math.abs((p.x - from.x) * dy) + Math.abs((p.y - from.y) * dx);
      if (along > 0 && side < along * 1.4 && along + side * 1.6 < bestScore) {
        bestScore = along + side * 1.6;
        best = e;
      }
    });
    if (best !== null) onChoose({ entry: best });
  };

  const onKeyDown = (e: React.KeyboardEvent): void => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const s = state.current;
    const arrows: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    const arrow = arrows[e.key];
    if (arrow) step(...arrow);
    else if (e.key === "+" || e.key === "=") zoomAt(s.width / 2, s.height / 2, 1.4);
    else if (e.key === "-") zoomAt(s.width / 2, s.height / 2, 0.7);
    else if (e.key === "0") showAll();
    else if (e.key === "Escape") propsRef.current.onChoose(null);
    else if (e.key === "Enter") propsRef.current.onOpenPanel();
    else return;
    e.preventDefault();
  };

  return (
    <>
      <canvas
        ref={canvasRef}
        data-testid="map-canvas"
        tabIndex={0}
        role="application"
        aria-label={KEY_HELP}
        className={`absolute inset-0 block size-full touch-none select-none focus-visible:-outline-offset-4 ${tip ? "cursor-pointer" : "cursor-grab"}`}
        onPointerDown={(e) => {
          // Only the main button, a finger or a pen.
          if (e.button !== 0) return;
          e.currentTarget.setPointerCapture?.(e.pointerId);
          pointers.current.set(e.pointerId, at(e));
          if (pointers.current.size === 1) moved.current = 0;
          state.current.flight = null;
          setTip(null);
        }}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerEnd}
        onPointerCancel={onPointerEnd}
        onPointerLeave={() => {
          state.current.hover = null;
          setTip(null);
          redraw();
        }}
        onKeyDown={onKeyDown}
      />
      {tip && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute z-10 max-w-60 rounded-md bg-foreground px-2 py-1 text-xs break-words text-background"
          ref={(element) => {
            // Positioned here: the place is only known while the pointer moves.
            if (!element) return;
            element.style.left = `${Math.max(4, tip.x)}px`;
            element.style.top = `${Math.max(4, tip.y)}px`;
          }}
        >
          {tip.text}
        </div>
      )}
    </>
  );
});
