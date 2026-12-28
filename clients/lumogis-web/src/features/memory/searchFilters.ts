// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The two filters of the Search page, read from the URL (`?kind=…&project=…`). A new kind is one
// entry here and one group component.

export type SearchKind = "all" | "documents" | "chats" | "notes" | "projects" | "entries" | "email";

export const SEARCH_KINDS: ReadonlyArray<{ value: SearchKind; label: string }> = [
  { value: "all", label: "All" },
  { value: "documents", label: "Documents" },
  { value: "chats", label: "Chats" },
  { value: "notes", label: "Notes" },
  { value: "projects", label: "Projects" },
  { value: "entries", label: "Entries" },
  { value: "email", label: "Email" },
];

/** What a project holds; the other kinds have no project. */
export const PROJECT_KINDS: ReadonlyArray<SearchKind> = ["all", "documents", "chats"];

export function kindFrom(params: URLSearchParams): SearchKind {
  const asked = params.get("kind");
  return SEARCH_KINDS.find((k) => k.value === asked)?.value ?? "all";
}

export function projectFrom(params: URLSearchParams): string | null {
  return params.get("project")?.trim() || null;
}
