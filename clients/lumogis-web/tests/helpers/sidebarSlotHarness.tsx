// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1048 — ChatPage portals its chat list into the shell's sidebar slot. Tests that
// render ChatPage without AppShell wrap it here: a slot <div> in document.body and
// `inSidebar: true`, so "New chat" and "Temporary chat" exist exactly as the old,
// always-mounted <aside> gave them. jsdom has no layout, so the real provider would
// always measure width 0.

import { useEffect, useState, type ReactNode } from "react";

import { SidebarSlotContext } from "../../src/components/shell/SidebarSlot";

export function SidebarSlotHarness({
  children,
  inSidebar = true,
}: {
  children: ReactNode;
  inSidebar?: boolean;
}): JSX.Element {
  const [slot] = useState(() => {
    const el = document.createElement("div");
    el.setAttribute("data-testid", "sidebar-chats");
    return el;
  });
  useEffect(() => {
    document.body.appendChild(slot);
    return () => slot.remove();
  }, [slot]);
  return (
    <SidebarSlotContext.Provider value={{ slot, inSidebar, setTarget: () => {} }}>
      {children}
    </SidebarSlotContext.Provider>
  );
}
