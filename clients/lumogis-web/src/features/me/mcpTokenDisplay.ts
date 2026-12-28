// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Display helper for MCP token scope labels. Extracted from MeMcpTokensView so the
// component module exports only its component (react-refresh/only-export-components);
// shared by MeMcpTokensView and AdminMcpTokensView.

// Password-change consequence copy (LUM-885). A number is shown only when it is known and
// positive; zero, still-loading and failed lookups all use the generic sentence, so the copy
// never claims "0 tokens" about a list it could not read.
/** Shown where keys for AI apps are listed while the server has the connection off (LUM-1192). */
export const CONNECTED_APPS_OFF = "Connected AI apps are switched off on this Lumogis.";

/** A phone key (LUM-978) only saves notes; every other token belongs to a connected AI app. */
export function isPhoneKey(token: { scopes: string[] | null }): boolean {
  return token.scopes?.includes("capture:write") ?? false;
}

/** Appended to a consequence sentence when the member has phone keys, which are revoked too. */
function phoneKeysLine(phoneKeys: number): string {
  return phoneKeys > 0 ? " Phone keys stop working too, so sharing from an iPhone will need a new one." : "";
}

function tokenNoun(n: number): string {
  return `${n} MCP ${n === 1 ? "token" : "tokens"}`;
}

export function selfPasswordConsequence(active: number | null, phoneKeys = 0): string {
  if (active !== null && active > 0) {
    return `Saving signs you out on every device and revokes your ${tokenNoun(active)}. MCP clients such as Claude Desktop or the lumogis-mcp bridge will need a new token.${phoneKeysLine(phoneKeys)}`;
  }
  return `Saving signs you out on every device and revokes any MCP tokens you hold.${phoneKeysLine(phoneKeys)}`;
}

// "Sign out everywhere" confirmation copy (LUM-917). Same count rule as the password copy: a number
// only when known and positive. Its own noun and verb ("1 … token stops", "3 … tokens stop"), so it
// does not use tokenNoun.
export function signOutEverywhereConsequence(active: number | null, phoneKeys = 0): string {
  const devices = "This signs you out on every phone, tablet and computer, including this one.";
  let tokens: string;
  if (active !== null && active > 0) {
    tokens =
      active === 1
        ? "Your 1 connected AI app token (MCP) stops working, so apps such as Claude Desktop will need a new one."
        : `Your ${active} connected AI app tokens (MCP) stop working, so apps such as Claude Desktop will need a new one.`;
  } else {
    tokens = "Any connected AI app tokens (MCP) you hold stop working.";
  }
  const notifications =
    "Notifications stop in every browser where you turned them on; turn them on again on the devices you keep. Notifications sent to a phone app through ntfy keep coming — change that in Settings → Notifications. You can sign straight back in.";
  return `${devices} ${tokens}${phoneKeysLine(phoneKeys)} ${notifications}`;
}

export function adminResetConsequence(email: string, active: number | null, phoneKeys = 0): string {
  if (active !== null && active > 0) {
    return `Saving signs ${email} out on every device and revokes their ${tokenNoun(active)}.${phoneKeysLine(phoneKeys)}`;
  }
  return `Saving signs ${email} out on every device and revokes any MCP tokens they hold.${phoneKeysLine(phoneKeys)}`;
}

// Map a token's scopes to a human label. `null` = the v1 unrestricted default
// (legacy); a list containing `mcp:write` can write; otherwise read-only.
export function accessLabel(scopes: string[] | null): string {
  if (scopes === null) return "Unrestricted (legacy)";
  if (scopes.includes("capture:write")) return "Phone key: saves notes only";
  if (scopes.includes("mcp:write")) return "Read + write";
  return "Read-only";
}
