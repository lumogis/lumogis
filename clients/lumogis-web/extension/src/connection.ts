// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The connection to the household's Lumogis: one code from Settings, holding the address and a key
// that can only ask for offers to be read.

import { COPY } from "./copy";
import { setSwitch } from "./switch";

export type Connection = { origin: string; key: string };

const PREFIX = "lumogis1.";
const KEY = /^lmcp_[a-z2-7]{45}$/;

export class CodeError extends Error {}

export function parseCode(code: string): Connection {
  const text = code.trim();
  if (!text.startsWith(PREFIX)) throw new CodeError(COPY.badCode);
  let a: unknown;
  let k: unknown;
  let url: URL;
  try {
    const base64 = text.slice(PREFIX.length).replace(/-/g, "+").replace(/_/g, "/");
    ({ a, k } = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(base64), (c) => c.charCodeAt(0)))));
    url = new URL(String(a));
  } catch {
    throw new CodeError(COPY.badCode);
  }
  const plain = (url.protocol === "http:" || url.protocol === "https:") && a === url.origin;
  if (!plain || typeof k !== "string" || !KEY.test(k)) throw new CodeError(COPY.badCode);
  return { origin: url.origin, key: k };
}

/** Chrome's match pattern for a host; it covers every port. */
export function hostPattern(origin: string): string {
  const url = new URL(origin);
  return `${url.protocol}//${url.hostname}/*`;
}

export async function connect(code: string, status: (c: Connection) => Promise<unknown>): Promise<Connection> {
  const connection = parseCode(code);
  const origins = [hostPattern(connection.origin)];
  // Both before any await: Chrome only asks while the button press is still fresh.
  const had = chrome.permissions.contains({ origins });
  const asked = chrome.permissions.request({ origins });
  if (!(await asked)) throw new CodeError(COPY.needsPermission);
  try {
    await status(connection);
  } catch (error) {
    if (!(await had)) await chrome.permissions.remove({ origins }).catch(() => false);
    throw error;
  }
  await chrome.storage.local.set({ connection });
  return connection;
}

export async function getConnection(): Promise<Connection | null> {
  const { connection } = await chrome.storage.local.get("connection");
  return (connection as Connection | undefined) ?? null;
}

export async function disconnect(): Promise<void> {
  const connection = await getConnection();
  await setSwitch(false);
  await chrome.storage.local.remove("connection");
  if (connection) {
    // Fails for a permission the manifest itself grants; nothing to give back then.
    await chrome.permissions.remove({ origins: [hostPattern(connection.origin)] }).catch(() => false);
  }
}
