// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

export type Wish = { words: string; maxPrice: number | null; distanceKm: number | null; must: string };

export const WORDS_MAX = 80;
export const MUST_MAX = 200;

/** The one text Core gets. Price and distance stay with the code. */
export function wishForHome(wish: Wish): string {
  const words = wish.words.trim();
  const must = wish.must.trim();
  return must ? `${words}. ${must}` : words;
}
