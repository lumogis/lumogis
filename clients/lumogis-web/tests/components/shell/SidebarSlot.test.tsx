// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1048 — `useChatsInSidebar` follows the slot's LAID-OUT width (not a media query):
// false with no slot (collapsed), false at width 0 (the phone layout hides the sidebar),
// true with a width, and it follows ResizeObserver reports. jsdom has no layout, so the
// rect and the observer are mocked; Playwright (chat_drawer.spec.ts) proves the real edge.

import { act, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  SidebarSlotProvider,
  useChatsInSidebar,
  useSidebarSlot,
  useSidebarSlotTarget,
} from "../../../src/components/shell/SidebarSlot";

let width = 0;
let observers: Array<{ cb: () => void }> = [];

class FakeResizeObserver {
  cb: () => void;
  constructor(cb: () => void) {
    this.cb = cb;
    observers.push(this);
  }
  observe() {}
  disconnect() {
    observers = observers.filter((o) => o !== this);
  }
}

beforeEach(() => {
  width = 0;
  observers = [];
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
    () => ({ width, height: 10, top: 0, left: 0, right: width, bottom: 10, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect,
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function Probe() {
  const inSidebar = useChatsInSidebar();
  const slot = useSidebarSlot();
  return <output data-testid="probe">{`${inSidebar}:${slot !== null}`}</output>;
}

function Shell({ initiallyExpanded = true }: { initiallyExpanded?: boolean }) {
  const [expanded, setExpanded] = useState(initiallyExpanded);
  return (
    <SidebarSlotProvider>
      <Sidebar expanded={expanded} />
      <button type="button" onClick={() => setExpanded((v) => !v)}>
        toggle
      </button>
      <Probe />
    </SidebarSlotProvider>
  );
}

function Sidebar({ expanded }: { expanded: boolean }) {
  const target = useSidebarSlotTarget();
  return expanded ? <div ref={target} data-testid="slot" /> : null;
}

describe("useChatsInSidebar", () => {
  it("is false with no slot (collapsed sidebar)", () => {
    width = 260;
    render(<Shell initiallyExpanded={false} />);
    expect(screen.getByTestId("probe")).toHaveTextContent("false:false");
  });

  it("is false when the slot is not laid out (width 0: the phone layout)", () => {
    width = 0;
    render(<Shell />);
    expect(screen.getByTestId("probe")).toHaveTextContent("false:true");
  });

  it("is true when the slot has a width, measured before paint", () => {
    width = 260;
    render(<Shell />);
    expect(screen.getByTestId("probe")).toHaveTextContent("true:true");
  });

  it("follows ResizeObserver reports across the boundary", () => {
    width = 260;
    render(<Shell />);
    expect(screen.getByTestId("probe")).toHaveTextContent("true:true");
    act(() => {
      width = 0;
      observers.forEach((o) => o.cb());
    });
    expect(screen.getByTestId("probe")).toHaveTextContent("false:true");
    act(() => {
      width = 300;
      observers.forEach((o) => o.cb());
    });
    expect(screen.getByTestId("probe")).toHaveTextContent("true:true");
  });

  it("goes false when the sidebar collapses (the slot unmounts)", () => {
    width = 260;
    render(<Shell />);
    act(() => screen.getByRole("button", { name: "toggle" }).click());
    expect(screen.getByTestId("probe")).toHaveTextContent("false:false");
  });

  it("outside a provider: no slot, not in the sidebar, a no-op target", () => {
    function Bare() {
      const target = useSidebarSlotTarget();
      target(document.createElement("div"));
      return <Probe />;
    }
    render(<Bare />);
    expect(screen.getByTestId("probe")).toHaveTextContent("false:false");
  });
});
