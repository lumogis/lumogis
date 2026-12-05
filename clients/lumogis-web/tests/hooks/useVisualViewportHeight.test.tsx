// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useVisualViewportHeight } from "../../src/hooks/useVisualViewportHeight";

class FakeViewport extends EventTarget {
  height = 500;
  offsetTop = 0;
  scale = 1;
}

let vv: FakeViewport;
let frames: Array<() => void>;
let scrollTo: ReturnType<typeof vi.fn>;
const root = document.documentElement;

function flush(): void {
  const run = frames;
  frames = [];
  run.forEach((f) => f());
}

function setup(coarse: boolean, withViewport = true): void {
  vv = new FakeViewport();
  frames = [];
  scrollTo = vi.fn();
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: coarse && q.includes("coarse"), addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal("requestAnimationFrame", (cb: () => void) => frames.push(cb));
  vi.stubGlobal("cancelAnimationFrame", () => {});
  Object.defineProperty(window, "visualViewport", { value: withViewport ? vv : undefined, configurable: true });
  Object.defineProperty(window, "scrollTo", { value: scrollTo, configurable: true });
  Object.defineProperty(window, "scrollY", { value: 0, configurable: true });
}

beforeEach(() => setup(true));
afterEach(() => {
  vi.unstubAllGlobals();
  root.style.removeProperty("--lumogis-app-h");
  root.style.removeProperty("--lumogis-app-top");
});

describe("useVisualViewportHeight", () => {
  it("sets --lumogis-app-h on a coarse pointer and follows the viewport", () => {
    renderHook(() => useVisualViewportHeight());
    expect(root.style.getPropertyValue("--lumogis-app-h")).toBe("500px");
    vv.height = 300;
    vv.dispatchEvent(new Event("resize"));
    flush();
    expect(root.style.getPropertyValue("--lumogis-app-h")).toBe("300px");
  });

  it("follows offsetTop", () => {
    renderHook(() => useVisualViewportHeight());
    vv.offsetTop = 120;
    vv.dispatchEvent(new Event("scroll"));
    flush();
    expect(root.style.getPropertyValue("--lumogis-app-top")).toBe("120px");
    vv.offsetTop = 0;
    vv.dispatchEvent(new Event("scroll"));
    flush();
    expect(root.style.getPropertyValue("--lumogis-app-top")).toBe("0px");
  });

  it("resets the window scroll only when scrollY is not 0", () => {
    renderHook(() => useVisualViewportHeight());
    Object.defineProperty(window, "scrollY", { value: 40, configurable: true });
    vv.dispatchEvent(new Event("resize"));
    flush();
    expect(scrollTo).toHaveBeenCalledWith(0, 0);
    scrollTo.mockClear();
    Object.defineProperty(window, "scrollY", { value: 0, configurable: true });
    vv.offsetTop = 120;
    vv.dispatchEvent(new Event("scroll"));
    flush();
    expect(scrollTo).not.toHaveBeenCalled();
  });

  it("coalesces to one write per frame and skips unchanged values", () => {
    renderHook(() => useVisualViewportHeight());
    const set = vi.spyOn(root.style, "setProperty");
    vv.height = 300.2;
    for (let i = 0; i < 5; i += 1) vv.dispatchEvent(new Event("resize"));
    expect(frames).toHaveLength(1);
    flush();
    expect(set.mock.calls.filter(([n]) => n === "--lumogis-app-h")).toEqual([["--lumogis-app-h", "300px"]]);
    vv.height = 300.4;
    vv.dispatchEvent(new Event("resize"));
    flush();
    expect(set.mock.calls.filter(([n]) => n === "--lumogis-app-h")).toHaveLength(1);
  });

  it("ignores pinch zoom", () => {
    renderHook(() => useVisualViewportHeight());
    expect(root.style.getPropertyValue("--lumogis-app-h")).toBe("500px");
    vv.scale = 2;
    vv.height = 250;
    vv.offsetTop = 100;
    Object.defineProperty(window, "scrollY", { value: 50, configurable: true });
    vv.dispatchEvent(new Event("resize"));
    vv.dispatchEvent(new Event("scroll"));
    flush();
    expect(root.style.getPropertyValue("--lumogis-app-h")).toBe("500px");
    expect(root.style.getPropertyValue("--lumogis-app-top")).toBe("0px");
    expect(scrollTo).not.toHaveBeenCalled();
  });

  it("is inert on a fine pointer and without visualViewport", () => {
    setup(false);
    renderHook(() => useVisualViewportHeight());
    expect(root.style.getPropertyValue("--lumogis-app-h")).toBe("");
    setup(true, false);
    renderHook(() => useVisualViewportHeight());
    expect(root.style.getPropertyValue("--lumogis-app-h")).toBe("");
  });

  it("cleans up on unmount", () => {
    const { unmount } = renderHook(() => useVisualViewportHeight());
    unmount();
    expect(root.style.getPropertyValue("--lumogis-app-h")).toBe("");
    vv.height = 100;
    vv.dispatchEvent(new Event("resize"));
    flush();
    expect(root.style.getPropertyValue("--lumogis-app-h")).toBe("");
  });
});
