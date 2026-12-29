// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The canvas's pointer and framing, on a stand-in canvas: jsdom draws nothing itself.

import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { MapCanvas } from "../../../src/features/map/MapCanvas";
import { buildGeometry, type Box } from "../../../src/features/map/mapDraw";
import { highlightFor } from "../../../src/features/map/mapModel";
import { model } from "./mapFixtures";

const of = model(["a", "b"], [["a", "b"]]);
const geometry = buildGeometry(of, [{ x: 0, y: 0 }, { x: 600, y: 0 }]);

/** Where the ring around the chosen entry was drawn, one per frame. */
let rings: number[] = [];

/** jsdom has no PointerEvent, so `button` and `buttons` would be lost. */
class Pointer extends MouseEvent {
  pointerId: number;
  pointerType: string;
  constructor(type: string, init: PointerEventInit = {}) {
    super(type, init);
    this.pointerId = init.pointerId ?? 1;
    this.pointerType = init.pointerType ?? "mouse";
  }
}

beforeEach(() => {
  rings = [];
  let arc = 0;
  const state: Record<string, unknown> = {
    measureText: () => ({ width: 10 }),
    arc: (x: number) => (arc = x),
    stroke: () => state.lineWidth === 3 && rings.push(arc),
  };
  const ctx = new Proxy(state, {
    get: (target, key) => target[key as string] ?? vi.fn(),
    set: (target, key, value) => ((target[key as string] = value), true),
  });
  vi.stubGlobal("PointerEvent", Pointer);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
  vi.spyOn(HTMLCanvasElement.prototype, "getBoundingClientRect").mockReturnValue({ left: 0, top: 0, width: 390, height: 600 } as DOMRect);
});

afterEach(() => vi.unstubAllGlobals());

function open(chosen: number, controls: Box[] = []) {
  const onChoose = vi.fn();
  render(
    <MapCanvas
      geometry={geometry}
      light={highlightFor(of, { type: "entry", id: of.entries[chosen]!.id })}
      chosen={{ entry: chosen }}
      hiddenKinds={new Set()}
      choiceKey="entry"
      arrangement={0}
      coveredBelow={() => 0}
      controls={() => controls}
      layoutKey=""
      onChoose={onChoose}
      onOpenPanel={() => undefined}
      onUnavailable={() => undefined}
    />,
  );
  return { canvas: screen.getByTestId("map-canvas"), onChoose };
}

/** A corner of the sea: a tap there clears the choice. */
const SEA = { clientX: 5, clientY: 5 };

describe("MapCanvas", () => {
  it("takes a tap of the main button on the sea as clearing the choice", () => {
    const { canvas, onChoose } = open(0);
    fireEvent.pointerDown(canvas, { ...SEA, button: 0, buttons: 1 });
    fireEvent.pointerUp(canvas, { ...SEA, button: 0 });
    expect(onChoose).toHaveBeenCalledWith(null);
  });

  it("ignores the other mouse buttons", () => {
    const { canvas, onChoose } = open(0);
    fireEvent.pointerDown(canvas, { ...SEA, button: 2, buttons: 2 });
    fireEvent.pointerUp(canvas, { ...SEA, button: 2 });
    expect(onChoose).not.toHaveBeenCalled();
  });

  it("lets go of a mouse whose button came up elsewhere", () => {
    const { canvas, onChoose } = open(0);
    fireEvent.pointerDown(canvas, { ...SEA, button: 0, buttons: 1 });
    fireEvent.pointerMove(canvas, { ...SEA, buttons: 0 });
    fireEvent.pointerUp(canvas, { ...SEA, button: 0 });
    expect(onChoose).not.toHaveBeenCalled();
  });

  it("flies to a chosen entry clear of the zoom buttons", async () => {
    const zoom: Box = [338, 400, 44, 44];
    open(1, [zoom]);
    await vi.waitFor(() => expect(rings.length).toBeGreaterThan(0));
    // The entry's shape is up to 26 across the middle: all of it left of the buttons.
    expect(rings.at(-1)!).toBeLessThanOrEqual(zoom[0] - 16);
  });
});
