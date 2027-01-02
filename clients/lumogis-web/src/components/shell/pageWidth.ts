// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One page column for every page (LUM-1072). The shell, not the page, decides
// where a page's content sits: centred, in a column as wide as the chat
// (`--lumogis-page-w`), or a wider one for pages with their own side menu
// (`--lumogis-page-w-wide`). Chat pages lay out their own full-height thread and
// centre it in the same token, so they get the whole main area ("full"), as does the map.
//
// Pages do not set their own width: no `mx-auto max-w-*` wrapper and no
// `max-w-2xl` on cards. tests/design/pageColumn.test.ts enforces it.

export type PageWidth = "column" | "wide" | "full";

/** Which page column a path gets. */
export function pathToPageWidth(pathname: string): PageWidth {
  if (pathname === "/chat" || pathname.startsWith("/chat/")) return "full";
  // The map uses the whole main area, like a chat.
  if (pathname === "/map") return "full";
  // Settings has its own menu beside the page, so it needs the menu's width on top.
  if (pathname === "/settings" || pathname.startsWith("/settings/")) return "wide";
  return "column";
}
