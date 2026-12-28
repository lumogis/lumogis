// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

/**
 * The URL when it is absolute and http(s); null otherwise. Every address that comes from the
 * server, a provider or a member's own text goes through here before it becomes an `href`, so
 * a `javascript:` or `data:` value is never a live link (WEB-004). Callers show such a value as
 * text, or leave the link out. Stricter gates (https only, no userinfo) stay beside their feature.
 */
export function safeHttpUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const scheme = new URL(url).protocol;
    return scheme === "http:" || scheme === "https:" ? url : null;
  } catch {
    return null;
  }
}
