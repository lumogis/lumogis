// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { useEffect } from "react";

/** How long the page may keep growing above the section (its views load their data). */
const SETTLE_MS = 2500;

/**
 * Scroll to the section named by the address's `#hash` once it is on the page
 * (LUM-1061: an old address such as `/me/email-labels` lands on
 * `/settings/email#labels`). `ready`: the section may mount after a load; pass
 * true once it can be there. The sections above it load their own data and grow,
 * so for a moment the section is kept in place as the page resizes — until the
 * person scrolls, types or touches the page themselves. Reads `window.location`
 * rather than the router, so the views that use it also render outside a router
 * (their unit tests do).
 */
export function useScrollToHash(ready: boolean): void {
  useEffect(() => {
    const hash = typeof window === "undefined" ? "" : window.location.hash;
    if (!ready || !hash) return;
    let id: string;
    try {
      id = decodeURIComponent(hash.slice(1));
    } catch {
      return; // a malformed pasted link: just do not scroll
    }
    const land = () => document.getElementById(id)?.scrollIntoView?.({ block: "start" });
    land();
    if (typeof ResizeObserver === "undefined") return;
    let done = false;
    const stop = () => {
      done = true;
      observer.disconnect();
      window.clearTimeout(timer);
      for (const ev of USER_EVENTS) window.removeEventListener(ev, stop);
    };
    const observer = new ResizeObserver(() => {
      if (!done) land();
    });
    observer.observe(document.body);
    const timer = window.setTimeout(stop, SETTLE_MS);
    for (const ev of USER_EVENTS) window.addEventListener(ev, stop, { passive: true });
    return stop;
  }, [ready]);
}

const USER_EVENTS = ["wheel", "touchstart", "keydown", "pointerdown"] as const;
