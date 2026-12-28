// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { act, fireEvent, render, screen } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useStickToBottom } from "../../../src/features/chat/useStickToBottom";

// LUM-1047 fix pass: each fake observer records its targets, and `resizeOf(el)` fires only the
// observers that watch `el`, as a real ResizeObserver does. Firing every callback on any resize
// would let the container test pass without the container being observed.
let observers: Array<{ cb: () => void; targets: Element[] }> = [];

class FakeResizeObserver {
  private entry: { cb: () => void; targets: Element[] };
  constructor(cb: () => void) {
    this.entry = { cb, targets: [] };
    observers.push(this.entry);
  }
  observe(target: Element): void {
    this.entry.targets.push(target);
  }
  unobserve(): void {}
  disconnect(): void {}
}

let scrollHeight = 1000;
let clientHeight = 400;

function Harness() {
  const scrollRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const { atBottom, jumpToLatest, detach } = useStickToBottom(scrollRef, contentRef);
  return (
    <div>
      <button onClick={detach}>Detach now</button>
      <div ref={scrollRef} data-testid="scroll" tabIndex={0}>
        <div ref={contentRef}>content</div>
      </div>
      {!atBottom ? <button onClick={jumpToLatest}>Jump to latest</button> : null}
    </div>
  );
}

function resizeOf(el: Element): void {
  act(() => {
    for (const o of observers) if (o.targets.includes(el)) o.cb();
  });
}

/** The content grew (the transcript's inner element resized). */
function grow(): void {
  resizeOf(screen.getByTestId("scroll").firstElementChild!);
}

