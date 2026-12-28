// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1147 — a notice above the lists can appear far off screen, and the button that
// caused it may be disabled or gone. Use as `ref` on an element with `tabIndex={-1}`.

export function reveal(el: HTMLElement | null): void {
  if (!el) return;
  el.focus({ preventScroll: true });
  const still = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  el.scrollIntoView?.({ block: "center", behavior: still ? "auto" : "smooth" });
}
