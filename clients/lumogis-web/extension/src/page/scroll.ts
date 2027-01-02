// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Self-contained: handed to executeScript (see read.ts).

export function scroll(host: string): void {
  if (location.protocol !== "https:" || location.host !== host) return;
  window.scrollTo(0, document.documentElement.scrollHeight);
}
