// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1210 — what a member pastes into the browser panel: this Lumogis's address and the new key.
// extension/src/connection.ts reads it.

export function connectionCode(origin: string, key: string): string {
  const bytes = new TextEncoder().encode(JSON.stringify({ a: origin, k: key }));
  const base64 = btoa(String.fromCharCode(...bytes));
  return `lumogis1.${base64.replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "")}`;
}
