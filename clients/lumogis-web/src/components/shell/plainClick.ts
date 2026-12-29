// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The shell's in-app links are real <a href> elements: a plain left click stays in
// the app (the caller prevents the default and navigates), while a click with a
// modifier key or another button is left to the browser (new tab, new window).
// One rule for the sidebar, the phone tab bar and the version corner (LUM-1080).

import type { MouseEvent } from "react";

/** True for an unmodified primary-button click nothing else has handled. */
export function isPlainLeftClick(e: MouseEvent<HTMLElement>): boolean {
  return !(e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0);
}

/** `onClick` for a link that goes through `onNavigate` on a plain left click, when there is one. */
export function throughShell(href: string, onNavigate?: (href: string) => void) {
  return (e: MouseEvent<HTMLElement>): void => {
    if (onNavigate === undefined || !isPlainLeftClick(e)) return;
    e.preventDefault();
    onNavigate(href);
  };
}
