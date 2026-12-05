// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1048 — one desktop sidebar. The shell's sidebar holds an empty slot (when it is
// expanded); a page can portal content into it. Only /chat uses it today, for its chat
// list, so a desktop has two columns (sidebar, chat), not three.
//
// `inSidebar` is true only when the slot exists AND is laid out (width > 0). It is NOT a
// `matchMedia("(min-width: 720px)")`: the shell switches on a container query over
// `.lumogis-shell`'s content box, which is narrower than the viewport by the safe-area
// insets (an iPhone in landscape is ~740 px wide but on the phone layout). A media query
// would hide the Chats button while the sidebar is hidden, and the chats would be
// unreachable. The first value is measured in a layout effect, before paint, so a desktop
// never shows one frame of the drawer-mode top bar.

/* eslint-disable react-refresh/only-export-components -- the provider, its context and hooks travel together */
import {
  createContext,
  useCallback,
  useContext,
  useLayoutEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

export interface SidebarSlotValue {
  /** The slot element, or null when the sidebar is collapsed (or there is no shell). */
  slot: HTMLElement | null;
  /** The slot is laid out: the sidebar is visible and expanded. */
  inSidebar: boolean;
  /** Ref callback for the element that becomes the slot. */
  setTarget: (el: HTMLElement | null) => void;
}

const NOOP = () => {};

/** Exported for test harnesses (`tests/helpers/sidebarSlotHarness.tsx`). */
export const SidebarSlotContext = createContext<SidebarSlotValue>({
  slot: null,
  inSidebar: false,
  setTarget: NOOP,
});

export function SidebarSlotProvider({ children }: { children: ReactNode }): JSX.Element {
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  const [laidOut, setLaidOut] = useState(false);
  const setTarget = useCallback((el: HTMLElement | null) => setSlot(el), []);

  useLayoutEffect(() => {
    if (slot === null) {
      setLaidOut(false);
      return;
    }
    const measure = () => setLaidOut(slot.getBoundingClientRect().width > 0);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    // A `display: none` sidebar (the phone layout) reports width 0.
    const observer = new ResizeObserver(measure);
    observer.observe(slot);
    return () => observer.disconnect();
  }, [slot]);

  const value = useMemo<SidebarSlotValue>(
    () => ({ slot, inSidebar: slot !== null && laidOut, setTarget }),
    [slot, laidOut, setTarget],
  );
  return <SidebarSlotContext.Provider value={value}>{children}</SidebarSlotContext.Provider>;
}

/** The slot element to portal into, or null. */
export function useSidebarSlot(): HTMLElement | null {
  return useContext(SidebarSlotContext).slot;
}

/** Ref callback for the sidebar's slot element (a no-op outside a provider). */
export function useSidebarSlotTarget(): (el: HTMLElement | null) => void {
  return useContext(SidebarSlotContext).setTarget;
}

/** True when the chat list belongs in the sidebar instead of the Chats drawer. */
export function useChatsInSidebar(): boolean {
  const { slot, inSidebar } = useContext(SidebarSlotContext);
  return slot !== null && inSidebar;
}
