// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { act, fireEvent, render, screen } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useStickToBottom } from "../../../src/features/chat/useStickToBottom";

let resizeCallbacks: Array<() => void> = [];

class FakeResizeObserver {
  constructor(cb: () => void) {
    resizeCallbacks.push(cb);
  }
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

let scrollHeight = 1000;
const CLIENT = 400;

function Harness() {
  const scrollRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const { atBottom, jumpToLatest } = useStickToBottom(scrollRef, contentRef);
  return (
    <div>
      <div ref={scrollRef} data-testid="scroll" tabIndex={0}>
        <div ref={contentRef}>content</div>
      </div>
      {!atBottom ? <button onClick={jumpToLatest}>Jump to latest</button> : null}
    </div>
  );
}

function grow(): void {
  act(() => {
    for (const cb of resizeCallbacks) cb();
  });
}

describe("useStickToBottom", () => {
  beforeEach(() => {
    resizeCallbacks = [];
    scrollHeight = 1000;
    vi.stubGlobal("ResizeObserver", FakeResizeObserver);
    let top = 0;
    Object.defineProperty(HTMLElement.prototype, "scrollHeight", { configurable: true, get: () => scrollHeight });
    Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => CLIENT });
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

  it("touchmove and PageUp / ArrowUp / Home detach; other keys and wheel-down do not", () => {
    render(<Harness />);
    const el = screen.getByTestId("scroll");
    fireEvent.wheel(el, { deltaY: 40 });
    fireEvent.keyDown(el, { key: "a" });
    expect(screen.queryByText("Jump to latest")).toBeNull();
    fireEvent.keyDown(el, { key: "PageUp" });
    expect(screen.getByText("Jump to latest")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Jump to latest"));
    fireEvent.touchMove(el);
    expect(screen.getByText("Jump to latest")).toBeInTheDocument();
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
    el.scrollTop = 1000 - CLIENT - 40;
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
});
