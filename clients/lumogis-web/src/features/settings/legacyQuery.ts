// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

/**
 * Join an old address's query into its new target; keys in `to` win (LUM-993).
 * A `#section` in `to` (LUM-1061) stays at the end: `/settings/email#labels` +
 * `?x=1` → `/settings/email?x=1#labels`.
 */
export function mergeQuery(to: string, oldSearch: string): string {
  const hashAt = to.indexOf("#");
  const hash = hashAt >= 0 ? to.slice(hashAt) : "";
  const bare = hashAt >= 0 ? to.slice(0, hashAt) : to;
  const [path, toQuery = ""] = bare.split("?") as [string, string | undefined];
  const merged = new URLSearchParams(oldSearch);
  for (const [k, v] of new URLSearchParams(toQuery)) merged.set(k, v);
  const q = merged.toString();
  return (q ? `${path}?${q}` : path) + hash;
}