describe("useStickToBottom", () => {
  beforeEach(() => {
    observers = [];
    scrollHeight = 1000;
    clientHeight = 400;
    vi.stubGlobal("ResizeObserver", FakeResizeObserver);
    let top = 0;
    Object.defineProperty(HTMLElement.prototype, "scrollHeight", { configurable: true, get: () => scrollHeight });
    Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => clientHeight });
    Object.defineProperty(HTMLElement.prototype, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (v: number) => {
        top = v;
      },
    });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    // @ts-expect-error remove the stubs
    delete HTMLElement.prototype.scrollHeight;
    // @ts-expect-error remove the stubs
    delete HTMLElement.prototype.clientHeight;
    // @ts-expect-error remove the stubs
    delete HTMLElement.prototype.scrollTop;
  });

  it("follows content growth while at the bottom", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    grow();
    expect(el.scrollTop).toBe(1000);
    scrollHeight = 1500;
    grow();
    expect(el.scrollTop).toBe(1500);
    expect(screen.queryByText("Jump to latest")).toBeNull();
  });

  it("a wheel-up detaches, shows Jump to latest, and growth no longer scrolls", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    grow();
    fireEvent.wheel(el, { deltaY: -50 });
    expect(screen.getByText("Jump to latest")).toBeInTheDocument();
    el.scrollTop = 300;
    scrollHeight = 1600;
    grow();
    expect(el.scrollTop).toBe(300);
  });

  it("W13 detach() stops following: growth and an upward clamp do not re-pin; reaching the bottom does", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    grow();
    fireEvent.click(screen.getByText("Detach now"));
    expect(screen.getByText("Jump to latest")).toBeInTheDocument();
    el.scrollTop = 200; // the page scrolled to an older message
    scrollHeight = 1600;
    grow();
    expect(el.scrollTop).toBe(200);
    fireEvent.scroll(el); // an upward move with no reader input must not re-pin either
    expect(el.scrollTop).toBe(200);
    expect(screen.getByText("Jump to latest")).toBeInTheDocument();
    el.scrollTop = 1600 - 400 - 20; // within 80 px of the bottom: intended re-attach
    fireEvent.scroll(el);
    expect(screen.queryByText("Jump to latest")).toBeNull();
  });

  it("PageUp / ArrowUp / Home detach; other keys and wheel-down do not", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    fireEvent.wheel(el, { deltaY: 40 });
    fireEvent.keyDown(el, { key: "a" });
    expect(screen.queryByText("Jump to latest")).toBeNull();
    for (const key of ["PageUp", "ArrowUp", "Home"]) {
      fireEvent.keyDown(el, { key });
      expect(screen.getByText("Jump to latest")).toBeInTheDocument();
      fireEvent.click(screen.getByText("Jump to latest"));
      expect(screen.queryByText("Jump to latest")).toBeNull();
    }
  });

  // LUM-1047 fix pass 2 (G1c): a touch detaches only when one finger moves down
  // TOUCH_DETACH_PX (10) from where it started, toward older messages.
  const touch = (...ys: number[]) => ({ touches: ys.map((clientY) => ({ clientY })) });

  it("a finger moving down 10 px or more detaches", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    fireEvent.touchStart(el, touch(300));
    fireEvent.touchMove(el, touch(312));
    expect(screen.getByText("Jump to latest")).toBeInTheDocument();
  });

  it("a tap's jitter does not detach, and content growth still pins", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    fireEvent.touchStart(el, touch(300));
    fireEvent.touchMove(el, touch(303));
    fireEvent.touchMove(el, touch(297));
    fireEvent.touchMove(el, touch(309));
    fireEvent.touchEnd(el, touch());
    expect(screen.queryByText("Jump to latest")).toBeNull();
    scrollHeight = 1600;
    grow();
    expect(el.scrollTop).toBe(1600);
  });

  it("a finger moving up (toward the end) does not detach", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    fireEvent.touchStart(el, touch(300));
    fireEvent.touchMove(el, touch(200));
    expect(screen.queryByText("Jump to latest")).toBeNull();
  });

  it("a pinch (two fingers) never detaches; the same move with one finger does", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    fireEvent.touchStart(el, touch(300, 500));
    fireEvent.touchMove(el, touch(330, 530));
    expect(screen.queryByText("Jump to latest")).toBeNull();
    fireEvent.touchEnd(el, touch());
    fireEvent.touchStart(el, touch(300));
    fireEvent.touchMove(el, touch(330));
    expect(screen.getByText("Jump to latest")).toBeInTheDocument();
  });

  it("a touchmove with no touchstart never detaches", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    fireEvent.touchMove(el, touch(330));
    expect(screen.queryByText("Jump to latest")).toBeNull();
  });

  it("touchend and touchcancel reset the start", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    fireEvent.touchStart(el, touch(300));
    fireEvent.touchEnd(el, touch());
    fireEvent.touchMove(el, touch(320));
    expect(screen.queryByText("Jump to latest")).toBeNull();
    fireEvent.touchStart(el, touch(300));
    fireEvent.touchCancel(el, touch());
    fireEvent.touchMove(el, touch(320));
    expect(screen.queryByText("Jump to latest")).toBeNull();
  });

  // LUM-1047 fix pass 2: an upward scroll the reader did not make (the browser clamping
  // scrollTop after the content shrank) re-pins; the same move after a pointerdown on the
  // region (a scrollbar drag) detaches.
  it("an upward scroll with no input from the reader re-pins instead of detaching", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    grow(); // pinned: scrollTop = 1000
    el.scrollTop = 600; // clamped up by the browser
    scrollHeight = 1200; // and the content grew back before the scroll event
    fireEvent.scroll(el);
    expect(screen.queryByText("Jump to latest")).toBeNull();
    expect(el.scrollTop).toBe(1200);
  });

  it("an upward scroll while a mouse button is down on the region (scrollbar drag) detaches, however long the pause", () => {
    vi.useFakeTimers();
    try {
      render(<Harness />);
      const el = screen.getByTestId("scroll");
      grow();
      fireEvent.pointerDown(el, { pointerType: "mouse" });
      act(() => void vi.advanceTimersByTime(5000));
      el.scrollTop = 300;
      fireEvent.scroll(el);
      expect(screen.getByText("Jump to latest")).toBeInTheDocument();
      expect(el.scrollTop).toBe(300);
    } finally {
      vi.useRealTimers();
    }
  });

  it("after the button is released, an upward scroll is still the reader's for one second, then a clamp", () => {
    vi.useFakeTimers();
    try {
      render(<Harness />);
      const el = screen.getByTestId("scroll");
      grow();
      fireEvent.pointerDown(el, { pointerType: "mouse" });
      fireEvent.pointerUp(window, { pointerType: "mouse" });
      act(() => void vi.advanceTimersByTime(1001));
      el.scrollTop = 300;
      scrollHeight = 1200;
      fireEvent.scroll(el);
      expect(screen.queryByText("Jump to latest")).toBeNull();
      expect(el.scrollTop).toBe(1200);
    } finally {
      vi.useRealTimers();
    }
  });

  it("a resting finger does not turn a clamp into a detach", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    grow();
    fireEvent.pointerDown(el, { pointerType: "touch" });
    fireEvent.touchStart(el, touch(300));
    fireEvent.touchMove(el, touch(303));
    el.scrollTop = 600; // clamped up by the browser
    scrollHeight = 1200; // and the content grew back before the scroll event
    fireEvent.scroll(el);
    expect(screen.queryByText("Jump to latest")).toBeNull();
    expect(el.scrollTop).toBe(1200);
  });

  it("Jump to latest scrolls to the bottom and hides the button", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    fireEvent.wheel(el, { deltaY: -50 });
    el.scrollTop = 100;
    fireEvent.click(screen.getByText("Jump to latest"));
    expect(el.scrollTop).toBe(1000);
    expect(screen.queryByText("Jump to latest")).toBeNull();
  });

  it("re-attaches when the reader scrolls to within 80 px of the bottom", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    fireEvent.wheel(el, { deltaY: -50 });
    el.scrollTop = 200;
    fireEvent.scroll(el);
    expect(screen.getByText("Jump to latest")).toBeInTheDocument();
    el.scrollTop = 1000 - clientHeight - 40;
    fireEvent.scroll(el);
    expect(screen.queryByText("Jump to latest")).toBeNull();
  });

  it("a programmatic scroll to the bottom does not detach", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    grow();
    fireEvent.scroll(el);
    scrollHeight = 2000;
    grow();
    fireEvent.scroll(el);
    expect(screen.queryByText("Jump to latest")).toBeNull();
    expect(el.scrollTop).toBe(2000);
  });

  // LUM-1047 fix pass (F3): the keyboard, the tab bar stepping aside or the composer opening
  // shrink the scroll region without changing its content; the hook must re-pin then too.
  it("observes the scroll container and the content", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    const targets = observers.flatMap((o) => o.targets);
    expect(targets).toContain(el);
    expect(targets).toContain(el.firstElementChild);
  });

  it("a shrinking container re-pins while attached", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    el.scrollTop = 600; // at the bottom: 1000 - 400
    clientHeight = 200;
    resizeOf(el);
    expect(el.scrollTop).toBe(1000);
  });

  it("a container resize while detached leaves scrollTop alone", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    fireEvent.wheel(el, { deltaY: -10 });
    el.scrollTop = 300;
    clientHeight = 200;
    resizeOf(el);
    expect(el.scrollTop).toBe(300);
    expect(screen.getByText("Jump to latest")).toBeInTheDocument();
  });
});
