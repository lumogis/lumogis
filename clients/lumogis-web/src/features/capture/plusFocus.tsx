// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The + button raises the phone keyboard (LUM-977 step 2b, P11). iOS shows the keyboard only for
// a focus made inside a user gesture, so the + tap focuses a hidden proxy textarea synchronously,
// then navigates; the editor moves focus from the proxy to the note's body on mount, which iOS
// allows while the keyboard is up. `AppShell` renders the proxy above the routes, so the
// navigation does not unmount the focused element.

import { useEffect, useRef } from "react";

let proxy: HTMLTextAreaElement | null = null;

/** Rendered once by `AppShell`, outside the routed content. */
export function KeyboardProxy(): JSX.Element {
  const ref = useRef<HTMLTextAreaElement | null>(null);
  useEffect(() => {
    const el = ref.current;
    proxy = el;
    return () => {
      if (proxy === el) proxy = null;
    };
  }, []);
  return (
    <textarea
      ref={ref}
      data-testid="keyboard-proxy"
      aria-hidden="true"
      tabIndex={-1}
      readOnly={false}
      defaultValue=""
      className="pointer-events-none fixed left-0 top-0 h-px w-px text-base opacity-0"
    />
  );
}

/** Focus the proxy now, inside the tap's own turn. */
// eslint-disable-next-line react-refresh/only-export-components
export function focusKeyboardProxy(): void {
  proxy?.focus({ preventScroll: true });
}

/** Move focus from the proxy to the editor's body (the keyboard stays up). */
// eslint-disable-next-line react-refresh/only-export-components
export function takeKeyboardFocus(el: HTMLElement | null): void {
  if (!el) return;
  el.focus({ preventScroll: true });
  if (proxy && document.activeElement !== proxy && proxy.value) proxy.value = "";
}
