// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Keep the fixed app shell on the VISIBLE part of the screen (LUM-1047, P11 and P14).
//
// On iOS the on-screen keyboard shrinks the visual viewport and may pan it inside the
// layout viewport, so a shell sized to `100dvh` ends up under the keyboard. This hook writes
// `--lumogis-app-h` (visualViewport.height) and `--lumogis-app-top` (visualViewport.offsetTop)
// on <html>; `.lumogis-shell` (tokens.css) uses them. Inert without a coarse pointer or
// `window.visualViewport` (CSS then falls back to `100dvh`).
//
// Pinch zoom stays allowed (WCAG 1.4.4): while the page is zoomed (scale != 1) the hook
// writes nothing and never scrolls the window, or a zoomed-in reader would see the app
// shrink to the zoomed viewport and be thrown back to the top while panning.
//
// Performance: passive listeners, one requestAnimationFrame per frame, and a property is
// written only when its rounded value changes. No React state, so no re-render.

import { useEffect } from "react";

export function useVisualViewportHeight(): void {
  useEffect(() => {
    if (typeof window === "undefined" || !window.visualViewport) return;
    if (typeof window.matchMedia !== "function" || !window.matchMedia("(pointer: coarse)").matches) return;
    const vv = window.visualViewport;
    const root = document.documentElement;
    let frame = 0;
    let lastH: number | null = null;
    let lastT: number | null = null;

    const update = (): void => {
      frame = 0;
      if (Math.abs(vv.scale - 1) >= 0.01) return;
      const h = Math.round(vv.height);
      const t = Math.round(vv.offsetTop);
      if (h !== lastH) {
        root.style.setProperty("--lumogis-app-h", `${h}px`);
        lastH = h;
      }
      if (t !== lastT) {
        root.style.setProperty("--lumogis-app-top", `${t}px`);
        lastT = t;
      }
      if (window.scrollY !== 0) window.scrollTo(0, 0);
    };
    const schedule = (): void => {
      if (!frame) frame = window.requestAnimationFrame(update);
    };

    vv.addEventListener("resize", schedule, { passive: true });
    vv.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("focusout", schedule, { passive: true });
    window.addEventListener("orientationchange", schedule, { passive: true });
    update();

    return () => {
      if (frame) window.cancelAnimationFrame(frame);
      vv.removeEventListener("resize", schedule);
      vv.removeEventListener("scroll", schedule);
      window.removeEventListener("focusout", schedule);
      window.removeEventListener("orientationchange", schedule);
      root.style.removeProperty("--lumogis-app-h");
      root.style.removeProperty("--lumogis-app-top");
    };
  }, []);
}
