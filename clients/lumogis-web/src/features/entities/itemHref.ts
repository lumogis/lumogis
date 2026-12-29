// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Where a document, chat or note that mentions an entry opens. Used by Mentions,
// Connections and the map.

export function itemHref(item: { kind: "document" | "chat" | "note"; ref_id: string }): string {
  const id = encodeURIComponent(item.ref_id);
  if (item.kind === "document") return `/documents/${id}`;
  if (item.kind === "note") return `/capture/${id}`;
  return `/chat/${id}`;
}
