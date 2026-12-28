// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Where a tapped notification lands. Used from `sw.ts`.
//

type OpenWindowClient = {
  url: string;
  focus: () => Promise<unknown>;
  navigate?: (url: string) => Promise<unknown>;
};

/**
 * Take the first same-origin window that will go to `url`, else open a new one.
 */
export async function openInWindow(
  clients: readonly OpenWindowClient[],
  openWindow: (url: string) => Promise<unknown>,
  origin: string,
  url: string,
): Promise<void> {
  for (const client of clients) {
    if (new URL(client.url).origin !== origin || typeof client.navigate !== "function") continue;
    try {
      await client.focus();
    } catch {
      // Not in front, but it can still go to the address.
    }
    try {
      await client.navigate(url);
    } catch {
      continue; // e.g. a window that is still starting
    }
    return;
  }
  await openWindow(url);
}
