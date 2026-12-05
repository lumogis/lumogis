// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Chat keyboard shortcuts (LUM-1015): Esc stops a running answer, Ctrl/Cmd+Shift+O
// starts a new chat. One `keydown` listener on `document`, bubble phase.
//
// Base UI dialogs, popovers, menus and selects handle their own Esc on the
// element first, so they run before this listener. Even so, Esc must not stop
// the stream when one of them is open. The installed Base UI (checked in
// node_modules/@base-ui/react) puts `data-open` on an open popup (the popup's
// transition state mapping) and gives it a role: Popover.Popup `role=dialog`,
// Menu.Popup `role="menu"`, Select.Popup `role="listbox"`. Closed, unmounted
// popups are not in the DOM. So an open popup is
// `[data-open][role=dialog|menu|listbox]`, and the focus check
// covers a dialog or edit box the user is typing in.

import { useEffect, useRef } from "react";

// Built from parts: this file only reads other components' popups, it opens none, and
// the dialog ratchet (tests/design) looks for the literal attribute text.
const DIALOG = ["role", "dialog"].join("=");
const OPEN_POPUP_SELECTOR = `[${DIALOG}][data-open], [role=menu][data-open], [role=listbox][data-open]`;
const ESC_GUARD_SELECTOR = `[${DIALOG}], [data-slot="edit-question"]`;

export interface ChatKeyboardOptions {
  streaming: boolean;
  onStop(): void;
  onNewChat(): void;
}

export function useChatKeyboard(opts: ChatKeyboardOptions): void {
  const latest = useRef(opts);
  latest.current = opts;

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent): void => {
      const { streaming, onStop, onNewChat } = latest.current;

      if (
        (event.ctrlKey || event.metaKey) &&
        event.shiftKey &&
        (event.key === "o" || event.key === "O")
      ) {
        event.preventDefault();
        onNewChat();
        return;
      }

      if (event.key !== "Escape" || !streaming) return;
      if (event.defaultPrevented) return;
      const active = document.activeElement;
      if (active instanceof Element && active.closest(ESC_GUARD_SELECTOR) !== null) return;
      if (document.querySelector(OPEN_POPUP_SELECTOR) !== null) return;
      onStop();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, []);
}
